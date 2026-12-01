use super::*;
use storage::{MAX_EVENT_BYTES, bounded_bytes, display_event};

enum ReserveOutcome {
    Reserved(Option<Version>, OutputHead),
    Finished(AppendOutcome),
}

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
        let kind = EffectKind::AppendEvents {
            previous: request.previous,
            events: request.events.clone(),
        };
        bounded_bytes(&kind, 256 * 1024)?;
        let digest = digest_json(&encode_json(&kind)?);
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
        let local_delta = from_delta && self.config.stream_output && Self::single_text_output(&request.events)
            && self.working_commits.as_ref().is_some_and(|sessions| sessions.has_local_output_commit(&request.source, &kind))
            && self.take_first_output_attempt(&request.source);
        let mut stamp_body = local_delta || (verified && self.verify_append(&request, &kind).await?);
        if !local_delta && !self.take_first_output_attempt(&request.source)
            && let Some(outcome) = self.replayed_append(&request, &kind, &completion, last).await?
        {
            return Ok(outcome);
        }
        if request.source.content_digest != digest {
            return self.classify_rejected_append(&request, invalid("output_effect_digest")).await;
        }
        if !verified {
            match self.verify_append(&request, &kind).await {
                Ok(compact) => stamp_body = compact,
                Err(error) => {
                    if let Some(outcome) = self.replayed_append(&request, &kind, &completion, last).await? {
                        return Ok(outcome);
                    }
                    return self.classify_rejected_append(&request, error).await;
                }
            }
        }
        let mut body_receipt = if stamp_body {
            Some(FinalBodyReceipt::new(&request.source.effect_id, &request.events[0], request.previous, &completion)?)
        } else { None };
        let mut previous = request.previous;
        let mut tasks = BTreeMap::new();
        let mut encoded = Vec::with_capacity(request.events.len());
        for event in &request.events {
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
        let reserved = if self.config.stream_output {
            if !self.stream_predecessor(&request.source.commit.sid, request.previous, first).await? {
                // Another publisher may have completed and trimmed this exact
                // batch after our authority check. Its receipt still proves replay.
                return Ok(self.replayed_append(&request, &kind, &completion, last).await?
                    .unwrap_or(AppendOutcome::OutOfOrder));
            }
            None
        } else {
            match self.reserve_append(&request, &completion, &kind, first, last).await? {
                ReserveOutcome::Reserved(version, head) => Some((version, head)),
                ReserveOutcome::Finished(outcome) => return Ok(outcome),
            }
        };
        for (event, bytes) in request.events.iter().zip(encoded) {
            let display_bytes = (!self.config.stream_output && display_event(event)).then(|| bytes.clone());
            let exact_format = self.append_stamped(
                &self.layout.ev(&request.source.commit.sid)?,
                event.id,
                &request.source.effect_id,
                bytes,
                body_receipt.as_ref().map(|r| &r.stamp),
            ).await?;
            if !exact_format { body_receipt = None; }
            // Readers of the original head-based format restore from the display stream.
            if let Some(bytes) = display_bytes {
                self.append_one(
                    &self.layout.task_display_ev(&event.tid)?,
                    event.id,
                    &request.source.effect_id,
                    bytes,
                )
                .await?;
            }
        }
        if body_receipt.is_none() && self.compact_append_task(&request.events).is_none() {
            self.complete(&request.source.effect_id, &completion).await?;
        }
        if let Some(reserved) = reserved {
            if !reserved.1.pending.as_ref().is_some_and(|pending| pending.visible_on_completion) {
                self.finish_append(&request.source, &completion, Some(reserved)).await?;
            }
        }
        self.retain_terminal(&request.source, kind, completion, false)
            .await.map_err(|error| after_write(error, "terminal_append_marker"))?;
        if self.config.stream_output {
            self.remember_stream_output(&request.source.commit.sid, last, body_receipt);
        }
        Ok(AppendOutcome::Appended)
    }

    // On rejection, a changed shape may hide the original proof locator.
    // Finding that effect can establish a conflict, never authorize new output.
    async fn classify_rejected_append(
        &self, request: &AppendCommittedEvents, error: StoreError,
    ) -> Result<AppendOutcome, StoreError> {
        if !matches!(error, StoreError::Invalid { .. }) || !self.config.stream_output { return Err(error); }
        let effect = &request.source.effect_id;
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
        let marker = match self.compact_append_task(&request.events) {
            Some(tid) => self.terminal_append_completion(&request.source.effect_id, tid, None).await?,
            None => None,
        };
        let repair_marker = marker.is_none();
        let found = match marker {
            Some(proof) => proof,
            None => {
                let Some(proof) = self.completion(&request.source.effect_id).await? else {
                    return Ok(None);
                };
                proof
            }
        };
        if &found != completion { return Ok(Some(AppendOutcome::ContentConflict)); }
        let removed = self.replayed_removal(&request.source, completion).await?;
        if repair_marker {
            // Earlier formats wrote the generic receipt before the terminal marker.
            self.retain_terminal(&request.source, kind.clone(), completion.clone(), true)
                .await.map_err(|error| after_write(error, "terminal_append_marker"))?;
        }
        self.append_replay_outcome(request, last, removed).map(Some)
    }

    async fn reserve_append(
        &self,
        request: &AppendCommittedEvents,
        completion: &Completion,
        kind: &EffectKind,
        first: EventId,
        last: EventId,
    ) -> Result<ReserveOutcome, StoreError> {
        let reservation = AppendReservation {
            identity: completion.identity.clone(),
            digest: completion.digest.clone(),
            effect: request.source.effect_id.clone(),
            previous: request.previous,
            first,
            last,
            visible_on_completion: self.config.defer_append_head_update,
        };
        let key = self.layout.output_head(&request.source.commit.sid)?;
        let mut budget = CasBudget::new();
        let reserved = loop {
            budget.attempt(&key).await?;
            let (version, mut head) = budget
                .io(&key, self.head(&request.source.commit.sid))
                .await?;
            if let Some(pending) = &head.pending {
                // A reopened writer follows the format of the existing reservation.
                let mut expected = reservation.clone();
                expected.visible_on_completion = pending.visible_on_completion;
                if pending != &expected {
                    return Ok(ReserveOutcome::Finished(AppendOutcome::OutOfOrder));
                }
                break (version, head);
            }
            if head.completed_head != request.previous {
                // A same-effect writer may have completed after our first lookup.
                if head.completed_head.is_some_and(|visible| visible >= last)
                    && self.completion(&request.source.effect_id).await?.as_ref() == Some(completion)
                {
                    self.retain_terminal(&request.source, kind.clone(), completion.clone(), true)
                        .await.map_err(|error| after_write(error, "terminal_append_marker"))?;
                    return Ok(ReserveOutcome::Finished(self.append_replay_outcome(request, last, head.removed_through)?));
                }
                return Ok(ReserveOutcome::Finished(AppendOutcome::OutOfOrder));
            }
            if version.is_none() {
                // A lost head must not authorize resetting an extant stream.
                let existing = budget
                    .io(&key, async {
                        self.stores
                            .streams
                            .range(
                                &self.layout.ev(&request.source.commit.sid)?,
                                Bound::Unbounded,
                                Bound::Unbounded,
                                NonZeroU32::MIN,
                                true,
                            )
                            .await
                            .map_err(|e| crate::error::from_read(&e))
                    })
                    .await?;
                if !existing.entries.is_empty() {
                    return Err(invalid("output_head_missing"));
                }
            }
            head.first_working = None;
            head.pending = Some(reservation.clone());
            if let Some(written) = budget
                .io(&key, self.write_version(&key, version, &head, &key))
                .await?
            {
                break (Some(written), head);
            }
        };
        Ok(ReserveOutcome::Reserved(reserved.0, reserved.1))
    }

    async fn replayed_removal(
        &self, source: &EffectSource, completion: &Completion,
    ) -> Result<Option<EventId>, StoreError> {
        if self.config.stream_output {
            return self.stream_removed_through(&source.commit.sid).await;
        }
        Ok(self.finish_append(source, completion, None).await?.removed_through)
    }

    pub(super) async fn append_one(
        &self,
        key: &str,
        id: EventId,
        effect: &EffectId,
        bytes: Vec<u8>,
    ) -> Result<(), StoreError> {
        self.append_stamped(key, id, effect, bytes, None).await.map(drop)
    }
    async fn append_stamped(
        &self, key: &str, id: EventId, effect: &EffectId, bytes: Vec<u8>, stamp: Option<&FinalBodyStamp>,
    ) -> Result<bool, StoreError> {
        let mut fields = BTreeMap::from([
            ("event".to_owned(), bytes),
            ("effect".to_owned(), bounded_bytes(&StreamSource { effect: effect.clone(), final_body: stamp.cloned() }, 1024)?),
        ]);
        let result = tokio::time::timeout(
            self.config.io_timeout,
            self.stores
                .streams
                .append(key, AppendId::Explicit(stream_id(id)), &fields),
        )
        .await;
        match result {
            Ok(Ok(actual)) if actual == stream_id(id) => return Ok(true),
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
                Ok(true)
            }
            Ok(page) if stamp.is_some() && page.entries.len() == 1 && page.entries[0].id == stream_id(id) => {
                // A previous writer may have appended the legacy row and crashed
                // before its separate completion. Finish it in the original format.
                fields.insert("effect".into(), bounded_bytes(effect, 1024)?);
                if page.entries[0].fields == fields { Ok(false) } else { Err(invalid("output_existing_content_conflict")) }
            }
            Ok(page) if !page.entries.is_empty() => {
                Err(invalid("output_existing_content_conflict"))
            }
            _ => Err(unknown(key)),
        }
    }

    async fn finish_append(
        &self,
        source: &EffectSource,
        completion: &Completion,
        mut reserved: Option<(Option<Version>, OutputHead)>,
    ) -> Result<OutputHead, StoreError> {
        let CompletedOperation::Append {
            previous,
            first,
            last,
        } = completion.operation
        else {
            return Err(invalid("output_completion_kind"));
        };
        let key = self.layout.output_head(&source.commit.sid)?;
        let mut budget = CasBudget::new();
        loop {
            budget.attempt(&key).await?;
            let (version, mut head) = match reserved.take() {
                Some(confirmed) => confirmed,
                None => budget.io(&key, self.head_with_completion(
                    &source.commit.sid, Some((&source.effect_id, completion)),
                )).await?,
            };
            if head.completed_head.is_some_and(|id| id >= last) {
                return Ok(head);
            }
            let expected = AppendReservation {
                identity: completion.identity.clone(),
                digest: completion.digest.clone(),
                effect: source.effect_id.clone(),
                previous,
                first,
                last,
                visible_on_completion: false,
            };
            if head.pending.as_ref() != Some(&expected) || head.completed_head != previous {
                return Err(invalid("output_completion_head"));
            }
            head.completed_head = Some(last);
            head.pending = None;
            if budget
                .io(&key, self.write(&key, version, &head, &key))
                .await?
            {
                return Ok(head);
            }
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
