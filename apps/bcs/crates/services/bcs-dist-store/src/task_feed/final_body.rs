//! A singleton text update or final answer carries its receipt in the stream row.
use super::*;

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
pub(super) struct FinalBodyStamp {
    previous: Option<EventId>,
    content: Digest,
    receipt: Digest,
}

#[derive(Debug, PartialEq, Eq)]
pub(super) struct FinalBodyReceipt {
    pub(super) tid: Tid,
    pub(super) effect: EffectId,
    pub(super) event: EventId,
    pub(super) stamp: FinalBodyStamp,
}

#[derive(Serialize, Deserialize)]
pub(super) struct StreamSource {
    #[serde(flatten)]
    pub(super) effect: EffectId,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(super) final_body: Option<FinalBodyStamp>,
}

impl FinalBodyReceipt {
    pub(super) fn new(
        effect: &EffectId,
        event: &OutputEvent,
        previous: Option<EventId>,
        proof: &Completion,
    ) -> Result<Self, StoreError> {
        Ok(Self {
            effect: effect.clone(),
            tid: event.tid.clone(),
            event: event.id,
            stamp: FinalBodyStamp {
                previous,
                content: proof.digest.clone(),
                receipt: digest_json(&encode_json(proof)?),
            },
        })
    }

    pub(super) fn from_row(
        source: &StreamSource,
        event: &OutputEvent,
    ) -> Result<Option<Self>, StoreError> {
        let Some(stamp) = &source.final_body else {
            return Ok(None);
        };
        let kind = EffectKind::AppendEvents {
            previous: stamp.previous,
            events: vec![event.clone()],
        };
        if !matches!(
            event.body,
            OutputBody::Artifact {
                class: OutputClass::Output,
                ..
            }
        ) || source.effect.commit != event.id.commit
            || !event
                .tid
                .0
                .starts_with(&format!("{}.", source.effect.sid.0))
            || stamp.previous.is_some_and(|p| p >= event.id)
            || effect_digest(encode_json(&kind)?) != stamp.content
        {
            return Err(invalid("final_body_receipt"));
        }
        Ok(Some(Self {
            tid: event.tid.clone(),
            event: event.id,
            effect: source.effect.clone(),
            stamp: stamp.clone(),
        }))
    }
}

impl StoreTaskFeed {
    pub(super) fn single_text_output(events: &[OutputEvent]) -> bool {
        if let [OutputEvent { body: OutputBody::Artifact { class: OutputClass::Output,
            update: ArtifactUpdate::Document { content: Payload::Inline(value), .. }, .. }, .. }] = events {
            return matches!(value["artifact"]["parts"].as_array().map(Vec::as_slice),
                Some([part]) if part["text"].is_string() && part.as_object().is_some_and(|p| p.len() == 1));
        }
        matches!(events, [OutputEvent { body: OutputBody::Artifact { class: OutputClass::Output,
            update: ArtifactUpdate::AppendText { .. }
                | ArtifactUpdate::Upsert { content: Payload::Inline(serde_json::Value::String(_)) }, .. }, .. }])
    }

    pub(super) async fn verify_append(
        &self,
        request: &AppendCommittedEvents,
        kind: &mut EffectKind,
    ) -> Result<bool, StoreError> {
        let checkpoint = self
            .io(self.verifier.verified_checkpoint(&request.source, kind))
            .await?;
        let [event] = request.events.as_slice() else {
            return Ok(false);
        };
        let OutputBody::Artifact { class: OutputClass::Output, .. } = &event.body else {
            return Ok(false);
        };
        // The first text fragment may be an upsert; subsequent fragments append.
        // One stream append persists the entire effect and its replay evidence.
        if Self::single_text_output(&request.events) {
            return Ok(true);
        }
        let effects = checkpoint
            .outbox
            .as_ref()
            .map(|b| b.effects.as_slice())
            .unwrap_or_default();
        Ok(
            matches!(effects, [append, save] if append.id == request.source.effect_id
            && matches!(&save.kind, EffectKind::SaveResult { record } if record.tid == event.tid
                && record.sid == request.source.commit.sid && record.source_commit == checkpoint.commit_seq)),
        )
    }

    pub(super) async fn stream_body_at(
        &self,
        sid: &Sid,
        id: EventId,
    ) -> Result<Option<FinalBodyReceipt>, StoreError> {
        let point = Bound::Included(stream_id(id));
        let key = self.layout.ev(sid)?;
        let page = self
            .io(async {
                self.stores
                    .streams
                    .range(&key, point, point, NonZeroU32::MIN, false)
                    .await
                    .map_err(|e| crate::error::from_read(&e))
            })
            .await?;
        let Some(row) = page.entries.first() else {
            return Ok(None);
        };
        self.ensure_output_expiry(sid, &key).await?;
        let (stored, _) = storage::StoredOutput::decode(row)?;
        if stored.effect.sid != *sid || stored.event.id != id {
            return Err(invalid("final_body_position"));
        }
        Ok(stored.final_body)
    }

    pub(super) async fn replayed_body(
        &self,
        request: &AppendCommittedEvents,
        completion: &Completion,
    ) -> Result<Option<AppendOutcome>, StoreError> {
        let [event] = request.events.as_slice() else {
            return Ok(None);
        };
        let effect = &request.source.effect_id;
        if !matches!(
                event.body,
                OutputBody::Artifact {
                    class: OutputClass::Output,
                    ..
                }
            )
            || !event.tid.0.starts_with(&format!("{}.", effect.sid.0))
        {
            return Ok(None);
        }
        let Some(body) = self.stream_body_at(&effect.sid, event.id).await? else {
            return Ok(None);
        };
        if body.effect != *effect {
            return Ok(None);
        }
        if body != FinalBodyReceipt::new(effect, event, request.previous, completion)? {
            return Ok(Some(AppendOutcome::ContentConflict));
        }
        Ok(Some(AppendOutcome::AlreadyApplied))
    }
}
