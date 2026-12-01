//! Archive eligibility measures public SDK frames, not internal result blobs,
//! references, or a concatenation of several independently budgeted frames.
use a2a::{
    Artifact, Part, StreamResponse, Task, TaskArtifactUpdateEvent, TaskState,
    TaskStatus as WireStatus, TaskStatusUpdateEvent,
};
use bcs_dist_encoding::{bounded_json, digest_fields, digest_json};
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::{common::StoreError, result::*};
use std::collections::{BTreeMap, HashMap};

pub struct JsonProjectionValidator;

fn invalid() -> StoreError {
    StoreError::Invalid {
        code: "archive_public_projection".into(),
    }
}

impl PublicProjectionValidationPort for JsonProjectionValidator {
    fn check(
        &self,
        budget: &ArchiveBudget,
        archive: PublicRoundProjection<'_>,
    ) -> Result<ProjectionCheck, StoreError> {
        let limit = budget.profile.public_frame_bytes;
        let overflow = || ProjectionCheck {
            budget_version: budget.version,
            measured_bytes: limit as u64 + 1,
            projection_digest: digest_fields(&[b"a2a-frame:overflow"]),
            fits: false,
        };
        let mut measured = 0;
        let mut digests = Vec::new();
        let mut frame = |v: &StreamResponse| -> Result<bool, StoreError> {
            let bytes = match bounded_json(v, limit) {
                Ok(b) => b,
                Err(e) if e.is_io() => return Ok(false),
                Err(_) => return Err(invalid()),
            };
            measured = measured.max(bytes.len() as u64);
            // SDK metadata is a HashMap. Bind canonical content, not its
            // incidental iteration order; UTF-8 size is unchanged by order.
            digests.push(digest_json(&serde_json::from_slice(&bytes).map_err(|_| invalid())?).0);
            Ok(true)
        };
        let id = &archive.round.tid.0;
        let sid = &archive.round.sid.0;
        let status = WireStatus {
            state: match archive.status {
                TerminalStatus::Completed => TaskState::Completed,
                TerminalStatus::Failed => TaskState::Failed,
                TerminalStatus::Canceled => TaskState::Canceled,
                TerminalStatus::Rejected => TaskState::Rejected,
            },
            message: None,
            timestamp: None,
        };
        let mut sources = BTreeMap::new();
        for event in archive.history {
            if let OutputBody::Status {
                status,
                interactions,
            } = &event.body
            {
                let state = match status {
                    TaskStatus::Submitted => TaskState::Submitted,
                    TaskStatus::Working => TaskState::Working,
                    TaskStatus::InputRequired => TaskState::InputRequired,
                    TaskStatus::AuthRequired => TaskState::AuthRequired,
                    TaskStatus::Completed => TaskState::Completed,
                    TaskStatus::Failed => TaskState::Failed,
                    TaskStatus::Rejected => TaskState::Rejected,
                    TaskStatus::Canceled => TaskState::Canceled,
                };
                let message = interactions.iter().find_map(|q| {
                    let mut prompt = a2a::Message::new(
                        a2a::Role::Agent,
                        vec![Part::text(q.prompt.as_ref()?.clone())],
                    );
                    prompt.message_id = q.id.0.clone();
                    prompt.context_id = Some(sid.clone());
                    prompt.task_id = Some(id.clone());
                    Some(prompt)
                });
                if !frame(&StreamResponse::StatusUpdate(TaskStatusUpdateEvent {
                    task_id: id.clone(),
                    context_id: sid.clone(),
                    status: WireStatus {
                        state,
                        message,
                        timestamp: None,
                    },
                    metadata: None,
                }))? {
                    return Ok(overflow());
                }
            }
            if let OutputBody::Artifact {
                artifact_id,
                source,
                class: OutputClass::FinalAnswer,
                ..
            } = &event.body
            {
                sources.insert(artifact_id.0.as_str(), &source.0);
            }
        }
        let mut artifacts: Vec<Artifact> = Vec::new();
        let mut part_bytes = 0;
        for row in archive.artifacts {
            let wire = match &row.part {
                RoundPart::Text { text } => Part::text(text.clone()),
                RoundPart::Data { data } => Part::data(data.clone()),
            };
            // A lower bound on the full task; stop before assembling an
            // unbounded collection even when each individual part fits.
            let Ok(bytes) = bounded_json(&wire, limit - part_bytes) else {
                return Ok(overflow());
            };
            part_bytes += bytes.len();
            let (public_id, source) = match row.artifact_id.0.strip_prefix("final:") {
                Some(key) if !sources.is_empty() => {
                    let (len, tail) = key.split_once(':').ok_or_else(invalid)?;
                    let len = len.parse::<usize>().map_err(|_| invalid())?;
                    let (public, index) = tail.split_at_checked(len).ok_or_else(invalid)?;
                    if index
                        .strip_prefix(':')
                        .and_then(|i| i.parse::<usize>().ok())
                        .is_none()
                    {
                        return Err(invalid());
                    }
                    (public, Some(*sources.get(public).ok_or_else(invalid)?))
                }
                _ => (row.artifact_id.0.as_str(), None),
            };
            if let Some(last) = artifacts.last_mut().filter(|a| a.artifact_id == public_id) {
                last.parts.push(wire);
            } else {
                let metadata = source.map(|node| {
                    HashMap::from([
                        ("node".into(), serde_json::Value::String(node.clone())),
                        ("class".into(), "final_answer".into()),
                    ])
                });
                artifacts.push(Artifact {
                    artifact_id: public_id.into(),
                    metadata,
                    parts: vec![wire],
                    name: None,
                    description: None,
                    extensions: None,
                });
            }
        }
        for a in &artifacts {
            if !frame(&StreamResponse::ArtifactUpdate(TaskArtifactUpdateEvent {
                task_id: id.clone(),
                context_id: sid.clone(),
                artifact: a.clone(),
                append: Some(false),
                last_chunk: None,
                metadata: a.metadata.clone(),
            }))? {
                return Ok(overflow());
            }
        }
        if !frame(&StreamResponse::StatusUpdate(TaskStatusUpdateEvent {
            task_id: id.clone(),
            context_id: sid.clone(),
            status: status.clone(),
            metadata: None,
        }))? {
            return Ok(overflow());
        }
        // SendMessageResponse::Task and the mandatory snapshot frame have
        // the same SDK envelope; the bare default GetTask response is smaller.
        if !frame(&StreamResponse::Task(Task {
            id: id.clone(),
            context_id: sid.clone(),
            status,
            artifacts: Some(artifacts),
            history: None,
            metadata: None,
        }))? {
            return Ok(overflow());
        }
        Ok(ProjectionCheck {
            budget_version: budget.version,
            projection_digest: digest_json(&serde_json::json!(digests)),
            measured_bytes: measured,
            fits: true,
        })
    }
}
