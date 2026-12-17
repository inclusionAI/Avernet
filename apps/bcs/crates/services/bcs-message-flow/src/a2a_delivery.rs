//! Admission, correlation, credential selection and exact cancellation for outbound A2A Runs.
use async_trait::async_trait;
use bcs_service_api::core::a2a_delivery::{
    A2aDeliveryCoreService, A2aRunChange, A2aSubmission, SubmissionStatus,
};
use bcs_service_api::port::repo::chat_run::ChatGatewayRepoPort;
use bcs_service_api::port::SecretAccessPort;
use bcs_service_api::types::{
    a2a::ChatGatewayConfig,
    a2a_auth::CHAT_GATEWAY,
    a2a_delivery::{A2aContextScope, A2aRunRecord, A2aRunState},
};
use bcs_service_api::{RedactedToken, ServiceError, ServiceResult};
use std::sync::Arc;

pub struct A2aDeliveryCoreServiceImpl {
    runs: Arc<dyn ChatGatewayRepoPort>,
    gateway: Option<(ChatGatewayConfig, Arc<dyn SecretAccessPort>)>,
}

impl A2aDeliveryCoreServiceImpl {
    pub fn new(runs: Arc<dyn ChatGatewayRepoPort>) -> Self {
        Self { runs, gateway: None }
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
    async fn check_submission(
        &self,
        run_id: &str,
        scope: &A2aContextScope,
        digest: &str,
    ) -> ServiceResult<SubmissionStatus> {
        if let Some(existing) = self.runs.gateway_run(run_id).await? {
            if &existing.scope != scope || existing.request_digest != digest {
                return Err(invalid("Run identity conflict"));
            }
            if existing.remote_task_id.is_some() {
                return Ok(SubmissionStatus::ExistingTask);
            }
            return Err(invalid(
                "submission already exists; query outcome before retry",
            ));
        }
        Ok(SubmissionStatus::Available)
    }

    async fn prepare(&self, submission: A2aSubmission) -> ServiceResult<A2aRunRecord> {
        if submission.credential_kind != CHAT_GATEWAY || !submission.group_id.is_empty() {
            return Err(invalid("only direct chat gateway delivery is enabled"));
        }
        let context_id = self.runs.dist_session(&submission.scope.session_id, &submission.scope.bot_id).await?;
        Ok(A2aRunRecord {
            run_id: submission.run_id,
            scope: submission.scope,
            interface: submission.interface,
            extensions: submission.extensions,
            request_digest: submission.request_digest,
            deadline_ms: submission.deadline_ms,
            context_id,
            remote_task_id: None,
            state: A2aRunState::Submitting,
        })
    }

    async fn reserve(&self, record: &A2aRunRecord) -> ServiceResult<()> {
        self.runs.reserve_gateway(record).await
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
            A2aRunChange::Canceled => {
                self.runs.confirm_gateway_cancel(record).await?;
                A2aRunState::Canceled
            }
            A2aRunChange::Failed => A2aRunState::Failed,
            A2aRunChange::Unknown => A2aRunState::Unknown,
        };
        Ok(())
    }

    async fn reconcile_tracking(&self, observed: &mut A2aRunRecord) -> ServiceResult<()> {
        let mut current = self
            .runs
            .gateway_run(&observed.run_id)
            .await?
            .ok_or_else(|| invalid("tracking correlation missing"))?;
        if !current.state.is_terminal()
            && current.remote_task_id.is_none()
            && current.run_id == observed.run_id
            && current.scope == observed.scope
            && current.interface == observed.interface
            && current.request_digest == observed.request_digest
            && (current.context_id.is_none() || current.context_id == observed.context_id)
        {
            current.remote_task_id.clone_from(&observed.remote_task_id);
            current.context_id.clone_from(&observed.context_id);
        }
        *observed = current;
        Ok(())
    }

    async fn cancel_target(&self, run_id: &str, scope: &A2aContextScope) -> ServiceResult<A2aRunRecord> {
        let record = self.runs.gateway_run(run_id).await?.ok_or_else(|| invalid("cancel Run not found"))?;
        if &record.scope != scope {
            return Err(invalid("cancel scope mismatch"));
        }
        Ok(record)
    }

    async fn confirm_canceled(&self, record: &mut A2aRunRecord) -> ServiceResult<bool> {
        for _ in 0..3 {
            if record.state.is_terminal() {
                return Ok(record.state == A2aRunState::Canceled);
            }
            match self.transition(record, A2aRunChange::Canceled).await {
                Ok(()) => return Ok(true),
                Err(ServiceError::Conflict(_)) => {}
                Err(error) => return Err(error),
            }
            *record = self
                .runs
                .gateway_run(&record.run_id)
                .await?
                .ok_or_else(|| invalid("cancel correlation missing"))?;
        }
        if record.state.is_terminal() {
            return Ok(record.state == A2aRunState::Canceled);
        }
        Err(invalid("cancel persistence unconfirmed"))
    }
}
