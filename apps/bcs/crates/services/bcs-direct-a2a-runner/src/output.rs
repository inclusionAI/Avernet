//! Project the AgentEvent payloads produced by the distributed A2A client.
//! Keep just artifact identities in the checkpoint. The
//! Worker owns their accumulated content and applies its existing output quotas.
use bcs_dist_encoding::{digest_fields, digest_json};
use bcs_dist_model::*;
use bcs_service_api::core::dist_runner::{ActionIntent, RunnerError};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::BTreeMap;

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
    origins: BTreeMap<ArtifactId, Origin>,
    tools: BTreeMap<ArtifactId, ToolRecords>,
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
    fn observe_tool(&mut self, key: &ArtifactId, tool: &Value, part: &Value) -> Result<Option<ArtifactCompletion>, RunnerError> {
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
        let digest = digest_json(part);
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
                actions.push(self.artifact(tid, slot, &value["artifact"], value.get("metadata"), append, completion)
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
                let tool = value.pointer("/message/parts/0/data").unwrap_or(&value["tool"]);
                let id = tool["toolCallId"].as_str().filter(|s| !s.is_empty()).ok_or_else(|| super::invalid("tool_id"))?;
                let key = ArtifactId(digest_fields(&[b"direct-tool", id.as_bytes()]).0);
                if self.observe_tool(&key, tool, value.pointer("/message/parts/0").unwrap_or(tool))?.is_some() {
                    actions.push(ActionIntent::Observe { tid: tid.clone(), content: event.payload.clone() });
                }
            }
            _ => {}
        }
        Ok(())
    }

    pub(super) fn snapshot(&mut self, tid: &Tid, artifacts: &Value, actions: &mut Vec<ActionIntent>) {
        self.artifact_list(tid, artifacts, ArtifactCompletion::InProgress, actions);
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
        if value["directMessage"] == true && self.origins.is_empty() {
            let mut artifact = serde_json::json!({"artifactId":"answer", "parts":value["message"]["parts"]});
            for field in ["extensions", "metadata"] {
                if let Some(v) = value["message"].get(field) { artifact[field] = v.clone(); }
            }
            if let Some(action) = self.artifact(tid, ArtifactId("answer".into()), &artifact, None, false, ArtifactCompletion::Completed) {
                actions.push(action);
            }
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
                if let Some(mut action) = self.artifact(tid, slot.clone(), artifact, None, false, completion) {
                    // A Task supplies a baseline, not an explicit open chunk. Keep
                    // that provenance outside the agent's artifact and metadata.
                    if completion == ArtifactCompletion::InProgress
                        && let ActionIntent::Show { update: ArtifactUpdate::Document {
                            content: Payload::Inline(document), ..
                        }, .. } = &mut action
                    {
                        document["snapshot"] = Value::Bool(true);
                    }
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
        Some(ArtifactId(id.to_owned()))
    }

    fn artifact(
        &self, tid: &Tid, slot: ArtifactId, artifact: &Value, metadata: Option<&Value>,
        append: bool, completion: ArtifactCompletion,
    ) -> Option<ActionIntent> {
        if artifact["parts"].as_array()?.is_empty() { return None; }
        let mut document = serde_json::json!({"artifact":artifact});
        if let Some(meta) = metadata { document["metadata"] = meta.clone(); }
        Some(show(tid, slot, OutputClass::Output, completion, ArtifactUpdate::Document {
            content: Payload::Inline(document), append,
        }))
    }
}
