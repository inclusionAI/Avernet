//! A singleton text update or final answer can carry its receipt in the stream
//! row. The terminal marker can preserve its immediate predecessor's receipt.
use super::*;

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
pub(super) struct FinalBodyStamp {
    previous: Option<EventId>,
    content: Digest,
    receipt: Digest,
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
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
    // Keep the original wire name so rows from the final-answer POC still replay.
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
            || digest_json(&encode_json(&kind)?) != stamp.content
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
        matches!(events, [OutputEvent { body: OutputBody::Artifact { class: OutputClass::Output,
            update: ArtifactUpdate::AppendText { .. }
                | ArtifactUpdate::Upsert { content: Payload::Inline(serde_json::Value::String(_)) }, .. }, .. }])
    }

    pub(super) async fn verify_append(
        &self,
        request: &AppendCommittedEvents,
        kind: &EffectKind,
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
        if !self.config.stream_output {
            return Ok(false);
        }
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
        let (stored, _) = storage::StoredOutput::decode(row)?;
        if stored.effect.sid != *sid || stored.event.id != id {
            return Err(invalid("final_body_position"));
        }
        Ok(stored.final_body)
    }

    pub(super) async fn body_before_terminal(
        &self,
        tid: &Tid,
        sid: &Sid,
        previous: Option<EventId>,
    ) -> Result<Option<FinalBodyReceipt>, StoreError> {
        let Some(id) = previous else { return Ok(None) };
        let cached = self.stream_tip.lock().ok().and_then(|tip| {
            tip.as_ref()
                .filter(|tip| tip.sid == *sid && tip.event == id)
                .map(|tip| tip.body.clone())
        });
        let receipt = match cached {
            Some(body) => body,
            None => self.stream_body_at(sid, id).await?,
        };
        Ok(receipt.filter(|body| body.tid == *tid))
    }

    pub(super) async fn retained_body(
        &self,
        tid: &Tid,
        effect: &EffectId,
    ) -> Result<Option<FinalBodyReceipt>, StoreError> {
        let Some(stored) = self
            .read::<terminal::TerminalMarker>(&self.layout.task_terminal_append(tid)?)
            .await?
        else {
            return Ok(None);
        };
        let marker = stored.value;
        let Some(body) = &marker.final_body else {
            return Ok(None);
        };
        if body.effect != *effect {
            return Ok(None);
        }
        self.verify_marker(&marker).await?;
        Ok(Some(body.clone()))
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
        if !self.config.stream_output
            || !matches!(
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
        // Look up the row first. If trim wins, the marker was durable before deletion.
        let body = match self.stream_body_at(&effect.sid, event.id).await? {
            Some(body) if body.effect == *effect => body,
            _ => match self.retained_body(&event.tid, effect).await? {
                Some(body) => body,
                None => return Ok(None),
            },
        };
        if body != FinalBodyReceipt::new(effect, event, request.previous, completion)? {
            return Ok(Some(AppendOutcome::ContentConflict));
        }
        if self
            .stream_removed_through(&effect.sid)
            .await?
            .is_some_and(|cut| cut >= event.id)
        {
            return Ok(Some(AppendOutcome::Compacted(CompletionCertificate {
                sid: effect.sid.clone(),
                covered_commit: effect.commit,
                proof: self.layout.task_terminal_append(&event.tid)?,
            })));
        }
        Ok(Some(AppendOutcome::AlreadyApplied))
    }
}
