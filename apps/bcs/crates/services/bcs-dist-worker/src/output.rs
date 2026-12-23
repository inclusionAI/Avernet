//! Worker-side read facade: resolve neutral content and apply the output port.
//! Storage remains protocol independent; the Gateway receives formatted JSON.

use async_trait::async_trait;
use bcs_dist_model::*;
use bcs_service_api::port::dist_output::*;
use bcs_service_api::port::repo::distributed::common::StoreError;
use bcs_service_api::port::repo::distributed::result::BlobStorePort;
use bcs_service_api::port::repo::distributed::task_feed::*;
use futures::StreamExt;
use futures::stream::BoxStream;
use serde_json::Value;
use std::sync::Arc;

pub struct WorkerOutputReader {
    reader: Arc<dyn TaskReaderPort>,
    blobs: Arc<dyn BlobStorePort>,
    output: Arc<dyn DistOutputAdapterPort>,
}

impl WorkerOutputReader {
    pub fn new(
        reader: Arc<dyn TaskReaderPort>,
        blobs: Arc<dyn BlobStorePort>,
        output: Arc<dyn DistOutputAdapterPort>,
    ) -> Self {
        Self { reader, blobs, output }
    }
}

fn invalid(code: &str) -> StoreError {
    StoreError::Invalid { code: code.to_owned() }
}

fn format_error(error: OutputAdapterError) -> StoreError {
    invalid(error.code)
}

async fn inline(blobs: &dyn BlobStorePort, payload: Payload) -> Result<Value, StoreError> {
    match payload {
        Payload::Inline(value) => Ok(value),
        Payload::Ref(reference) => {
            let bytes = blobs.get(&reference).await?.ok_or_else(|| invalid("content_blob_missing"))?;
            if bcs_dist_encoding::blob_reference(&reference.key, &bytes).digest != reference.digest {
                return Err(invalid("content_blob_digest"));
            }
            serde_json::from_slice(&bytes).map_err(|_| invalid("content_blob_not_json"))
        }
    }
}

async fn resolve_detail(blobs: &dyn BlobStorePort, detail: &mut StatusDetail) -> Result<(), StoreError> {
    for value in detail.payloads_mut() {
        if matches!(value, Payload::Ref(_)) {
            *value = Payload::Inline(inline(blobs, value.clone()).await?);
        }
    }
    Ok(())
}

async fn format_view(
    blobs: &dyn BlobStorePort,
    output: &dyn DistOutputAdapterPort,
    view: &mut TaskView,
) -> Result<(), StoreError> {
    resolve_detail(blobs, &mut view.content.detail).await?;
    let payload = std::mem::replace(&mut view.content.snapshot, Payload::Inline(Value::Null));
    let value = inline(blobs, payload).await?;
    view.content.snapshot = Payload::Inline(output.snapshot(&value).map_err(format_error)?);
    Ok(())
}

async fn format_event(
    blobs: &dyn BlobStorePort,
    output: &dyn DistOutputAdapterPort,
    event: OutputEvent,
    read_at_ms: Option<i64>,
) -> Result<FormattedOutputEvent, StoreError> {
    let body = match event.body {
        OutputBody::Status { status, interactions } => FormattedOutputBody::Status { status, interactions },
        OutputBody::Terminal { status, result_ref, mut detail } => {
            resolve_detail(blobs, &mut detail).await?;
            FormattedOutputBody::Terminal { status, result_ref, detail }
        }
        OutputBody::Update { status, mut detail } => {
            resolve_detail(blobs, &mut detail).await?;
            FormattedOutputBody::Update { status, detail }
        }
        OutputBody::Observation { content } => FormattedOutputBody::Observation { content: inline(blobs, content).await? },
        OutputBody::Artifact { source, artifact_id, class, completion, update } => {
            let update = match update {
                ArtifactUpdate::Document { content, append } => ArtifactUpdate::Document {
                    append, content: Payload::Inline(inline(blobs, content).await?),
                },
                ArtifactUpdate::Upsert { content } => ArtifactUpdate::Upsert { content: Payload::Inline(inline(blobs, content).await?) },
                ArtifactUpdate::AppendText { delta } => ArtifactUpdate::AppendText { delta: Payload::Inline(inline(blobs, delta).await?) },
                ArtifactUpdate::UpsertParts { content } => ArtifactUpdate::UpsertParts { content: Payload::Inline(inline(blobs, content).await?) },
                ArtifactUpdate::AppendParts { delta } => ArtifactUpdate::AppendParts { delta: Payload::Inline(inline(blobs, delta).await?) },
            };
            let content = output.artifact(&ArtifactChange { source, artifact_id, class, completion, update }).map_err(format_error)?;
            FormattedOutputBody::Artifact { content }
        }
    };
    Ok(FormattedOutputEvent { id: event.id, tid: event.tid, body, hop: event.hop, read_at_ms })
}

impl WorkerOutputReader {
    async fn format_restored(&self, restored: Option<RestoredTask>) -> Result<Option<RestoredTask>, StoreError> {
        let Some(mut restored) = restored else { return Ok(None) };
        let view = match &mut restored {
            RestoredTask::Final(view) | RestoredTask::Live { view, .. } => view,
        };
        format_view(self.blobs.as_ref(), self.output.as_ref(), view).await?;
        Ok(Some(restored))
    }
}

#[async_trait]
impl DistTaskOutputReaderPort for WorkerOutputReader {
    async fn get_view(&self, scope: &TaskScope, tid: &Tid) -> Result<Option<TaskView>, StoreError> {
        let Some(mut view) = self.reader.get_view(scope, tid).await? else { return Ok(None) };
        format_view(self.blobs.as_ref(), self.output.as_ref(), &mut view).await?;
        Ok(Some(view))
    }

    async fn restore(&self, scope: &TaskScope, tid: &Tid) -> Result<Option<RestoredTask>, StoreError> {
        let restored = self.reader.restore(scope, tid).await?;
        self.format_restored(restored).await
    }

    async fn restore_at_stream_tail(&self, scope: &TaskScope, tid: &Tid) -> Result<Option<RestoredTask>, StoreError> {
        let restored = self.reader.restore_at_stream_tail(scope, tid).await?;
        self.format_restored(restored).await
    }
    /// Restore the admission cut for a streaming send, including a fast producer.
    async fn restore_at_start(&self, scope: &TaskScope, tid: &Tid) -> Result<Option<RestoredTask>, StoreError> {
        let restored = self.reader.restore_at_start(scope, tid).await?;
        self.format_restored(restored).await
    }

    async fn validate_resume(&self, scope: &TaskScope, cursor: &TaskCursor) -> Result<ResumeCheck, StoreError> {
        self.reader.validate_resume(scope, cursor).await
    }

    fn follow(&self, scope: TaskScope, after: TaskCursor) -> BoxStream<'static, Result<FormattedFollowItem, StoreError>> {
        let blobs = self.blobs.clone();
        let output = self.output.clone();
        self.reader.follow(scope, after).then(move |item| {
            let blobs = blobs.clone();
            let output = output.clone();
            async move {
                match item? {
                    FollowItem::Gap => Ok(FormattedFollowItem::Gap),
                    FollowItem::Events { items, next, read_at_ms, replay_through } => {
                        let mut events = Vec::with_capacity(items.len());
                        for event in items {
                            let read_at = read_at_ms.filter(|_| Some(event.id) > replay_through);
                            events.push(format_event(blobs.as_ref(), output.as_ref(), event, read_at).await?);
                        }
                        Ok(FormattedFollowItem::Events { events, next })
                    }
                }
            }
        }).boxed()
    }
}
