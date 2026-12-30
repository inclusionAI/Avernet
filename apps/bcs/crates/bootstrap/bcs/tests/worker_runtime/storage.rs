//! Drive storage contracts against the in-memory mock. This is
//! semantic coverage only; process restart deliberately loses these documents.
use bcs_dist_model::*;
use bcs_dist_store::{
    budget::SharedScanBudget,
    inbox::{Clock, InboxProducerConfig, StoreInboxProducer},
    layout::KeyLayout,
};
use bcs_service_api::port::repo::distributed::inbox::{AppendAgentEvent, InboxProducerPort};
use bcs_store_api::{
    Version, document::DocumentStorePlugin, json::JsonEdit, stream::StreamStorePlugin,
};
use bcs_test_support::store_model::Model;
use serde_json::{Value, json};
use std::{
    num::NonZeroU32,
    ops::Bound,
    sync::{Arc, atomic::Ordering},
};

struct FixedInboxClock;

impl Clock for FixedInboxClock {
    fn now(&self) -> TimestampMillis {
        TimestampMillis(100)
    }
    fn unix_micros(&self) -> u64 {
        100_000
    }
}

pub(super) async fn inbox_explicit_retries() -> anyhow::Result<Value> {
    // An isolated fixture keeps Worker and Connector background writes from
    // consuming the injected reply loss.
    let model = Arc::new(Model::default());
    let layout = KeyLayout::new("singlebox", "inbox-retries")?;
    let sid = Sid("s0001.inbox-retries".into());
    model
        .create_document(
            &layout.spec(&sid)?,
            &serde_json::to_value(super::workload::specification(sid.clone()))?,
        )
        .await?;
    let inbox = StoreInboxProducer::new(
        Arc::new(SharedScanBudget::new(Default::default())?),
        Arc::new(bcs_dist_projection::OutputProjectionService),
        model.clone(),
        model.clone(),
        model.clone(),
        layout.clone(),
        Arc::new(FixedInboxClock),
        InboxProducerConfig::new(BackendId("singlebox-memory-mock".into())),
    )?;
    let delta = |seq| AppendAgentEvent {
        hop: Default::default(),
        sid: sid.clone(),
        tid: Tid(format!("{}.task", sid.0)),
        event: AgentEvent {
            retry_refused: false,
            did: Did(format!("{}.task.dispatch", sid.0)),
            holder_epoch: HolderEpoch(1),
            seq: InputSeq(seq),
            kind: AgentEventKind::ArtifactDelta,
            remote_event_id: None,
            payload: Payload::Inline(json!(seq)),
        },
    };
    let first = inbox.append_stream(delta(1)).await?;
    // The second input first collides with the first ID. The mock then drops
    // the reply to the successful replacement append.
    let key = layout.inbox(&sid)?;
    model.measure_io.store(true, Ordering::Relaxed);
    model.lose_next_response();
    let second = inbox.append_stream(delta(2)).await?;
    model.measure_io.store(false, Ordering::Relaxed);
    let recovery: Vec<_> = model
        .store_operations
        .lock()
        .unwrap()
        .iter()
        .filter_map(|row| {
            let (operation, storage_key) = row.rsplit_once('|')?;
            let (_, name) = operation.rsplit_once('|')?;
            (storage_key == key).then(|| name.to_owned())
        })
        .collect();
    let rows = model
        .range(&key, Bound::Unbounded, Bound::Unbounded, NonZeroU32::new(8).unwrap(), false)
        .await?
        .entries;
    let stored_ids: Vec<_> = rows
        .iter()
        .map(|row| format!("{}-{}", row.id.major, row.id.minor))
        .collect();
    Ok(json!({
        "confirmed": [first.token.value, second.token.value],
        "stored": stored_ids,
        "recovery": recovery,
    }))
}

pub async fn command(model: &Model, request: &Value) -> anyhow::Result<Value> {
    let key = request["key"]
        .as_str()
        .ok_or_else(|| anyhow::anyhow!("key missing"))?;
    match request["action"].as_str() {
        Some("create") => Ok(json!(format!(
            "{:?}",
            model.create_document(key, &request["value"]).await?
        ))),
        Some("read") => {
            let found = model.read_document(key).await?;
            Ok(found
                .map(|v| json!({"version":v.version.0,"value":v.value}))
                .unwrap_or(Value::Null))
        }
        Some("paths") => {
            let paths: Vec<String> = serde_json::from_value(request["paths"].clone())?;
            let found = model.read_document_paths(key, &paths).await?;
            Ok(found.map(|v|json!({"version":v.version.0,"values":v.values,"present":v.values.iter().map(Option::is_some).collect::<Vec<_>>()})).unwrap_or(Value::Null))
        }
        Some("patch") => {
            let edits = request["edits"]
                .as_array()
                .ok_or_else(|| anyhow::anyhow!("edits missing"))?
                .iter()
                .map(|v| {
                    let pointer = v["pointer"]
                        .as_str()
                        .ok_or_else(|| anyhow::anyhow!("pointer missing"))?
                        .to_owned();
                    match v["op"].as_str() {
                        Some("set") => Ok(JsonEdit::Set {
                            pointer,
                            value: v["value"].clone(),
                        }),
                        Some("remove") => Ok(JsonEdit::Remove { pointer }),
                        _ => anyhow::bail!("invalid edit"),
                    }
                })
                .collect::<anyhow::Result<Vec<_>>>()?;
            Ok(json!(format!(
                "{:?}",
                model
                    .patch_document(
                        key,
                        Version(request["version"].as_u64().unwrap_or(0)),
                        &edits
                    )
                    .await?
            )))
        }
        _ => anyhow::bail!("invalid storage action"),
    }
}

/// Capture only Processor operations on this Session. A subsequent Inbox range
/// shows the previous delivery has completed and its watch has been restored.
pub(super) fn trace_worker_session(model: &Model, checkpoint: &str, inbox: &str, start: bool) -> Value {
    model.measure_io.store(start, std::sync::atomic::Ordering::Relaxed);
    let trace = std::mem::take(&mut *model.store_operations.lock().unwrap());
    let operations: Vec<_> = trace.iter().filter_map(|row| {
        let (operation, key) = row.rsplit_once('|')?;
        match operation {
            "processor|r|json.get_json" if key == checkpoint => Some("checkpoint.read"),
            "processor|w|json.mutate_json" if key == checkpoint => Some("checkpoint.write"),
            "processor|r|stream.range" if key == inbox => Some("inbox.read"),
            _ => None,
        }
    }).collect();
    json!(operations)
}
