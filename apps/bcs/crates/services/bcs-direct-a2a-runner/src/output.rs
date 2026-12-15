//! Project the AgentEvent payloads produced by the distributed A2A client.
//! Keep just artifact identities in the checkpoint. The
//! Worker owns their accumulated content and applies its existing output quotas.
use bcs_dist_encoding::{digest_fields, digest_json};
use bcs_dist_model::*;
use bcs_service_api::core::dist_runner::{ActionIntent, RunnerError};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::{BTreeMap, BTreeSet};

#[derive(Debug, Clone, Copy, Serialize, Deserialize)]
enum Origin {
    Snapshot,
    OpenDelta,
    Completed { holder_epoch: HolderEpoch, snapshot_seen: bool },
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct ToolRecords {
    name: Digest,
    start: Option<Digest>,
    result: Option<Digest>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub(super) struct Artifacts {
    first: Option<ArtifactId>,
    parts_slots: BTreeSet<ArtifactId>,
    origins: BTreeMap<ArtifactId, Origin>,
    tools: BTreeMap<ArtifactId, ToolRecords>,
}

pub(super) fn message_text(message: &Value) -> Option<String> {
    let parts = message.get("parts")?.as_array()?;
    let mut text = String::new();
    for part in parts {
        if let Some(s) = part.get("text").and_then(Value::as_str) {
            text.push_str(s);
        }
    }
    (!text.is_empty()).then_some(text)
}

fn parts_content(source: &Value) -> Option<Value> {
    let parts = source.get("parts")?.as_array()?;
    if parts.is_empty() {
        return None;
    }
    // Preserve part boundaries and metadata for text as well as data and files.
    Some(Value::Array(parts.clone()))
}

fn plain_text(parts: &Value) -> Option<String> {
    let [part] = parts.as_array()?.as_slice() else { return None };
    if part.as_object()?.len() != 1 { return None; }
    part.get("text")?.as_str().map(str::to_owned)
}

fn show(
    tid: &Tid,
    artifact_id: ArtifactId,
    class: OutputClass,
    completion: ArtifactCompletion,
    update: ArtifactUpdate,
) -> ActionIntent {
    ActionIntent::Show {
        tid: tid.clone(),
        source: CorrelationKey("agent".into()),
        artifact_id,
        class,
        completion,
        update,
    }
}

impl Artifacts {
    fn observe_tool(&mut self, key: &ArtifactId, tool: &Value) -> Result<Option<ArtifactCompletion>, RunnerError> {
        let name = digest_json(&tool["name"]);
        let records = self.tools.entry(key.clone()).or_insert_with(|| ToolRecords {
            name: name.clone(), start: None, result: None,
        });
        if records.name != name {
            return Err(super::invalid("tool_name_changed"));
        }
        let (record, completion) = match tool["phase"].as_str() {
            Some("start") if records.result.is_some() && records.start.is_none() => {
                return Err(super::invalid("tool_start_after_result"));
            }
            Some("start") => (&mut records.start, ArtifactCompletion::InProgress),
            Some("result") => (&mut records.result, ArtifactCompletion::Completed),
            _ => return Err(super::invalid("tool_phase")),
        };
        let digest = digest_json(tool);
        match record {
            Some(previous) if *previous == digest => Ok(None),
            Some(_) => Err(super::invalid("conflicting_tool_record")),
            None => {
                *record = Some(digest);
                Ok(Some(completion))
            }
        }
    }

    pub(super) fn update(
        &mut self,
        tid: &Tid,
        event: &AgentEvent,
        value: &Value,
        actions: &mut Vec<ActionIntent>,
    ) -> Result<(), RunnerError> {
        match &event.kind {
            AgentEventKind::Delta => {
                let append = value["append"].as_bool().ok_or_else(|| super::invalid("delta_append"))?;
                let completion = match value["last_chunk"].as_bool() {
                    Some(true) => ArtifactCompletion::Completed,
                    Some(false) => ArtifactCompletion::InProgress,
                    None => return Err(super::invalid("delta_last_chunk")),
                };
                let slot = self.slot(&value["artifact"]).ok_or_else(|| super::invalid("delta_artifact"))?;
                if let Some(Origin::Completed { holder_epoch, snapshot_seen }) = self.origins.get(&slot) {
                    let reattached = event.holder_epoch > *holder_epoch || *snapshot_seen;
                    if !reattached || append || completion != ArtifactCompletion::Completed {
                        return Err(super::invalid("delta_after_completion"));
                    }
                }
                let origin = match completion {
                    ArtifactCompletion::InProgress => Origin::OpenDelta,
                    ArtifactCompletion::Completed => Origin::Completed {
                        holder_epoch: event.holder_epoch, snapshot_seen: false,
                    },
                };
                self.origins.insert(slot.clone(), origin);
                actions.push(self.artifact(tid, slot, &value["artifact"], append, completion)
                    .ok_or_else(|| super::invalid("delta_parts"))?);
            }
            AgentEventKind::Snapshot => {
                for origin in self.origins.values_mut() {
                    if let Origin::Completed { snapshot_seen, .. } = origin {
                        *snapshot_seen = true;
                    }
                }
                self.artifact_list(tid, &value["task"]["artifacts"], ArtifactCompletion::InProgress, actions);
            }
            AgentEventKind::Tool => {
                let tool = &value["tool"];
                if let Some(id) = tool["toolCallId"].as_str() {
                    let key = ArtifactId(digest_fields(&[b"direct-tool", id.as_bytes()]).0);
                    let Some(completion) = self.observe_tool(&key, tool)? else { return Ok(()) };
                    actions.push(show(
                        tid,
                        key,
                        OutputClass::Tool,
                        completion,
                        ArtifactUpdate::Upsert { content: Payload::Inline(tool.clone()) },
                    ));
                }
            }
            _ => {}
        }
        Ok(())
    }

    pub(super) fn final_output(
        &mut self,
        tid: &Tid,
        value: &Value,
        actions: &mut Vec<ActionIntent>,
    ) {
        self.artifact_list(tid, &value["artifacts"], ArtifactCompletion::Completed, actions);
        for (artifact_id, origin) in &self.origins {
            if matches!(origin, Origin::Snapshot) {
                actions.push(ActionIntent::CompleteArtifact {
                    tid: tid.clone(),
                    source: CorrelationKey("agent".into()),
                    artifact_id: artifact_id.clone(),
                    class: OutputClass::Output,
                });
            }
        }
        if self.first.is_some() {
            return;
        }
        if let Some(content) = parts_content(&value["message"]) {
            let update = match plain_text(&content) {
                Some(text) => ArtifactUpdate::Upsert { content: Payload::Inline(Value::String(text)) },
                None => ArtifactUpdate::UpsertParts { content: Payload::Inline(content) },
            };
            actions.push(show(
                tid,
                ArtifactId("answer".into()),
                OutputClass::Output,
                ArtifactCompletion::Completed,
                update,
            ));
        }
    }

    fn artifact_list(
        &mut self,
        tid: &Tid,
        artifacts: &Value,
        completion: ArtifactCompletion,
        actions: &mut Vec<ActionIntent>,
    ) {
        if let Some(artifacts) = artifacts.as_array() {
            for artifact in artifacts {
                let Some(slot) = self.slot(artifact) else { continue };
                if completion == ArtifactCompletion::InProgress
                    && matches!(self.origins.get(&slot), Some(Origin::Completed { .. }))
                {
                    continue;
                }
                if let Some(action) = self.artifact(tid, slot.clone(), artifact, false, completion) {
                    match completion {
                        ArtifactCompletion::InProgress => { self.origins.entry(slot).or_insert(Origin::Snapshot); }
                        ArtifactCompletion::Completed => { self.origins.remove(&slot); }
                    }
                    actions.push(action);
                }
            }
        }
    }

    fn slot(&mut self, artifact: &Value) -> Option<ArtifactId> {
        let id = artifact["artifactId"].as_str().filter(|id| !id.trim().is_empty())?;
        if artifact["parts"].as_array()?.is_empty() {
            return None;
        }
        let key = ArtifactId(digest_fields(&[b"direct-artifact", id.as_bytes()]).0);
        Some(if self.first.get_or_insert_with(|| key.clone()) == &key {
            ArtifactId("answer".into())
        } else {
            key
        })
    }

    fn artifact(
        &mut self,
        tid: &Tid,
        slot: ArtifactId,
        artifact: &Value,
        append: bool,
        completion: ArtifactCompletion,
    ) -> Option<ActionIntent> {
        let content = parts_content(artifact)?;
        let text = plain_text(&content).filter(|_| !append || !self.parts_slots.contains(&slot));
        let update = if let Some(text) = text {
            self.parts_slots.remove(&slot);
            let payload = Payload::Inline(Value::String(text));
            if append { ArtifactUpdate::AppendText { delta: payload } }
            else { ArtifactUpdate::Upsert { content: payload } }
        } else {
            self.parts_slots.insert(slot.clone());
            let payload = Payload::Inline(content);
            if append { ArtifactUpdate::AppendParts { delta: payload } }
            else { ArtifactUpdate::UpsertParts { content: payload } }
        };
        Some(show(tid, slot, OutputClass::Output, completion, update))
    }
}
