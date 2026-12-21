//! Resolve caller-assigned A2A contexts against the deployment directory before Cell routing.
use crate::{identity::caller_sid, invalid, parse_session, scope_of, submit::directory_error};
use bcs_dist_model::*;
use bcs_service_api::{
    application::dist_gateway::{GatewayCaller, GatewayError},
    port::{
        dist_agent::DistSessionDirectoryPort,
        external_session::{ExternalSession, ExternalSessionDirectoryPort},
        repo::distributed::common::StoreError,
    },
};
use serde_json::Value;
use std::sync::Arc;

pub fn parse_context_mode(mode: Option<&Value>, context: Option<&str>) -> Result<ContextMode, GatewayError> {
    match mode {
        None => Ok(ContextMode::DownstreamAssigned),
        Some(Value::String(value)) if value == "caller_provided" => {
            if !context.is_some_and(valid_context_id) {
                return Err(invalid("external_context_id"));
            }
            Ok(ContextMode::CallerProvided)
        }
        Some(_) => Err(invalid("context_mode")),
    }
}

pub struct ExternalSessionRouter {
    bindings: Arc<dyn ExternalSessionDirectoryPort>,
    targets: Arc<dyn DistSessionDirectoryPort>,
    shards: u32,
    ttl_secs: u32,
}

impl ExternalSessionRouter {
    pub fn new(
        bindings: Arc<dyn ExternalSessionDirectoryPort>,
        targets: Arc<dyn DistSessionDirectoryPort>,
        shards: u32,
        ttl_secs: u32,
    ) -> Self {
        Self { bindings, targets, shards, ttl_secs }
    }

    async fn authorize(
        &self, caller: &GatewayCaller, target: &SessionTarget, external: &str,
    ) -> Result<TaskScope, GatewayError> {
        let scope = scope_of(caller)?;
        if !matches!(target, SessionTarget::DirectAgent { .. }) || target.id().is_empty() || !valid_context_id(external) {
            return Err(invalid("external_session_identity"));
        }
        self.targets.authorize(&scope, target).await.map_err(directory_error)?;
        Ok(scope)
    }

    pub async fn lookup(
        &self, caller: &GatewayCaller, target: &SessionTarget, external: &str,
    ) -> Result<Option<ExternalSession>, GatewayError> {
        let scope = self.authorize(caller, target, external).await?;
        self.bindings.lookup(&scope, target, external).await.map_err(store_error)?
            .map(|record| checked(record, &scope, target, external)).transpose()
    }

    /// Called only on a confirmed miss. The winner can belong to a different Cell.
    pub async fn claim(
        &self, caller: &GatewayCaller, target: &SessionTarget, external: &str,
        home: &str, now: TimestampMillis,
    ) -> Result<ExternalSession, GatewayError> {
        let scope = self.authorize(caller, target, external).await?;
        let expires_at_ms = match self.ttl_secs {
            0 => TimestampMillis(0),
            ttl => TimestampMillis(now.0.checked_add(i64::from(ttl) * 1000)
                .ok_or_else(|| invalid("session_deadline_range"))?),
        };
        let sid = caller_sid(target, external, now, self.shards, home);
        parse_session(&sid)?;
        let proposal = ExternalSession {
            scope: scope.clone(), target: target.clone(), external_context_id: external.to_owned(),
            sid, created_at: now, expires_at_ms,
        };
        let winner = self.bindings.claim(&proposal).await.map_err(store_error)?;
        checked(winner, &scope, target, external)
    }
}

fn checked(
    record: ExternalSession, scope: &TaskScope, target: &SessionTarget, external: &str,
) -> Result<ExternalSession, GatewayError> {
    if record.scope != *scope || record.target != *target || record.external_context_id != external
        || parse_session(&record.sid).is_err()
    {
        return Err(GatewayError::Unavailable { code: "external_session_inconsistent".into() });
    }
    Ok(record)
}

fn store_error(error: StoreError) -> GatewayError {
    match error {
        StoreError::Invalid { code } if code == "external_session_scope_conflict" => GatewayError::NotFound,
        _ => GatewayError::Unavailable { code: "external_session_directory_unavailable".into() },
    }
}
