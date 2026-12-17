//! Admission, correlation, credential selection and exact cancellation for outbound A2A Runs.
use async_trait::async_trait;
use bcs_service_api::core::a2a_delivery::{
    A2aDeliveryCoreService, A2aRunChange, A2aSubmission, SubmissionStatus,
};
use bcs_service_api::port::repo::chat_run::{ChatGatewayRepoPort, ChatGatewayRun};
use crate::a2a_chat::ChatRunStore;
use bcs_service_api::port::SecretAccessPort;
use bcs_service_api::types::{
    a2a::{A2aInterface, ChatGatewayConfig},
    a2a_auth::CHAT_GATEWAY,
    a2a_delivery::{A2aContextScope, A2aRunRecord, A2aRunState},
};
use bcs_service_api::{RedactedToken, ServiceError, ServiceResult};
use std::sync::Arc;

pub struct A2aDeliveryCoreServiceImpl {
    runs: Arc<dyn ChatGatewayRepoPort>,
    chats: Arc<ChatRunStore>,
    gateway: Option<(ChatGatewayConfig, Arc<dyn SecretAccessPort>)>,
}

impl A2aDeliveryCoreServiceImpl {
    pub fn new(runs: Arc<dyn ChatGatewayRepoPort>, chats: Arc<ChatRunStore>) -> Self {
        Self { runs, chats, gateway: None }
    }

    async fn lookup(&self, run_id: &str, scope: &A2aContextScope) -> ServiceResult<ChatGatewayRun> {
        let run = self.runs.gateway_run(run_id).await?.ok_or_else(|| invalid("Run not found"))?;
        if run.bot_id != scope.bot_id || run.session_id != scope.session_id {
            return Err(invalid("Run identity conflict"));
        }
        Ok(run)
    }

    pub fn with_chat_gateway(mut self, config: ChatGatewayConfig, access: Arc<dyn SecretAccessPort>) -> Self {
        self.gateway = Some((config, access));
        self
    }
}

fn invalid(message: &str) -> ServiceError {
    ServiceError::InvalidOperation {
        message: format!("A2A: {message}"),
        request_id: None,
    }
}

#[async_trait]
impl A2aDeliveryCoreService for A2aDeliveryCoreServiceImpl {
    fn prepare(&self, submission: A2aSubmission) -> ServiceResult<A2aRunRecord> {
        if submission.credential_kind != CHAT_GATEWAY || !submission.group_id.is_empty() {
            return Err(invalid("only direct chat gateway delivery is enabled"));
        }
        Ok(A2aRunRecord {
            run_id: submission.run_id,
            scope: submission.scope,
            interface: submission.interface,
            extensions: submission.extensions,
            deadline_ms: submission.deadline_ms,
            context_id: None,
            remote_task_id: None,
            state: A2aRunState::Submitting,
        })
    }

    async fn reserve(&self, record: &mut A2aRunRecord) -> ServiceResult<SubmissionStatus> {
        let current = self.lookup(&record.run_id, &record.scope).await?;
        if current.state.is_terminal() {
            return Err(invalid("Run already terminal"));
        }
        if current.remote_task_id.is_some() {
            return Ok(SubmissionStatus::ExistingTask);
        }
        record.context_id = current.context_id;
        if record.context_id.is_none() {
            let claimed = self.runs.claim_first_session(record).await?;
            let session = self.runs.dist_session(&record.scope.session_id, &record.scope.bot_id).await;
            if claimed && !matches!(session, Ok(None)) {
                self.runs.release_first_session(record).await?;
            }
            record.context_id = session?;
            if record.context_id.is_none() && !claimed {
                return Err(ServiceError::DeliveryNotSent { code: "a2a_session_establishing", retryable: true });
            }
        }
        Ok(SubmissionStatus::Available)
    }

    async fn release_first_session(&self, record: &A2aRunRecord) -> ServiceResult<()> {
        self.runs.release_first_session(record).await
    }

    async fn bearer(&self, record: &A2aRunRecord) -> ServiceResult<RedactedToken> {
        let (gateway, access) = self.gateway.as_ref().ok_or_else(|| invalid("chat gateway unavailable"))?;
        if !gateway.accepts_interface(&record.scope.bot_id, &record.interface)
            || record.interface.tenant != record.scope.tenant
            || record.interface.url != record.scope.interface_url
        {
            return Err(invalid("chat gateway destination mismatch"));
        }
        let secret = access.get_secret(&gateway.token_secret).await.map_err(|error| match error {
            bcs_service_api::port::SecretAccessError::Unavailable(_) =>
                ServiceError::InternalError("chat gateway credential backend unavailable".into()),
            _ => invalid("chat gateway credential unavailable"),
        })?;
        let token = secret.value.trim();
        if token.is_empty() || !token.bytes().all(|byte| byte.is_ascii_graphic()) {
            return Err(invalid("chat gateway credential unavailable"));
        }
        Ok(RedactedToken::new(token))
    }

    async fn transition(
        &self,
        record: &mut A2aRunRecord,
        change: A2aRunChange,
    ) -> ServiceResult<()> {
        if record.state.is_terminal() {
            return Err(ServiceError::Conflict(
                "A2A run/Task correlation changed or already terminal".into(),
            ));
        }
        if record.context_id.is_none() && matches!(change, A2aRunChange::Completed | A2aRunChange::Failed)
            && self.runs.release_first_session(record).await.is_err()
        {
            tracing::warn!(run_id = %record.run_id, "first gateway session claim will expire");
        }
        record.state = match change {
            A2aRunChange::BindTask { task_id, context_id } => {
                if record.state != A2aRunState::Submitting || task_id.is_empty() || record.remote_task_id.is_some() {
                    return Err(invalid("invalid Task binding"));
                }
                let first_session = record.context_id.is_none();
                record.observe_context(Some(context_id))?;
                record.remote_task_id = Some(task_id);
                self.runs.bind_gateway(record, first_session).await?;
                A2aRunState::Running
            }
            A2aRunChange::Completed => {
                if record.remote_task_id.is_none() && record.context_id.is_some() {
                    match self.runs.dist_session(&record.scope.session_id, &record.scope.bot_id).await? {
                        None => self.runs.bind_gateway(record, true).await?,
                        Some(saved) if Some(&saved) == record.context_id.as_ref() => {}
                        Some(_) => return Err(invalid("remote context changed")),
                    }
                }
                A2aRunState::Completed
            }
            A2aRunChange::Canceled => A2aRunState::Canceled,
            A2aRunChange::Failed => A2aRunState::Failed,
            A2aRunChange::Unknown => A2aRunState::Unknown,
        };
        Ok(())
    }

    async fn reconcile_tracking(&self, observed: &mut A2aRunRecord) -> ServiceResult<()> {
        let current = self.lookup(&observed.run_id, &observed.scope).await?;
        if current.remote_task_id.is_some() && current.remote_task_id != observed.remote_task_id {
            return Err(invalid("tracking Task mismatch"));
        }
        observed.observe_context(current.context_id)?;
        observed.state = current.state;
        Ok(())
    }

    async fn cancel_target(
        &self, run_id: &str, scope: A2aContextScope, interface: A2aInterface,
    ) -> ServiceResult<A2aRunRecord> {
        let current = self.lookup(run_id, &scope).await?;
        if !current.state.is_terminal() && (current.remote_task_id.is_none() || current.context_id.is_none()) {
            return Err(invalid("cancel requires a bound Task"));
        }
        Ok(A2aRunRecord {
            run_id: current.run_id, scope, interface, extensions: Vec::new(), state: current.state,
            remote_task_id: current.remote_task_id, context_id: current.context_id, deadline_ms: current.deadline_ms,
        })
    }

    async fn confirm_canceled(&self, record: &mut A2aRunRecord) -> ServiceResult<bool> {
        for _ in 0..3 {
            let current = self.lookup(&record.run_id, &record.scope).await?;
            if current.remote_task_id.is_none() || current.remote_task_id != record.remote_task_id
                || current.context_id != record.context_id {
                return Err(invalid("cancel Task mismatch"));
            }
            if current.state.is_terminal() {
                return Ok(current.state == A2aRunState::Canceled);
            }
            if current.managed || self.chats.mark_cancelled(&record.run_id).await {
                record.state = A2aRunState::Canceled;
                return Ok(true);
            }
        }
        Err(invalid("cancel persistence unconfirmed"))
    }
}
