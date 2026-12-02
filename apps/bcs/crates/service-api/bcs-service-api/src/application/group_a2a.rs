//! Group A2A call use-case contracts (group A2A publication spec §5).
//!
//! The anonymous HTTP entry receives three inputs per operation: the
//! addressed group, a `DeclaredCaller` carried ONLY by the versioned group
//! extensions, and one `GroupOperation` that deliberately carries no copy
//! of the caller identity (spec §5: 来源上下文不是经验证的 principal，也
//! 不进 GroupOperation)。`DeclaredCaller` is never converted into a
//! `GatewayCaller` or any authenticated identity; callers are told apart
//! by `id` alone — the display name is presentation only. The call use
//! case judges effective publication on the T3 read plane BEFORE the
//! execution seam; with no executor mounted the seam answers the typed
//! `GROUP_EXECUTION_NOT_CONFIGURED` refusal.

use super::dist_gateway::GatewayError;

/// The self-declared caller carried by the required group-caller extension
/// U. Not a credential and not a trusted principal; distinguishing callers
/// uses `id` verbatim, `name` is display-only (spec §5).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DeclaredCaller {
    /// Non-blank application or Bot identifier, verbatim.
    pub id: String,
    /// Optional display name; never an identity key.
    pub name: Option<String>,
}

/// One of the six standard group HTTP operations, with the caller identity
/// copy removed. Send/Stream lift `includeProgress` and the original
/// `message.contextId` into explicit fields; every operation preserves the
/// rest of its original standard wire parameters untouched.
#[derive(Debug, Clone, PartialEq)]
pub enum GroupOperation {
    /// `POST /message:send`.
    Send(Box<GroupSendOperation>),
    /// `POST /message:stream`.
    Stream(Box<GroupSendOperation>),
    /// `GET /tasks`.
    List(Box<GroupListOperation>),
    /// `GET /tasks/{id}`.
    Get(Box<GroupTaskOperation>),
    /// `POST /tasks/{id}:subscribe` (REST binding: POST only).
    Subscribe(Box<GroupTaskOperation>),
    /// `POST /tasks/{id}:cancel`.
    Cancel(Box<GroupTaskOperation>),
}

/// Send/Stream application input. The `request` carries the original
/// standard `SendMessageRequest` wire object minus the group extension
/// parameters (`metadata[U]` and `metadata.includeProgress` are removed);
/// unrelated metadata — including every `message.metadata` namespace — is
/// preserved untouched.
#[derive(Debug, Clone, PartialEq)]
pub struct GroupSendOperation {
    /// The original request wire object with the extension parameters
    /// stripped; never contains a copy of the declared caller.
    pub request: serde_json::Value,
    /// `message.messageId`, as sent (retry/dedup belongs to the executor).
    pub message_id: String,
    /// The original `message.contextId`, passed through without mapping or
    /// substitution (`contextId = Session.id` when an executor exists).
    pub context_id: Option<String>,
    /// `includeProgress` resolved at the boundary: `false` when omitted or
    /// explicitly false; `true` when explicitly true with extension P
    /// activated.
    pub include_progress: bool,
}

/// List application input: the original `GET /tasks` query parameters as
/// one object, untouched. Includes the standard pagination fields
/// (`pageSize`, `pageToken`, `historyLength`, …) plus any future standard
/// filtering parameters; never contains a caller copy.
#[derive(Debug, Clone, PartialEq)]
pub struct GroupListOperation {
    pub parameters: serde_json::Value,
}

/// Task-addressed application input for Get/Subscribe/Cancel. `task_id` is
/// the path identifier after consistency checks; `parameters` carries the
/// remaining standard REST-binding parameters (query or body) with the
/// caller parameter removed.
#[derive(Debug, Clone, PartialEq)]
pub struct GroupTaskOperation {
    pub task_id: String,
    pub parameters: serde_json::Value,
}

/// The reply families of the six operations on the standard HTTP+JSON
/// binding. Bodies travel as the standard wire projections; no BCS
/// envelope is added. The stream variant holds no Debug payload (it is a
/// live event stream), so only the family name prints.
pub enum GroupReply {
    /// `POST /message:send` — the `SendMessageResponse` tagged union.
    SendMessage(serde_json::Value),
    /// `POST /message:stream` — an opened `text/event-stream` emitting
    /// standard `StreamResponse` JSON events. Only produced on success; a
    /// pre-stream failure never opens an SSE response.
    Stream(futures::stream::BoxStream<'static, Result<serde_json::Value, GatewayError>>),
    /// `GET /tasks/{id}` and `POST /tasks/{id}:cancel` — the Task body.
    Task(serde_json::Value),
    /// `GET /tasks` — the `ListTasksResponse` body.
    ListTasks(serde_json::Value),
}

impl std::fmt::Debug for GroupReply {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::SendMessage(value) => f.debug_tuple("SendMessage").field(value).finish(),
            // A live event stream prints only its family.
            Self::Stream(_) => f.write_str("GroupReply::Stream(..)"),
            Self::Task(value) => f.debug_tuple("Task").field(value).finish(),
            Self::ListTasks(value) => f.debug_tuple("ListTasks").field(value).finish(),
        }
    }
}

/// The application translation of the phase-1 call conditions (spec §5
/// matrix): the use case itself answers the publication rows; execution
/// refusals travel as the seam's `GatewayError`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum GroupCallError {
    /// Authoritative not-published decision → 404 `GROUP_NOT_PUBLISHED`.
    NotPublished,
    /// Authoritative snapshot read/decode fault → 503
    /// `PUBLICATION_UNAVAILABLE`; the detail is diagnostics only and never
    /// shown on the wire.
    PublicationUnavailable(String),
    /// The execution seam answered a typed refusal. Phase 1 answers
    /// `GatewayError::Unavailable { code: "GROUP_EXECUTION_NOT_CONFIGURED" }`;
    /// phase 2 adds the execution-time rows of the spec §5 matrix.
    Seam(GatewayError),
}

impl std::fmt::Display for GroupCallError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::NotPublished => write!(f, "group is not published"),
            Self::PublicationUnavailable(detail) => {
                write!(f, "group publication read unavailable: {detail}")
            }
            Self::Seam(error) => write!(f, "group execution seam refused: {error}"),
        }
    }
}

/// The transport-independent execution seam reserved for phase 2 (spec §1:
/// 一期没有 FSM 执行器；二期只为 StateMachine 接入执行). Phase 1 mounts
/// `UnconfiguredGroupExecution`, which holds no identity store, does no
/// Store writes, owns no queue and no downstream client.
#[async_trait::async_trait]
pub trait GroupExecutionService: Send + Sync {
    /// Execute one operation for one declared caller on one group. The
    /// implementation must not consult or fabricate a tenant, an
    /// authenticated principal, or any principal-derived permission.
    async fn execute(
        &self,
        group: &str,
        who: &DeclaredCaller,
        operation: GroupOperation,
    ) -> Result<GroupReply, GatewayError>;
}

/// The group A2A call use case: it judges effective publication through the
/// SAME T3 read plane the public Card serves from, and only then hands the
/// declared caller and the operation to the execution seam. Publication
/// refusal answers before any executor call (spec §5: 撤卡 404，无执行器
/// 调用).
#[async_trait::async_trait]
pub trait GroupCallService: Send + Sync {
    async fn call(
        &self,
        group: &str,
        who: &DeclaredCaller,
        operation: GroupOperation,
    ) -> Result<GroupReply, GroupCallError>;
}
