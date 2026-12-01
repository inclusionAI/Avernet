//! Retained terminal evidence remains verifiable after physical output trimming.
use super::*;
use bcs_service_api::port::repo::distributed::admission::{
    TerminalTaskEvidence, TerminalTaskEvidencePort,
};

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub(super) struct TerminalMarker {
    pub(super) effect: EffectId,
    pub(super) completion: Completion,
    pub(super) kind: EffectKind,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(super) final_body: Option<FinalBodyReceipt>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub(super) publication_is_completion: bool,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    append_is_completion: bool,
}
impl TerminalMarker {
    fn terminal_for(&self, sid: &Sid, tid: &Tid) -> Result<&OutputEvent, StoreError> {
        let EffectKind::AppendEvents { previous, events } = &self.kind else {
            return Err(invalid("terminal_append_kind"));
        };
        if self.effect.sid != *sid || events.is_empty() {
            return Err(invalid("terminal_append_identity"));
        }
        if self.completion.operation
            != (CompletedOperation::Append {
                previous: *previous,
                first: events[0].id,
                last: events[events.len() - 1].id,
            })
        {
            return Err(invalid("terminal_append_operation"));
        }
        let mut matching = events
            .iter()
            .filter(|event| event.tid == *tid && matches!(event.body, OutputBody::Terminal { .. }));
        let Some(event) = matching.next() else {
            return Err(invalid("terminal_event_missing"));
        };
        if matching.next().is_some() || event.id.commit != self.effect.commit {
            return Err(invalid("terminal_event_coverage"));
        }
        Ok(event)
    }

    // The task CAS stores only the receipt. Its immutable snapshot supplies the
    // exact effect body for digest verification and the closure evidence.
    pub(super) fn publication(task: &StoredTask) -> Option<Self> {
        let receipt = task.terminal_publication.as_ref()?;
        Some(Self {
            effect: receipt.effect.clone(),
            completion: receipt.completion.clone(),
            kind: EffectKind::PublishSnapshot { snapshot: task.snapshot.clone() },
            publication_is_completion: true,
            append_is_completion: false,
            final_body: None,
        })
    }

    fn same_publication(&self, other: &Self) -> bool {
        self.effect == other.effect && self.completion == other.completion && self.kind == other.kind && (self.final_body.is_none() || self.final_body == other.final_body)
    }
}

impl StoreTaskFeed {
    pub(super) fn compact_append_task<'a>(&self, events: &'a [OutputEvent]) -> Option<&'a Tid> {
        match events {
            [OutputEvent { tid, body: OutputBody::Terminal { .. }, .. }] if self.config.stream_output => Some(tid),
            _ => None,
        }
    }

    /// A singleton terminal row can name its durable receipt directly. Other
    /// shapes retain the per-effect receipt shared by all their rows.
    pub(super) async fn terminal_append_completion(
        &self, effect: &EffectId, tid: &Tid, stored_event: Option<&OutputEvent>,
    ) -> Result<Option<Completion>, StoreError> {
        if !tid.0.starts_with(&format!("{}.", effect.sid.0)) { return Ok(None) }
        let key = self.layout.task_terminal_append(tid)?;
        let Some(stored) = self.read::<TerminalMarker>(&key).await? else { return Ok(None) };
        let marker = stored.value;
        if marker.effect != *effect { return Ok(None); }
        let terminal = marker.terminal_for(&effect.sid, tid)?;
        if stored_event.is_some_and(|event| event != terminal) {
            return Err(invalid("terminal_append_content"));
        }
        self.verify_marker(&marker).await?;
        Ok(Some(marker.completion))
    }

    pub(super) async fn retain_terminal(
        &self,
        source: &EffectSource,
        kind: EffectKind,
        completion: Completion,
        replay: bool,
    ) -> Result<(), StoreError> {
        self.retain_terminal_marker(source, kind, completion, replay, false).await
    }

    pub(super) async fn retain_terminal_marker(
        &self,
        source: &EffectSource,
        kind: EffectKind,
        completion: Completion,
        replay: bool,
        publication_is_completion: bool,
    ) -> Result<(), StoreError> {
        let tids = match &kind {
            EffectKind::AppendEvents { events, .. } => events
                .iter()
                .filter(|e| matches!(e.body, OutputBody::Terminal { .. }))
                .map(|e| e.tid.clone())
                .collect::<Vec<_>>(),
            EffectKind::PublishSnapshot { snapshot }
                if publish::terminal_status(snapshot.content.status).is_some() =>
            {
                vec![snapshot.tid.clone()]
            }
            _ => return Ok(()),
        };
        if tids.is_empty() {
            return Ok(());
        }
        if completion.identity != completion_identity(source)?
            || completion.digest != digest_json(&encode_json(&kind)?)
        {
            return Err(invalid("terminal_completion_conflict"));
        }
        let append_is_completion = matches!(&kind, EffectKind::AppendEvents { events, .. }
            if self.compact_append_task(events).is_some());
        let final_body = match &kind {
            EffectKind::AppendEvents { previous, events } if append_is_completion => {
                self.body_before_terminal(&events[0].tid, &source.commit.sid, *previous).await?
            }
            _ => None,
        };
        let marker = TerminalMarker {
            final_body,
            append_is_completion,
            effect: source.effect_id.clone(),
            completion,
            kind,
            publication_is_completion,
        };
        for tid in tids {
            let key = match marker.kind {
                EffectKind::AppendEvents { .. } => self.layout.task_terminal_append(&tid)?,
                _ => self.layout.task_terminal_publish(&tid)?,
            };
            if replay
                && let Some(existing) = self.read::<TerminalMarker>(&key).await?
            {
                if !marker.same_publication(&existing.value) {
                    return Err(invalid("terminal_marker_conflict"));
                }
                self.verify_marker(&existing.value).await?;
                continue;
            }
            match self.write(&key, None, &marker, &key).await {
                Ok(true) => {}
                result => match self.read::<TerminalMarker>(&key).await {
                    Ok(Some(stored)) if marker.same_publication(&stored.value) => {
                        self.verify_marker(&stored.value).await?;
                    }
                    Ok(Some(_)) => return Err(invalid("terminal_marker_conflict")),
                    _ => {
                        return Err(match result {
                            Err(e) => e,
                            _ => unknown(&key),
                        });
                    }
                },
            }
            if self.config.stream_output
                && let Ok(event) = marker.terminal_for(&source.commit.sid, &tid)
                && let Ok(mut cached) = self.terminal_output.lock()
            {
                *cached = Some((source.commit.sid.clone(), event.clone()));
            }
        }
        Ok(())
    }
    /// A terminal snapshot must cover this task's archived terminal event. A
    /// later session cut is allowed; it must also have reached the streams.
    pub(super) async fn stream_terminal_covers(
        &self, snapshot: &TaskSnapshot, status: TerminalStatus,
    ) -> Result<bool, StoreError> {
        let cut = snapshot.snapshot_event_id.ok_or_else(|| invalid("terminal_event_coverage"))?;
        let cached = self.terminal_output.lock().ok().and_then(|entry| entry.as_ref()
            .filter(|(sid, e)| *sid == snapshot.sid && e.tid == snapshot.tid)
            .map(|(_, e)| e.clone()));
        let event = if let Some(event) = cached {
            event
        } else {
            let key = self.layout.task_terminal_append(&snapshot.tid)?;
            let Some(row) = self.read::<TerminalMarker>(&key).await? else { return Ok(false) };
            self.verify_marker(&row.value).await?;
            row.value.terminal_for(&snapshot.sid, &snapshot.tid)?.clone()
        };
        if !matches!(&event.body, OutputBody::Terminal { status: recorded, result_ref }
            if *recorded == status && Some(result_ref) == snapshot.content.result_ref.as_ref())
            || cut < event.id || cut.commit > snapshot.source_commit
        {
            return Err(invalid("terminal_event_coverage"));
        }
        if cut == event.id { return Ok(true); }
        self.stream_covers(&snapshot.sid, Some(cut)).await
    }

    pub(super) async fn verify_marker(&self, marker: &TerminalMarker) -> Result<(), StoreError> {
        let completion = &marker.completion;
        if let Some(body) = &marker.final_body {
            let terminal = marker.terminal_for(&marker.effect.sid, &body.tid)?;
            if !marker.append_is_completion || body.effect.sid != marker.effect.sid
                || body.event.commit != body.effect.commit || body.event >= terminal.id
                || !matches!(&marker.kind, EffectKind::AppendEvents { previous, .. } if *previous == Some(body.event))
            {
                return Err(invalid("terminal_final_body_receipt"));
            }
        }
        if marker.append_is_completion {
            if marker.publication_is_completion || !matches!(&marker.kind,
                EffectKind::AppendEvents { events, .. } if matches!(events.as_slice(),
                    [OutputEvent { body: OutputBody::Terminal { .. }, .. }]))
            {
                return Err(invalid("terminal_append_kind"));
            }
        } else if marker.publication_is_completion {
            if !matches!(&marker.kind, EffectKind::PublishSnapshot { snapshot }
                if publish::terminal_status(snapshot.content.status).is_some())
            {
                return Err(invalid("terminal_publication_kind"));
            }
        } else {
            let stored = self.completion(&marker.effect).await?
                .ok_or_else(|| unavailable("terminal_completion_missing"))?;
            if stored != *completion {
                return Err(invalid("terminal_marker_digest"));
            }
        }
        if completion.schema_version != 1
            || completion.digest != digest_json(&encode_json(&marker.kind)?)
        {
            return Err(invalid("terminal_marker_digest"));
        }
        let identity: serde_json::Value = serde_json::from_str(&completion.identity)
            .map_err(|_| invalid("terminal_marker_identity"))?;
        if identity["effect_id"] != encode_json(&marker.effect)?
            || identity["effect_digest"] != encode_json(&completion.digest)?
            || identity["sequence"] != encode_json(&marker.effect.commit)?
        {
            return Err(invalid("terminal_marker_identity"));
        }
        Ok(())
    }
    async fn terminal_evidence_inner(
        &self,
        scope: &TaskScope,
        tid: &Tid,
    ) -> Result<Option<TerminalTaskEvidence>, StoreError> {
        let Some(row) = self.scoped_stored_task(scope, tid).await? else { return Ok(None) };
        let embedded = TerminalMarker::publication(&row.value);
        let task = row.value.snapshot;
        let Some(status) = publish::terminal_status(task.content.status) else {
            return Ok(None);
        };
        self.projection
            .validate_task_limits(&task, &task.output_limits)
            .map_err(|_| invalid("terminal_frozen_limits"))?;
        let Some(append) = self
            .read::<TerminalMarker>(&self.layout.task_terminal_append(tid)?)
            .await?
            .map(|m| m.value)
        else {
            return Ok(None);
        };
        let publication = match embedded {
            Some(marker) => marker,
            None => {
                let key = self.layout.task_terminal_publish(tid)?;
                let Some(marker) = self.read::<TerminalMarker>(&key).await? else { return Ok(None) };
                marker.value
            }
        };
        self.verify_marker(&append).await?;
        self.verify_marker(&publication).await?;
        let EffectKind::PublishSnapshot { snapshot } = &publication.kind else {
            return Err(invalid("terminal_publication_kind"));
        };
        if *snapshot != task
            || publication.effect.sid != task.sid
            || publication.effect.commit != task.source_commit
        {
            return Err(invalid("terminal_publication_snapshot"));
        }
        if publication.completion.operation
            != (CompletedOperation::Publish {
                tid: tid.clone(),
                source_commit: task.source_commit,
            })
        {
            return Err(invalid("terminal_publication_operation"));
        }
        let event = append.terminal_for(&task.sid, tid)?;
        if task.snapshot_event_id.is_none_or(|covered| covered < event.id) {
            return Err(invalid("terminal_event_coverage"));
        }
        let OutputBody::Terminal {
            status: event_status,
            result_ref,
        } = &event.body
        else {
            return Err(invalid("terminal_event_kind"));
        };
        if *event_status != status
            || task.content.result_ref.as_ref() != Some(result_ref)
            || !task.content.interactions.is_empty()
        {
            return Err(invalid("terminal_event_content"));
        }
        let record = self.final_record(&task, result_ref, status).await?;
        let display = self
            .display(&task.content.snapshot, &task.output_limits)
            .await?;
        if self.display(&record.snapshot, &task.output_limits).await? != display {
            return Err(invalid("terminal_archive_display"));
        }
        if !self.config.stream_output
            && self.head(&task.sid).await?.1.completed_head.is_none_or(|id| id < event.id)
        {
            return Err(invalid("terminal_head_coverage"));
        }
        Ok(Some(TerminalTaskEvidence {
            scope: scope.clone(),
            sid: task.sid.clone(),
            tid: tid.clone(),
            terminal_event: event.id,
            source_commit: task.source_commit,
            result_ref: result_ref.clone(),
            archive_digest: digest_json(&encode_json(&record)?),
            publication_digest: digest_json(
                &serde_json::json!({"append":append,"publication":publication,"task":task}),
            ),
        }))
    }
}
#[async_trait]
impl TerminalTaskEvidencePort for StoreTaskFeed {
    async fn terminal_evidence(
        &self,
        scope: &TaskScope,
        tid: &Tid,
    ) -> Result<Option<TerminalTaskEvidence>, StoreError> {
        tokio::time::timeout(
            self.config.scan_duration,
            self.terminal_evidence_inner(scope, tid),
        )
        .await
        .map_err(|_| unavailable("terminal_evidence_timeout"))?
    }
}
