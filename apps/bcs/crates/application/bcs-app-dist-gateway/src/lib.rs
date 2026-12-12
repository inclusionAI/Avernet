//! Gateway use cases of the distributed executor plane.
//!
//! [`DistGateway`] implements `DistGatewayService` for delivery adapters. It
//! resolves the caller's scope, derives stable identities, builds the admission
//! command, and orchestrates query, subscription, waiting, cancel and listing
//! over the core service. Transport types stay in the adapters; storage stays
//! behind the core.
//!
//! [`DistGatewayConfig::with_session_id_prefix`] namespaces newly generated
//! session identities. Explicit session and task identities keep their
//! existing format and validation. [`DistGatewayConfig::with_future_cursor_retry`]
//! enables a single retry of an ahead-of-stream resume, followed by snapshot
//! restoration from the observed stream tail if it remains ahead.

mod directory;
mod error;
mod identity;
mod submit;
mod subscribe;
mod wait;

pub use directory::DirectSessionDirectory;
pub use identity::{parse_session, session_of_task};

use async_trait::async_trait;
use bcs_dist_model::*;
use bcs_service_api::application::dist_gateway::*;
use bcs_service_api::application::principal::CallerContext;
use bcs_service_api::core::dist_gateway::{
    CoreTaskQuery, DistGatewayCoreError, DistGatewayCoreService,
};
use bcs_service_api::port::dist_agent::DistSessionDirectoryPort;
use error::core_error;
use std::num::NonZeroU32;
use std::sync::Arc;
use std::time::Duration;

#[derive(Debug, Clone)]
pub struct DistGatewayConfig {
    /// Number of shards new sessions are spread over. Must not change while
    /// clients may still retry a first message: the session id is derived
    /// from the request and this count.
    pub shard_count: u32,
    /// Optional namespace in newly derived session IDs. Keep it stable for
    /// as long as clients may retry their first messages.
    pub session_id_prefix: Option<String>,
    /// Retry once after this delay when a resume position is ahead of the
    /// available stream, then restore from a snapshot if still ahead.
    pub future_cursor_retry: Option<Duration>,
    /// Pause between task reads while waiting for the snapshot to cover an event.
    pub snapshot_cover_retry: Duration,
    /// Longest such wait; afterwards the stored snapshot is returned as is.
    pub snapshot_cover_limit: Duration,
    /// Largest page of a task listing.
    pub max_page: NonZeroU32,
}

impl DistGatewayConfig {
    pub fn new(shard_count: u32) -> Self {
        Self {
            shard_count,
            session_id_prefix: None,
            future_cursor_retry: None,
            snapshot_cover_retry: Duration::from_millis(50),
            snapshot_cover_limit: Duration::from_secs(2),
            max_page: NonZeroU32::new(50).unwrap_or(NonZeroU32::MIN),
        }
    }

    pub fn with_session_id_prefix(mut self, prefix: impl Into<String>) -> Self {
        self.session_id_prefix = Some(prefix.into());
        self
    }

    pub fn with_future_cursor_retry(mut self, delay: Duration) -> Self {
        self.future_cursor_retry = Some(delay);
        self
    }
}

pub struct DistGateway {
    now: Arc<dyn Fn() -> TimestampMillis + Send + Sync>,
    core: Arc<dyn DistGatewayCoreService>,
    directory: Arc<dyn DistSessionDirectoryPort>,
    config: DistGatewayConfig,
}

impl DistGateway {
    /// Requires a positive shard count and, if present, a valid session ID prefix.
    pub fn new(
        core: Arc<dyn DistGatewayCoreService>,
        directory: Arc<dyn DistSessionDirectoryPort>,
        config: DistGatewayConfig,
    ) -> Result<Self, GatewayError> {
        if config.shard_count == 0 {
            return Err(invalid("shard_count_zero"));
        }
        if config.session_id_prefix.as_deref().is_some_and(|prefix| {
            !(1..=32).contains(&prefix.len())
                || !prefix.bytes().all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || byte == b'-')
        }) {
            return Err(invalid("session_id_prefix"));
        }
        Ok(Self {
            now: Arc::new(|| {
                let elapsed = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)
                    .unwrap_or_default();
                TimestampMillis(i64::try_from(elapsed.as_millis()).unwrap_or(i64::MAX))
            }),
            core,
            directory,
            config,
        })
    }
}

impl DistGateway {
    pub fn with_clock(mut self, now: Arc<dyn Fn() -> TimestampMillis + Send + Sync>) -> Self {
        self.now = now;
        self
    }

    /// A session is reached only through the target it was created for. The
    /// frozen spec holds that target; another one is answered as NotFound, so a
    /// caller learns nothing about sessions it did not address.
    pub(crate) async fn check_target(
        &self,
        scope: &TaskScope,
        sid: &Sid,
        target: &SessionTarget,
    ) -> Result<(), GatewayError> {
        let frozen = self.core.session_target(scope, sid).await.map_err(core_error)?;
        if &frozen == target {
            Ok(())
        } else {
            Err(GatewayError::NotFound)
        }
    }
}

pub(crate) fn invalid(code: &str) -> GatewayError {
    GatewayError::Invalid {
        code: code.to_owned(),
    }
}

/// The authorization scope of a caller: its tenant and a principal that names
/// the kind of identity, so a bot and a human with the same id never collide.
pub(crate) fn scope_of(caller: &GatewayCaller) -> Result<TaskScope, GatewayError> {
    let principal = match &caller.caller {
        CallerContext::Public => return Err(GatewayError::AccessDenied),
        CallerContext::Human(actor) => format!("human:{}", actor.actor_id),
        CallerContext::Bot(actor) => format!("bot:{}", actor.bot_uuid),
        CallerContext::Integration(client) => format!("integration:{}", client.client_id),
        CallerContext::Admin(actor) => format!("admin:{}", actor.actor_id),
    };
    if caller.tenant.0.is_empty() {
        return Err(GatewayError::AccessDenied);
    }
    Ok(TaskScope {
        tenant: caller.tenant.clone(),
        principal: PrincipalId(principal),
    })
}

#[async_trait]
impl DistGatewayService for DistGateway {
    async fn submit(
        &self,
        caller: &GatewayCaller,
        request: SubmitInput,
    ) -> Result<AdmissionReceipt, GatewayError> {
        submit::submit(self, caller, request).await
    }

    async fn get_task(
        &self,
        caller: &GatewayCaller,
        target: &SessionTarget,
        tid: &Tid,
    ) -> Result<TaskView, GatewayError> {
        let scope = scope_of(caller)?;
        let sid = session_of_task(tid)?;
        self.check_target(&scope, &sid, target).await?;
        self.core.get_task(&scope, tid).await.map_err(core_error)
    }

    async fn subscribe(
        &self,
        caller: &GatewayCaller,
        request: SubscribeTask,
    ) -> Result<TaskSubscription, GatewayError> {
        subscribe::subscribe(self, caller, request).await
    }

    async fn wait_task(
        &self,
        caller: &GatewayCaller,
        request: WaitTask,
    ) -> Result<TaskView, GatewayError> {
        wait::wait_task(self, caller, request).await
    }

    async fn cancel(
        &self,
        caller: &GatewayCaller,
        request: CancelTask,
    ) -> Result<AdmissionReceipt, GatewayError> {
        submit::cancel(self, caller, request).await
    }

    async fn list_tasks(
        &self,
        caller: &GatewayCaller,
        request: ListTasks,
    ) -> Result<TaskPage, GatewayError> {
        let scope = scope_of(caller)?;
        let Some(sid) = request.session else {
            return Err(invalid("session_filter_required"));
        };
        parse_session(&sid)?;
        self.check_target(&scope, &sid, &request.target).await?;
        let query = CoreTaskQuery {
            sid: Some(sid),
            statuses: request.statuses,
            after: request.after,
            limit: request.limit.min(self.config.max_page),
        };
        let page = self.core.list_tasks(&scope, query).await.map_err(|error| match error {
            // The store rejected the token's format: invalid input, not a
            // failed dependency a client should retry.
            DistGatewayCoreError::Unavailable { code } if code == "page_token" => invalid("page_token"),
            other => core_error(other),
        })?;
        Ok(TaskPage {
            tasks: page.tasks,
            next: page.next,
        })
    }
}
