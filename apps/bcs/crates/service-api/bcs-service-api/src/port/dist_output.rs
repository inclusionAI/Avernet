//! Pure, replaceable output formatting over the Worker's neutral display model.
//!
//! The Worker and TaskFeed persist `DisplaySnapshot` and `ArtifactChange` data,
//! never a delivery protocol's DTOs. A read boundary resolves immutable payloads
//! before invoking this port. Implementations return opaque protocol JSON; the
//! delivery adapter supplies its task envelope and transport framing.

use bcs_dist_model::*;
use serde_json::Value;
use async_trait::async_trait;
use futures::stream::BoxStream;
use crate::port::repo::distributed::common::StoreError;
use crate::port::repo::distributed::task_feed::{RestoredTask, ResumeCheck};

#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error("output formatting failed: {code}")]
pub struct OutputAdapterError {
    pub code: &'static str,
}

pub trait DistOutputAdapterPort: Send + Sync {
    /// A resolved DisplaySnapshot JSON value. Explicit message sources, if
    /// supplied alongside that display, must be preserved without fabrication.
    fn snapshot(&self, snapshot: &Value) -> Result<Value, OutputAdapterError>;
    /// All payloads must be resolved Inline values. Stable neutral identity and
    /// Upsert/AppendText semantics must survive formatting.
    fn artifact(&self, change: &ArtifactChange) -> Result<Value, OutputAdapterError>;
}

/// Read results after protocol formatting. These types are never persisted and
/// cannot be folded as neutral Worker events or charged against output usage.
#[derive(Debug, Clone, PartialEq)]
pub struct FormattedOutputEvent {
    pub hop: HopMetadata,
    pub read_at_ms: Option<i64>,
    pub id: EventId,
    pub tid: Tid,
    pub body: FormattedOutputBody,
}

#[derive(Debug, Clone, PartialEq)]
pub enum FormattedOutputBody {
    Update { status: TaskStatus, detail: StatusDetail },
    Observation { content: Value },
    Status { status: TaskStatus, interactions: Vec<Interaction> },
    Artifact { content: Value },
    Terminal { status: TerminalStatus, result_ref: BlobRef, detail: StatusDetail },
}

#[derive(Debug, Clone, PartialEq)]
pub enum FormattedFollowItem {
    Events { events: Vec<FormattedOutputEvent>, next: TaskCursor },
    Gap,
}

/// Worker-side read facade over neutral committed output. It resolves immutable
/// references and applies one injected formatter to both full views and deltas.
/// The Gateway forwards these already formatted results without interpreting
/// display versions, artifacts or append operations. It never persists them.
#[async_trait]
pub trait DistTaskOutputReaderPort: Send + Sync {
    /// Point lookup only. A subscription must use restore to establish its cursor.
    async fn get_view(&self, scope: &TaskScope, tid: &Tid) -> Result<Option<TaskView>, StoreError> {
        Ok(self.restore(scope, tid).await?.map(RestoredTask::into_view))
    }
    async fn restore(&self, scope: &TaskScope, tid: &Tid) -> Result<Option<RestoredTask>, StoreError>;
    /// Format a restore whose cursor starts at the observed stream tail.
    async fn restore_at_stream_tail(&self, scope: &TaskScope, tid: &Tid) -> Result<Option<RestoredTask>, StoreError> {
        self.restore(scope, tid).await
    }
    /// Restore the admission cut for a streaming send, including a fast producer.
    async fn restore_at_start(&self, scope: &TaskScope, tid: &Tid) -> Result<Option<RestoredTask>, StoreError> {
        self.restore(scope, tid).await
    }
    async fn validate_resume(&self, scope: &TaskScope, cursor: &TaskCursor) -> Result<ResumeCheck, StoreError>;
    fn follow(&self, scope: TaskScope, after: TaskCursor) -> BoxStream<'static, Result<FormattedFollowItem, StoreError>>;
}
