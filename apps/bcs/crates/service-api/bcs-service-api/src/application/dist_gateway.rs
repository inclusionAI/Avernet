//! Inbound distributed use cases. HTTP/A2A DTOs stay in delivery adapters.
use super::principal::CallerContext;
use async_trait::async_trait;
use bcs_dist_model::*;
use futures::stream::BoxStream;
pub use crate::port::dist_output::{FormattedOutputBody, FormattedOutputEvent};

/// Built by trusted authentication/tenant resolution, never deserialized from body.
#[derive(Debug, Clone)]
pub struct GatewayCaller {
    pub tenant: TenantId,
    pub caller: CallerContext,
}

#[derive(Debug, Clone, PartialEq)]
pub struct SubmitInput {
    pub target: SessionTarget,
    pub message_id: RequestId,
    pub session: Option<Sid>,
    pub task: Option<Tid>,
    pub interaction: Option<InteractionId>,
    pub content: Payload,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CancelTask {
    /// The target the request was addressed to; must be the task's session's.
    pub target: SessionTarget,
    pub tid: Tid,
    pub request_id: RequestId,
    pub reason: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum SubscribeMode {
    Snapshot,
    Resume(TaskCursor),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SubscribeTask {
    /// The target the request was addressed to; must be the task's session's.
    pub target: SessionTarget,
    pub tid: Tid,
    pub mode: SubscribeMode,
}

#[derive(Debug, Clone, PartialEq)]
pub enum TaskStreamItem {
    Snapshot {
        view: TaskView,
        cursor: Option<TaskCursor>,
    },
    ResumeAccepted {
        cursor: TaskCursor,
    },
    Events {
        events: Vec<FormattedOutputEvent>,
        cursor: TaskCursor,
    },
}

pub type TaskSubscription = BoxStream<'static, Result<TaskStreamItem, GatewayError>>;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ListTasks {
    /// The target the request was addressed to; must be the listed session's.
    pub target: SessionTarget,
    pub session: Option<Sid>,
    pub statuses: Vec<TaskStatus>,
    pub after: Option<PageToken>,
    pub limit: std::num::NonZeroU32,
}

/// The task state a wait ends on.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum WaitUntil {
    /// The task asks for input or authorization, or is finished.
    InputOrFinal,
    /// The task is finished.
    Final,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct WaitTask {
    /// The target the request was addressed to; must be the task's session's.
    pub target: SessionTarget,
    pub tid: Tid,
    pub until: WaitUntil,
    /// Coverage seen before the admission this wait follows. States at or
    /// before it don't end the wait (e.g. the question a reply answers).
    pub after: Option<EventId>,
    pub timeout: std::time::Duration,
}

#[derive(Debug, Clone, PartialEq)]
pub struct TaskPage {
    pub tasks: Vec<TaskView>,
    pub next: Option<PageToken>,
}

#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum GatewayError {
    #[error("access denied")]
    AccessDenied,
    #[error("task not found")]
    NotFound,
    #[error("request identity/content conflict")]
    Conflict,
    #[error("task is finished and cannot be canceled")]
    NotCancelable,
    #[error("session quarantined")]
    Quarantined,
    #[error("invalid input: {code}")]
    Invalid { code: String },
    #[error("dependency unavailable: {code}")]
    Unavailable { code: String },
    #[error("admission outcome unknown; retry the same request")]
    OutcomeUnknown { request_id: RequestId },
}

#[async_trait]
pub trait DistGatewayService: Send + Sync {
    /// Resolve authenticated scope, route, derive stable identity and admit.
    async fn submit(
        &self,
        caller: &GatewayCaller,
        request: SubmitInput,
    ) -> Result<AdmissionReceipt, GatewayError>;
    /// A session or task is reached only through the target it was created for:
    /// here and in every request that names an existing session or task, another
    /// target is answered as NotFound.
    async fn get_task(
        &self,
        caller: &GatewayCaller,
        target: &SessionTarget,
        tid: &Tid,
    ) -> Result<TaskView, GatewayError>;
    /// Snapshot@H continues at H; resume@C never follows an unrelated newer snapshot.
    async fn subscribe(
        &self,
        caller: &GatewayCaller,
        request: SubscribeTask,
    ) -> Result<TaskSubscription, GatewayError>;
    /// Returns once the task reaches the requested state and the stored view
    /// covers that event; at the timeout returns the current view.
    async fn wait_task(
        &self,
        caller: &GatewayCaller,
        request: WaitTask,
    ) -> Result<TaskView, GatewayError>;
    /// Receipt acknowledges a durable cancellation request, not remote cancellation.
    /// A finished task is refused with NotCancelable.
    async fn cancel(
        &self,
        caller: &GatewayCaller,
        request: CancelTask,
    ) -> Result<AdmissionReceipt, GatewayError>;
    async fn list_tasks(
        &self,
        caller: &GatewayCaller,
        request: ListTasks,
    ) -> Result<TaskPage, GatewayError>;
}

/// The persistent creation source of a session, task or request: the
/// entrance that derived its identity. A resource of one source is never
/// reached through another entrance, whatever caller and group a request
/// names; the check is part of the durable identity namespace, not a runtime
/// preference. (Plan T8 source isolation.)
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CreationSource {
    /// The legacy A2A JSON-RPC binding: session suffix is 16 plain hex
    /// characters.
    Rpc,
    /// The group REST/SSE binding of published FSM groups: session suffix
    /// carries the `g` namespace marker (`g<16 hex>`; hex can never contain
    /// `g`, so the two namespaces are disjoint and unambiguous).
    GroupA2a,
}

impl CreationSource {
    /// The creation source durably encoded in a session id's namespace, or
    /// `None` for a shape no entrance accepts. The group namespace suffix is
    /// exactly `g<16 hex>`; a legacy suffix is anything else a session id
    /// may be — hex cannot contain `g`, so the namespaces stay disjoint.
    pub fn of_sid(sid: &Sid) -> Option<Self> {
        let sid = &sid.0;
        if sid.is_empty() || sid.len() > 200 {
            return None;
        }
        let (shard, rest) = sid.split_once('.')?;
        let digits = shard.strip_prefix('s')?;
        if digits.is_empty()
            || digits.len() > 9
            || !digits.bytes().all(|b| b.is_ascii_digit())
            || rest.is_empty()
            || rest.len() > 256
            || rest
                .bytes()
                .any(|b| !(b.is_ascii_alphanumeric() || b == b'-' || b == b'_'))
        {
            return None;
        }
        match rest.strip_prefix('g') {
            Some(suffix) if suffix.len() == 16 && suffix.bytes().all(|b| b.is_ascii_hexdigit()) => {
                Some(Self::GroupA2a)
            }
            _ => Some(Self::Rpc),
        }
    }
}

