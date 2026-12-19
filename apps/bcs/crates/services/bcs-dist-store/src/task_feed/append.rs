use super::*;
use storage::{MAX_EVENT_BYTES, bounded_bytes};

impl StoreTaskFeed {
    pub(super) async fn append_batch(
        &self,
        request: AppendCommittedEvents,
        from_delta: bool,
    ) -> Result<AppendOutcome, StoreError> {
        if request.events.is_empty() || request.events.len() > 32 {
            return Err(invalid("output_batch_count"));
        }
        bounded_bytes(&request.events, 256 * 1024)?;
        let mut kind = EffectKind::AppendEvents {
            previous: request.previous,
            events: request.events.clone(),
        };
        bounded_bytes(&kind, 256 * 1024)?;
        let digest = effect_digest(encode_json(&kind)?);
        let first = request
            .events
            .first()
            .ok_or_else(|| invalid("empty_output"))?
            .id;
        let last = request
            .events
            .last()
            .ok_or_else(|| invalid("empty_output"))?
            .id;
        let completion = Completion {
            schema_version: 1,
            identity: completion_identity(&request.source)?,
            digest: digest.clone(),
            operation: CompletedOperation::Append {
                previous: request.previous,
                first,
                last,
            },
        };
        let verified = request.source.control_revision.is_some();
        let local_delta = from_delta && Self::single_text_output(&request.events)
            && self.working_commits.as_ref().is_some_and(|sessions| sessions.has_local_output_commit(&request.source, &kind))
            && self.take_first_output_attempt(&request.source);
        let mut stamp_body = local_delta || (verified && self.verify_append(&request, &mut kind).await?);
        if !local_delta && !self.take_first_output_attempt(&request.source)
            && let Some(outcome) = self.replayed_append(&request, &kind, &completion, last).await?
        {
            return Ok(outcome);
        }
        if request.source.content_digest != digest {
            return self.classify_rejected_append(&request, &digest, invalid("output_effect_digest")).await;
        }
        if !verified {
            match self.verify_append(&request, &mut kind).await {
                Ok(compact) => stamp_body = compact,
                Err(error) => {
                    if let Some(outcome) = self.replayed_append(&request, &kind, &completion, last).await? {
                        return Ok(outcome);
                    }
                    return self.classify_rejected_append(&request, &digest, error).await;
                }
            }
        }
        let body_receipt = if stamp_body {
            Some(FinalBodyReceipt::new(&request.source.effect_id, &request.events[0], request.previous, &completion)?)
        } else { None };
        let mut previous = request.previous;
        let mut tasks = BTreeMap::new();
        let EffectKind::AppendEvents { events, .. } = &kind else {
            return Err(invalid("output_append_kind"));
        };
        let mut encoded = Vec::with_capacity(events.len());
        for event in events {
            if event.id.commit != request.source.commit.sequence
                || previous.is_some_and(|id| id >= event.id)
                || !event
                    .tid
                    .0
                    .starts_with(&format!("{}.", request.source.commit.sid.0))
            {
                return Err(invalid("output_event_identity"));
            }
            previous = Some(event.id);
            if !tasks.contains_key(&event.tid) {
                let task = match self.prior_published_task(&request.source, &event.tid) {
                    Some(row) => row.value.snapshot,
                    None => self.read::<TaskSnapshot>(&self.layout.task(&event.tid)?).await?
                        .ok_or_else(|| unavailable("output_task_missing"))?.value,
                };
                if task.sid != request.source.commit.sid || task.tid != event.tid {
                    return Err(invalid("output_task_identity"));
                }
                self.projection
                    .validate_limits(&task.output_limits)
                    .map_err(|_| invalid("output_task_limits"))?;
                tasks.insert(event.tid.clone(), task);
            }
            self.validate_event(
                event,
                tasks
                    .get(&event.tid)
                    .ok_or_else(|| invalid("output_task_missing"))?,
            )
            .await?;
            encoded.push(bounded_bytes(event, MAX_EVENT_BYTES)?);
        }
        if !self.stream_predecessor(&request.source.commit.sid, request.previous, first).await? {
            // A concurrent publisher may have completed and trimmed this batch.
            return Ok(self.replayed_append(&request, &kind, &completion, last).await?
                .unwrap_or(AppendOutcome::OutOfOrder));
        }
        for (event, bytes) in events.iter().zip(encoded) {
            self.append_stamped(
                &self.layout.ev(&request.source.commit.sid)?,
                event.id,
                &request.source.effect_id,
                bytes,
                body_receipt.as_ref().map(|r| &r.stamp),
            ).await?;
        }
        if body_receipt.is_none() && self.compact_append_task(&request.events).is_none() {
            let hops = if events.iter().any(|event| matches!(event.body, OutputBody::Terminal { .. })) {
                events.iter().map(|event| event.hop.clone()).collect()
            } else {
                Vec::new()
            };
            self.store_completion(&request.source.effect_id, &completion, hops).await?;
        }
        self.retain_terminal(&request.source, kind, completion, false)
            .await.map_err(|error| after_write(error, "terminal_append_marker"))?;
        self.remember_stream_output(&request.source.commit.sid, last, body_receipt);
        Ok(AppendOutcome::Appended)
    }

    // On rejection, a changed shape may hide the original proof locator.
    // Finding that effect can establish a conflict, never authorize new output.
    async fn classify_rejected_append(
        &self, request: &AppendCommittedEvents, requested: &Digest, error: StoreError,
    ) -> Result<AppendOutcome, StoreError> {
        if !matches!(error, StoreError::Invalid { .. }) { return Err(error); }
        let effect = &request.source.effect_id;
        // A changed request can hide the original batch receipt behind a
        // singleton shape. A different durable digest still proves conflict.
        if self.completion(effect).await?.is_some_and(|receipt| &receipt.digest != requested) {
            return Ok(AppendOutcome::ContentConflict);
        }
        let prefix = format!("{}.", effect.sid.0);
        let mut checked = std::collections::BTreeSet::new();
        for event in &request.events {
            if !event.tid.0.starts_with(&prefix) { continue; }
            if self.stream_body_at(&effect.sid, event.id).await?.is_some_and(|body| body.effect == *effect) {
                return Ok(AppendOutcome::ContentConflict);
            }
            if checked.insert(&event.tid)
                && (self.terminal_append_completion(effect, &event.tid, None).await?.is_some()
                    || self.retained_body(&event.tid, effect).await?.is_some())
            {
                return Ok(AppendOutcome::ContentConflict);
            }
        }
        Err(error)
    }

    async fn replayed_append(
        &self, request: &AppendCommittedEvents, kind: &EffectKind, completion: &Completion, last: EventId,
    ) -> Result<Option<AppendOutcome>, StoreError> {
        if let Some(outcome) = self.replayed_body(request, completion).await? {
            return Ok(Some(outcome));
        }
        let (found, batch_hops) = match self.compact_append_task(&request.events) {
            Some(tid) => (
                self.terminal_append_completion(&request.source.effect_id, tid, None).await?, None,
            ),
            None if Self::single_text_output(&request.events) => return Ok(None),
            None => {
                let key = self.layout.effect_completion(&request.source.effect_id)?;
                let Some(receipt) = self.read::<StoredCompletion>(&key).await? else { return Ok(None) };
                (Some(receipt.value.proof), Some(receipt.value.terminal_batch_hops))
            }
        };
        let Some(found) = found else { return Ok(None) };
        if &found != completion { return Ok(Some(AppendOutcome::ContentConflict)); }
        let removed = self.stream_removed_through(&request.source.commit.sid).await?;
        if let Some(hops) = batch_hops
            && request.events.iter().any(|event| matches!(event.body, OutputBody::Terminal { .. }))
        {
            // A multi-event batch writes its shared receipt before per-task terminal markers.
            let mut original = kind.clone();
            let EffectKind::AppendEvents { events, .. } = &mut original else {
                return Err(invalid("output_append_kind"));
            };
            if events.len() != hops.len() {
                return Err(invalid("terminal_batch_hops"));
            }
            for (event, hop) in events.iter_mut().zip(hops) {
                event.hop = hop;
            }
            self.retain_terminal(&request.source, original, completion.clone(), true)
                .await.map_err(|error| after_write(error, "terminal_append_marker"))?;
        }
        self.append_replay_outcome(request, last, removed).map(Some)
    }

    pub(super) async fn append_one(
        &self,
        key: &str,
        id: EventId,
        effect: &EffectId,
        bytes: Vec<u8>,
    ) -> Result<(), StoreError> {
        self.append_stamped(key, id, effect, bytes, None).await
    }
    async fn append_stamped(
        &self, key: &str, id: EventId, effect: &EffectId, bytes: Vec<u8>, stamp: Option<&FinalBodyStamp>,
    ) -> Result<(), StoreError> {
        let deadline = self.deadlines.get(&effect.sid, &self.layout, self.stores.documents.as_ref()).await?;
        if deadline.0 != 0 && self.stores.streams.fixed_expiry().is_none() {
            return Err(invalid("fixed_expiry_required"));
        }
        self.append_row(key, id, effect, bytes, stamp).await?;
        crate::expiry::stream(self.stores.streams.as_ref(), key, deadline, bcs_store_api::StreamAccess::Append).await
    }
    async fn append_row(
        &self, key: &str, id: EventId, effect: &EffectId, bytes: Vec<u8>, stamp: Option<&FinalBodyStamp>,
    ) -> Result<(), StoreError> {
        let fields = BTreeMap::from([
            ("event".to_owned(), bytes),
            ("effect".to_owned(), bounded_bytes(&StreamSource { effect: effect.clone(), final_body: stamp.cloned() }, 1024)?),
        ]);
        if let Some(observe) = &self.append_observer {
            let _ = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| observe(&effect.sid, id)));
        }
        let result = tokio::time::timeout(
            self.config.io_timeout,
            self.stores
                .streams
                .append(key, AppendId::Explicit(stream_id(id)), &fields),
        )
        .await;
        match result {
            Ok(Ok(actual)) if actual == stream_id(id) => return Ok(()),
            Ok(Err(
                bcs_store_api::StoreError::IdNotIncreasing
                | bcs_store_api::StoreError::OutcomeUnknown(_),
            ))
            | Err(_) => {}
            Ok(Err(error)) => return Err(after_write(crate::error::from_write(&error, key), key)),
            Ok(Ok(_)) => return Err(invalid("output_append_id")),
        }
        let page = self
            .io(async {
                self.stores
                    .streams
                    .range(
                        key,
                        Bound::Included(stream_id(id)),
                        Bound::Included(stream_id(id)),
                        NonZeroU32::MIN,
                        false,
                    )
                    .await
                    .map_err(|e| crate::error::from_read(&e))
            })
            .await;
        match page {
            Ok(page)
                if page.entries.len() == 1
                    && page.entries[0].id == stream_id(id)
                    && page.entries[0].fields == fields =>
            {
                Ok(())
            }
            Ok(page) if !page.entries.is_empty() => {
                Err(invalid("output_existing_content_conflict"))
            }
            _ => Err(unknown(key)),
        }
    }

    fn append_replay_outcome(
        &self,
        request: &AppendCommittedEvents,
        last: EventId,
        removed_through: Option<EventId>,
    ) -> Result<AppendOutcome, StoreError> {
        Ok(
            if removed_through.is_some_and(|removed| removed >= last) {
                AppendOutcome::Compacted(CompletionCertificate {
                    sid: request.source.commit.sid.clone(),
                    covered_commit: request.source.commit.sequence,
                    proof: match self.compact_append_task(&request.events) {
                        Some(tid) => self.layout.task_terminal_append(tid)?,
                        None => self.layout.effect_completion(&request.source.effect_id)?,
                    },
                })
            } else {
                AppendOutcome::AlreadyApplied
            },
        )
    }
}
