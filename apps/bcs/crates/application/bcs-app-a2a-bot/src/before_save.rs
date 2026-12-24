//! Admission between Core validation and the existing, revision-fenced write.
use super::{A2aBotManagement, A2aBotRecord, ServiceError, ServiceResult};
use bcs_service_api::{
    ActorStatus,
    core::prepared_agent_save::CardWrite,
    port::agent_before_save_hook::{
        AGENT_REGISTRATION_RISK, AgentBeforeSaveHook, AgentSaveContext, AgentSaveTrigger,
        HookDecision,
    },
};
use futures::FutureExt;
use std::{panic::AssertUnwindSafe, sync::Arc};

pub(super) struct Admission {
    hook: Arc<dyn AgentBeforeSaveHook>,
    env: String,
}

pub(super) struct Submission<'a> {
    admission: &'a Admission,
    request_id: String,
}

impl A2aBotManagement {
    pub fn with_before_save_hook(
        mut self,
        env: String,
        hook: Arc<dyn AgentBeforeSaveHook>,
    ) -> Self {
        self.admission = Some(Admission { hook, env });
        self
    }

    pub(super) fn submission(&self) -> Option<Submission<'_>> {
        self.admission.as_ref().map(|admission| Submission {
            admission,
            request_id: uuid::Uuid::new_v4().to_string(),
        })
    }

    pub(super) async fn save_update(
        &self,
        submission: Option<&Submission<'_>>,
        next: A2aBotRecord,
        base: u64,
        write: CardWrite,
    ) -> ServiceResult<A2aBotRecord> {
        let Some(submission) = submission.filter(|_| next.status == ActorStatus::Online) else {
            return match write {
                CardWrite::Refresh => self.core.commit_card(next, base).await,
                CardWrite::Metadata(visibility) => {
                    self.core
                        .commit_card_with_metadata(next, base, visibility)
                        .await
                }
            };
        };
        let pending = self.core.prepare_card_write(next, base, write).await?;
        submission
            .check(AgentSaveTrigger::Update, base, pending.candidate())
            .await?;
        pending.commit().await
    }
}

impl Submission<'_> {
    pub(super) async fn check(
        &self,
        trigger_type: AgentSaveTrigger,
        base_revision: u64,
        candidate: &A2aBotRecord,
    ) -> ServiceResult<()> {
        let ctx = AgentSaveContext {
            env: &self.admission.env,
            request_id: &self.request_id,
            trigger_type,
            base_revision,
            candidate,
        };
        let hook = &self.admission.hook;
        // Isolate just the extension. Business validation, CAS and store errors
        // must still propagate normally. Dropping the future cancels the wait.
        let check = async {
            let deadline = tokio::time::Instant::now() + hook.timeout();
            let result = tokio::time::timeout_at(deadline, hook.before_save(&ctx)).await;
            // A future can finish on the same poll that exceeded the deadline.
            // Never accept a late rejection, even in that case.
            result
                .ok()
                .filter(|_| tokio::time::Instant::now() < deadline)
        };
        match AssertUnwindSafe(check).catch_unwind().await {
            Ok(Some(HookDecision::Allow)) => {}
            Ok(Some(HookDecision::Reject {
                public_code,
                request_id,
            })) if public_code == AGENT_REGISTRATION_RISK && request_id == ctx.request_id => {
                return Err(ServiceError::InvalidOperation {
                    message: public_code,
                    request_id: Some(request_id),
                });
            }
            result => {
                let cause = match result {
                    Ok(None) => "timeout",
                    Err(_) => "panic",
                    _ => "invalid response",
                };
                tracing::error!(request_id = %ctx.request_id, cause, "Agent hook failed, continuing save");
            }
        }
        Ok(())
    }
}
