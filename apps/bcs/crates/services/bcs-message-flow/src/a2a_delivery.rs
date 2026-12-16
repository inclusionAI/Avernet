//! Admission, correlation, credential selection and exact cancellation for outbound A2A Runs.
use async_trait::async_trait;
use bcs_service_api::core::a2a_delivery::{
    A2aDeliveryCoreService, A2aRunChange, A2aSubmission, SubmissionStatus,
};
use bcs_service_api::port::repo::a2a_run::A2aRunRepoPort;
use bcs_service_api::port::SecretAccessPort;
use bcs_service_api::types::{
    a2a::{A2aBinding, ChatGatewayConfig},
    a2a_auth::{ANONYMOUS, CHAT_GATEWAY},
    a2a_delivery::{A2aContextScope, A2aRunRecord, A2aRunState},
};
use bcs_service_api::{ProviderCredentialRepoPort, RedactedToken, ServiceError, ServiceResult};
use std::{
    sync::Arc,
    time::{SystemTime, UNIX_EPOCH},
};

pub struct A2aDeliveryCoreServiceImpl {
    runs: Arc<dyn A2aRunRepoPort>,
    credentials: Arc<dyn ProviderCredentialRepoPort>,
    gateway: Option<(ChatGatewayConfig, Arc<dyn SecretAccessPort>)>,
}

impl A2aDeliveryCoreServiceImpl {
    pub fn new(
        runs: Arc<dyn A2aRunRepoPort>,
        credentials: Arc<dyn ProviderCredentialRepoPort>,
    ) -> Self {
        Self { runs, credentials, gateway: None }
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

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as u64
}

#[async_trait]
impl A2aDeliveryCoreService for A2aDeliveryCoreServiceImpl {
    async fn check_submission(
        &self,
        run_id: &str,
        scope: &A2aContextScope,
        digest: &str,
    ) -> ServiceResult<SubmissionStatus> {
        if let Some(existing) = self.runs.get(run_id).await? {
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
        if !self.runs.active(scope).await?.is_empty() {
            return Err(invalid("context already has active or unknown work"));
        }
        Ok(SubmissionStatus::Available)
    }

    async fn prepare(&self, submission: A2aSubmission) -> ServiceResult<A2aRunRecord> {
        let context_id = self.runs.context(&submission.scope).await?;
        Ok(A2aRunRecord {
            message_id: submission.run_id.clone(),
            run_id: submission.run_id,
            scope: submission.scope,
            group_id: submission.group_id,
            interface: submission.interface,
            credential_kind: submission.credential_kind,
            extensions: submission.extensions,
            request_digest: submission.request_digest,
            deadline_ms: submission.deadline_ms,
            budget: submission.budget,
            context_id,
            remote_task_id: None,
            task_version: None,
            state: A2aRunState::Submitting,
            pending_input: None,
            updated_at_ms: now_ms(),
            version: 1,
        })
    }

    async fn reserve(&self, record: &A2aRunRecord) -> ServiceResult<()> {
        if !self.runs.create(record).await? {
            return Err(invalid("submission already reserved"));
        }
        Ok(())
    }

    async fn bearer(&self, record: &A2aRunRecord) -> ServiceResult<Option<RedactedToken>> {
        if record.credential_kind == CHAT_GATEWAY {
            let (gateway, access) = self.gateway.as_ref().ok_or_else(|| invalid("chat gateway unavailable"))?;
            if gateway.validate().is_err()
                || matches!(record.scope.bot_id.trim(), "" | "." | "..")
                || record.interface.binding != A2aBinding::JsonRpc
                || record.interface.protocol_version != "1.0"
                || record.interface.tenant != record.scope.tenant
                || record.interface.url != record.scope.interface_url
                || record.interface.url != gateway.endpoint(&record.scope.bot_id)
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
            return Ok(Some(RedactedToken::new(token)));
        }
        if record.credential_kind == ANONYMOUS {
            return Ok(None);
        }
        let credential = self
            .credentials
            .get_credential_by_kind(&record.scope.provider_id, &record.credential_kind)
            .await?
            .ok_or_else(|| invalid("credential unavailable"))?;
        if credential.disabled || credential.secret_value.trim().is_empty() {
            return Err(invalid("credential unavailable"));
        }
        Ok(Some(RedactedToken::new(credential.secret_value)))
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
        let allowed = match &change {
            A2aRunChange::BindTask { .. } | A2aRunChange::InitialLimit(_) => {
                record.state == A2aRunState::Submitting
            }
            A2aRunChange::AwaitInput { .. } | A2aRunChange::InputReceipt(_) => {
                matches!(
                    record.state,
                    A2aRunState::Running | A2aRunState::InputRequired
                )
            }
            A2aRunChange::Resume(_) => record.state == A2aRunState::InputRequired,
            A2aRunChange::Completed
            | A2aRunChange::Failed
            | A2aRunChange::Canceled
            | A2aRunChange::Unknown => true,
        };
        if !allowed {
            return Err(invalid("invalid Run state transition"));
        }
        let mut next = record.clone();
        next.state = match change {
            A2aRunChange::BindTask {
                task_id,
                context_id,
            } => {
                if task_id.is_empty()
                    || record
                        .remote_task_id
                        .as_ref()
                        .is_some_and(|id| id != &task_id)
                {
                    return Err(invalid("remote Task changed"));
                }
                // A failed first write still needs the observed Task ID for exact remote cleanup.
                record.observe_context(Some(context_id))?;
                record.remote_task_id = Some(task_id);
                next.remote_task_id.clone_from(&record.remote_task_id);
                next.context_id.clone_from(&record.context_id);
                A2aRunState::Running
            }
            A2aRunChange::Completed => A2aRunState::Completed,
            A2aRunChange::Failed => A2aRunState::Failed,
            A2aRunChange::Canceled => A2aRunState::Canceled,
            A2aRunChange::Unknown => A2aRunState::Unknown,
            A2aRunChange::InitialLimit(change) => {
                next.budget = Some(change.state);
                next.deadline_ms = change.deadline_ms;
                A2aRunState::Submitting
            }
            A2aRunChange::AwaitInput { budget, message } => {
                next.budget = Some(budget.state);
                next.deadline_ms = budget.deadline_ms;
                next.pending_input = Some(message);
                A2aRunState::InputRequired
            }
            A2aRunChange::Resume(change) => {
                next.budget = Some(change.state);
                next.deadline_ms = change.deadline_ms;
                A2aRunState::Running
            }
            A2aRunChange::InputReceipt(message) => {
                next.pending_input = Some(message);
                record.state
            }
        };
        next.version = record
            .version
            .checked_add(1)
            .ok_or_else(|| invalid("correlation version exhausted"))?;
        next.updated_at_ms = now_ms();
        *record = self
            .runs
            .compare_and_set(&next, record.version)
            .await?
            .ok_or_else(|| {
                ServiceError::Conflict(
                    "A2A run/Task correlation changed or already terminal".into(),
                )
            })?;
        Ok(())
    }

    async fn reconcile_tracking(&self, observed: &mut A2aRunRecord) -> ServiceResult<()> {
        let mut current = self
            .runs
            .get(&observed.run_id)
            .await?
            .ok_or_else(|| invalid("tracking correlation missing"))?;
        if !current.state.is_terminal()
            && current.remote_task_id.is_none()
            && current.run_id == observed.run_id
            && current.scope == observed.scope
            && current.group_id == observed.group_id
            && current.interface == observed.interface
            && current.message_id == observed.message_id
            && current.request_digest == observed.request_digest
            && current.credential_kind == observed.credential_kind
            && (current.context_id.is_none() || current.context_id == observed.context_id)
        {
            current.remote_task_id.clone_from(&observed.remote_task_id);
            current.context_id.clone_from(&observed.context_id);
        }
        *observed = current;
        Ok(())
    }

    async fn cancel_target(
        &self,
        run_id: Option<&str>,
        scope: &A2aContextScope,
        group_id: &str,
    ) -> ServiceResult<A2aRunRecord> {
        let record = if let Some(run_id) = run_id {
            self.runs
                .get(run_id)
                .await?
                .ok_or_else(|| invalid("cancel Run not found"))?
        } else {
            let mut active = self.runs.active(scope).await?;
            if active.len() != 1 {
                return Err(invalid("cancel scope is absent or ambiguous"));
            }
            active.remove(0)
        };
        if record.scope.bot_id != scope.bot_id
            || record.scope.provider_id != scope.provider_id
            || record.scope.provider_bot_ref != scope.provider_bot_ref
            || record.scope.session_id != scope.session_id
            || record.group_id != group_id
        {
            return Err(invalid("cancel scope mismatch"));
        }
        Ok(record)
    }

    async fn ensure_task_cancelable(&self, record: &A2aRunRecord) -> ServiceResult<()> {
        if self.runs.has_other_active_task_run(record).await? {
            return Err(invalid(
                "shared Task has another active Run; run-scoped cancellation would widen scope",
            ));
        }
        Ok(())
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
                .get(&record.run_id)
                .await?
                .ok_or_else(|| invalid("cancel correlation missing"))?;
        }
        if record.state.is_terminal() {
            return Ok(record.state == A2aRunState::Canceled);
        }
        Err(invalid("cancel persistence unconfirmed"))
    }

    async fn waiting_input(&self, run_id: &str) -> ServiceResult<A2aRunRecord> {
        let record = self
            .runs
            .get(run_id)
            .await?
            .ok_or_else(|| invalid("input Run missing"))?;
        if record.state != A2aRunState::InputRequired {
            return Err(invalid("input scope mismatch or Run is not waiting"));
        }
        Ok(record)
    }
}
