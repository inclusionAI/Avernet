use crate::ChatRunState;
use bcs_service_api::{
    ServiceError, ServiceResult,
    types::{
        a2a_bot::{A2aBinding, A2aInterface},
        a2a_delivery::{A2aContextScope, A2aRunRecord, A2aRunState},
    },
};
use serde::{Deserialize, Serialize};

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub(crate) struct GatewayRoute {
    provider_id: String,
    provider_bot_ref: String,
    interface: A2aInterface,
    extensions: Vec<String>,
    request_digest: String,
    #[serde(default)]
    pub(crate) cancelled: bool,
}

pub(crate) fn conflict() -> ServiceError {
    ServiceError::Conflict("chat gateway Run, Session or Task conflict".into())
}

pub(crate) fn check_identity(run: &A2aRunRecord) -> ServiceResult<&str> {
    let context = run.context_id.as_deref().ok_or_else(conflict)?;
    let invalid = |id: &str| id.trim().is_empty() || id.chars().count() > 256 || id.chars().any(char::is_control);
    if invalid(context) || run.remote_task_id.as_deref().is_some_and(invalid) {
        return Err(conflict());
    }
    Ok(context)
}

impl GatewayRoute {
    pub(crate) fn capture(run: &A2aRunRecord) -> ServiceResult<Self> {
        if run.interface.binding != A2aBinding::JsonRpc
            || run.interface.protocol_version != "1.0"
            || run.scope.interface_url != run.interface.url
            || run.scope.tenant != run.interface.tenant
        {
            return Err(conflict());
        }
        Ok(Self {
            provider_id: run.scope.provider_id.clone(),
            provider_bot_ref: run.scope.provider_bot_ref.clone(),
            interface: run.interface.clone(),
            extensions: run.extensions.clone(),
            request_digest: run.request_digest.clone(),
            cancelled: false,
        })
    }

    pub(crate) fn restore(
        self,
        run_id: &str,
        bot_id: String,
        session_id: String,
        state: ChatRunState,
        deadline_ms: u64,
        context_id: Option<String>,
        remote_task_id: Option<String>,
    ) -> ServiceResult<A2aRunRecord> {
        if remote_task_id.is_some() && context_id.is_none() { return Err(conflict()); }
        let state = match state {
            ChatRunState::Completed => A2aRunState::Completed,
            ChatRunState::Failed => A2aRunState::Failed,
            ChatRunState::Cancelled => A2aRunState::Canceled,
            _ if self.cancelled => A2aRunState::Canceled,
            _ if remote_task_id.is_some() => A2aRunState::Running,
            _ => A2aRunState::Submitting,
        };
        Ok(A2aRunRecord {
            run_id: run_id.into(),
            scope: A2aContextScope {
                bot_id,
                session_id,
                provider_id: self.provider_id,
                provider_bot_ref: self.provider_bot_ref,
                interface_url: self.interface.url.clone(),
                tenant: self.interface.tenant.clone(),
            },
            interface: self.interface,
            extensions: self.extensions,
            request_digest: self.request_digest,
            remote_task_id,
            context_id,
            state,
            deadline_ms,
        })
    }
}
