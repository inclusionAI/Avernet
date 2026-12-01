//! Guarded completion of committed strict-group archives with the real
//! publication (plan T7 slice 2).
//!
//! The Worker claims a `PublicPublication`; this module never trusts it.
//! Every field is re-derived from the paired publication register sealed in
//! the session's durable checkpoint envelope, the row must already be
//! committed, and exactly one guarded transaction fills a still-empty
//! publication — an attached archive replays as `AlreadyAttached` only on a
//! bit-for-bit match, and any different payload is a loud `ContentConflict`.
//! No path fabricates `AlreadySaved` semantics.
use super::*;
use crate::codec::decode_json;
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::session::{
    CheckpointEnvelope, EffectKind,
};
use std::num::NonZeroU32;

/// The publication a sealed round expects, re-derived from the register.
struct SealedPublication {
    effects: Vec<EffectId>,
    history: Vec<OutputEvent>,
    artifacts: Vec<ArtifactPart>,
    archive_json: String,
}

impl GroupArtifactStore {
    pub(super) async fn attach_publication_impl(
        &self,
        round: &RoundKey,
        publication: &PublicPublication,
    ) -> Result<AttachedPublication, StoreError> {
        if publication.schema_version != 1 {
            return Err(StoreError::UnsupportedFormat {
                format: publication.schema_version,
            });
        }
        let sealed = self.sealed_publication(round).await?;
        if sealed.effects != publication.effects {
            return Err(invalid("archive_attach_mismatch"));
        }
        let hash = archive_key(&round.scope, &round.group, &round.tid)?;
        let Some(row) = self.read_row(&hash).await? else {
            return Err(not_applied("archive_absent"));
        };
        row.verify_identity(&round.scope, &round.group, &round.tid)?;
        if row.state != COMMITTED {
            return Err(not_applied("archive_not_committed"));
        }
        let archive = stored_request(&row)?;
        if !archive.public_history.is_empty() || !archive.artifacts.is_empty() {
            // Exactly-once: a completed publication replays as attached only
            // when the sealed register produced the very same content.
            return Ok(if archive.public_history == sealed.history
                && archive.artifacts == sealed.artifacts
            {
                AttachedPublication::AlreadyAttached
            } else {
                AttachedPublication::ContentConflict
            });
        }
        if sealed.history != publication.history || sealed.artifacts != publication.artifacts {
            return Err(invalid("archive_attach_mismatch"));
        }
        let mut completed = archive;
        completed.public_history = sealed.history;
        completed.artifacts = sealed.artifacts;
        self.validate_request(&completed)?;
        let check = self.validator.measure(&self.budget, &completed)?;
        if !check.fits {
            return Err(invalid("archive_projection_budget"));
        }
        let archive_json =
            serde_json::to_string(&completed).map_err(|_| invalid("archive_encoding"))?;
        // Claim the exact committed row FIRST. Object insertion (or reuse)
        // and reference installation are in the very same transaction: no
        // unpinned cross-transaction window for a concurrent reclaim.
        let mut steps = vec![DbTransactionStep::ExecuteChecked { statement: DbStatement::with_params(
            "UPDATE bcs_fsm_task_archives SET archive_json = ?, budget_version = ?, \
             projection_digest = ?, measured_bytes = ?, projection_fits = ?, \
             updated_at = ? WHERE archive_hash = ? AND state = ? AND archive_json = ?",
            vec![
                DbValue::String(archive_json),
                numeric(check.budget_version),
                DbValue::String(check.projection_digest.0),
                numeric(check.measured_bytes),
                DbValue::U64(u64::from(check.fits as u8)),
                numeric(now_millis()),
                DbValue::String(hash.clone()),
                DbValue::String(COMMITTED.into()),
                DbValue::String(sealed.archive_json),
            ],
        ), expected_affected_rows: 1 }];
        let mut prepared = std::collections::BTreeSet::new();
        for part in &completed.artifacts {
            let bytes = serde_json::to_vec(&part.part).map_err(|_| invalid("archive_part"))?;
            let reference = part_blob_reference(&bytes);
            let object = object_hash(&reference.key);
            if prepared.insert(object.clone()) {
                // Lock an existing content-addressed object against DELETE;
                // never replace data under an existing immutable identity.
                steps.push(DbTransactionStep::Execute(DbStatement::with_params(
                    "UPDATE bcs_dist_immutable_objects SET object_key = object_key WHERE namespace_hash = ? AND object_hash = ?",
                    vec![self.namespace_hash.clone().into(), object.clone().into()],
                )));
                steps.push(DbTransactionStep::Execute(DbStatement::with_params(
                    "INSERT INTO bcs_dist_immutable_objects (namespace_hash, object_hash, namespace_key, object_key, content_digest, source_json, content_bytes) \
                     SELECT ?, ?, ?, ?, ?, '', ? WHERE NOT EXISTS (SELECT 1 FROM bcs_dist_immutable_objects WHERE namespace_hash = ? AND object_hash = ?)",
                    vec![self.namespace_hash.clone().into(), object.clone().into(), self.namespace.clone().into(), reference.key.clone().into(),
                         reference.digest.0.clone().into(), DbValue::Bytes(bytes), self.namespace_hash.clone().into(), object.clone().into()],
                )));
            }
            steps.push(DbTransactionStep::ExecuteChecked { statement: DbStatement::with_params(
                "INSERT INTO bcs_fsm_task_artifacts (tid, artifact_id, archive_hash, part_order, content_key) \
                 SELECT ?, ?, ?, ?, object_key FROM bcs_dist_immutable_objects WHERE namespace_hash = ? AND object_hash = ? AND namespace_key = ? AND object_key = ? AND content_digest = ? AND source_json = ''",
                vec![round.tid.0.clone().into(), part.artifact_id.0.clone().into(), hash.clone().into(), numeric(u64::from(part.order.get())),
                     self.namespace_hash.clone().into(), object.into(), self.namespace.clone().into(), reference.key.into(), reference.digest.0.into()],
            ), expected_affected_rows: 1 });
        }
        match self.db.transaction(steps).await {
            Ok(_) => Ok(AttachedPublication::Attached),
            Err(_) => {
                // A concurrent attach may have won first: re-read and
                // classify, never reporting success without proof.
                match self.read_row(&hash).await? {
                    Some(existing)
                        if existing.state == COMMITTED
                            && stored_request(&existing)?
                                .public_history
                                == completed.public_history
                            && stored_request(&existing)?.artifacts == completed.artifacts =>
                    {
                        Ok(AttachedPublication::AlreadyAttached)
                    }
                    Some(existing) if existing.state == EXPIRED => Err(not_applied("archive_expired")),
                    _ => Err(StoreError::OutcomeUnknown {
                        operation_id: hash,
                    }),
                }
            }
        }
    }


    /// Re-derive a round's whole publication from the durable register of
    /// its session: the delivery identities in stable order, the complete
    /// ordered public history and the ordered artifact parts — plus the
    /// committed row's own archive content the update guards on. The sealed
    /// envelope is the only authority read here.
    async fn sealed_publication(
        &self,
        round: &RoundKey,
    ) -> Result<SealedPublication, StoreError> {
        let document = self
            .documents
            .read_document(&self.layout.ckpt(&round.sid)?)
            .await
            .map_err(|error| crate::error::from_read(&error))?
            .ok_or_else(|| not_applied("session_envelope_missing"))?;
        let envelope: CheckpointEnvelope = decode_json(document.value)?;
        if envelope.checkpoint.commit_seq.0 == 0 {
            return Err(not_applied("session_checkpoint_missing"));
        }
        let hash = archive_key(&round.scope, &round.group, &round.tid)?;
        let row = self
            .read_row(&hash)
            .await?
            .ok_or_else(|| not_applied("archive_absent"))?;
        if row.state != COMMITTED {
            return Err(not_applied("archive_not_committed"));
        }
        let archive = stored_request(&row)?;
        let archive_json = row
            .archive_json
            .clone()
            .ok_or_else(|| invalid("archive_corrupt"))?;
        let mut remaining = self.budget.profile.public_frame_bytes;
        let mut effects = Vec::new();
        let mut history = Vec::new();
        let mut artifacts: Vec<ArtifactPart> = Vec::new();
        for entry in envelope
            .checkpoint
            .feed_publications
            .iter()
            .filter(|p| p.sid == round.sid && p.tid == round.tid && p.generation == round.generation)
        {
            let EffectKind::AppendEvents { events, .. } = &entry.kind else {
                continue;
            };
            effects.push(entry.effect.clone());
            for event in events {
                history.push(event.clone());
                if let OutputBody::Artifact {
                    artifact_id,
                    class,
                    update,
                    ..
                } = &event.body
                {
                    if *class == OutputClass::FinalAnswer {
                        let ArtifactUpdate::UpsertParts { content } = update else { return Err(invalid("archive_final_parts")); };
                        let owned;
                        let value = match content {
                            Payload::Inline(value) => {
                                let bytes = serde_json::to_vec(value).map_err(|_| invalid("archive_final_parts"))?;
                                remaining = remaining.checked_sub(bytes.len()).ok_or_else(|| invalid("archive_projection_budget"))?;
                                value
                            }
                            Payload::Ref(reference) => {
                                let blobs = self.publication_blobs.as_ref().ok_or_else(|| not_applied("archive_publication_blobs_unconfigured"))?;
                                let bytes = blobs.get(reference).await?.ok_or_else(|| not_applied("archive_publication_blob_missing"))?;
                                remaining = remaining.checked_sub(bytes.len()).ok_or_else(|| invalid("archive_projection_budget"))?;
                                if blob_reference(&reference.key, &bytes) != *reference {return Err(invalid("archive_publication_blob_digest"));}
                                owned = serde_json::from_slice(&bytes).map_err(|_| invalid("archive_final_parts"))?;
                                &owned
                            }
                        };
                        artifacts.extend(ArtifactPart::from_final_answer(artifact_id, value, artifacts.len())
                                .ok_or_else(|| invalid("archive_final_parts"))?);
                    } else {
                        amend_part(&mut artifacts, artifact_id, update)?;
                    }
                }
            }
        }
        if effects.is_empty() {
            return Err(not_applied("publication_not_registered"));
        }
        let _ = archive;
        Ok(SealedPublication {
            effects,
            history,
            artifacts,
            archive_json,
        })
    }
}

/// The store's own derivation of the feed's per-artifact update rule —
/// the verification side never imports the worker's derivation. An
/// `Upsert` replaces the part content, an `AppendText` appends its string
/// delta to an existing text part (or starts the part from the delta). A
/// sealed frame cannot append onto non-text content (`append_requires_text`
/// in the shared projection) and a `Payload::Ref` frame stays a digest
/// reference in the history — so those cases only keep this mirror
/// deterministic, never inventing content for the public projection to
/// restore elsewhere.
fn amend_part(
    artifacts: &mut Vec<ArtifactPart>,
    artifact_id: &ArtifactId,
    update: &ArtifactUpdate,
) -> Result<(), StoreError> {
    let index = artifacts
        .iter()
        .position(|part| part.artifact_id == *artifact_id);
    let next_order = |len: usize| -> Result<NonZeroU32, StoreError> {
        NonZeroU32::new(u32::try_from(len + 1).map_err(|_| invalid("archive_part_count"))?)
            .ok_or_else(|| invalid("archive_part_count"))
    };
    match update {
        // This attestation covers group-only archive publications. Generic
        // Direct Parts events are not group-final proof and cannot stand in for it.
        ArtifactUpdate::UpsertParts { .. } | ArtifactUpdate::AppendParts { .. } => return Err(invalid("archive_unexpected_parts")),
        ArtifactUpdate::Upsert { content } => {
            let Payload::Inline(value) = content else {
                return Ok(());
            };
            let part = match value {
                serde_json::Value::String(text) => RoundPart::Text { text: text.clone() },
                other => RoundPart::Data { data: other.clone() },
            };
            match index {
                Some(position) => artifacts[position].part = part,
                None => artifacts.push(ArtifactPart {
                    artifact_id: artifact_id.clone(),
                    order: next_order(artifacts.len())?,
                    part,
                }),
            }
        }
        ArtifactUpdate::AppendText { delta } => {
            let Payload::Inline(serde_json::Value::String(delta)) = delta else {
                return Ok(());
            };
            match index {
                Some(position) => match &mut artifacts[position].part {
                    RoundPart::Text { text } => text.push_str(delta),
                    RoundPart::Data { .. } => {
                        artifacts[position].part = RoundPart::Text {
                            text: delta.clone(),
                        }
                    }
                },
                None => artifacts.push(ArtifactPart {
                    artifact_id: artifact_id.clone(),
                    order: next_order(artifacts.len())?,
                    part: RoundPart::Text { text: delta.clone() },
                }),
            }
        }
    }
    Ok(())
}
