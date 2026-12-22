use super::*;
use publish::terminal_status;

impl StoreTaskFeed {
    pub(super) async fn trim_output(
        &self,
        request: RetentionRequest,
    ) -> Result<TrimOutcome, StoreError> {
        tokio::time::timeout(self.config.scan_duration, self.trim_round(&request))
            .await
            .map_err(|_| unknown("output_trim_budget"))?
            .map_err(|error| after_write(error, "output_trim"))
    }
    pub(super) async fn stream_removed_through(
        &self,
        sid: &Sid,
    ) -> Result<Option<EventId>, StoreError> {
        Ok(self
            .read::<TrimProgress>(&self.layout.output_trim(sid)?)
            .await?
            .and_then(|progress| progress.value.stream_cut?.removed_through))
    }

    async fn trim_round(&self, request: &RetentionRequest) -> Result<TrimOutcome, StoreError> {
        let key = self.layout.output_trim(&request.sid)?;
        let main_stream = self.layout.ev(&request.sid)?;
        let mut budget = CasBudget::new();
        let mut progress;
        loop {
            budget.attempt(&key).await?;
            let existing = budget.io(&key, self.read::<TrimProgress>(&key)).await?;
            let previous_cut = existing
                .as_ref()
                .and_then(|row| row.value.stream_cut.clone());
            let boundary = previous_cut.as_ref().map(|cut| cut.keep_from);
            let removed = previous_cut.as_ref().and_then(|cut| cut.removed_through);
            if let Some(boundary) = boundary
                && boundary >= request.keep_from
            {
                self.trim_stream(&main_stream, boundary).await?;
                return Ok(TrimOutcome::AlreadyTrimmed);
            }
            let head = self.stream_tail(&request.sid).await?;
            let Some(fixed_head) = head.filter(|id| *id >= request.keep_from) else {
                return Ok(TrimOutcome::NotCovered);
            };
            if let Some(existing) = &existing
                && !existing.value.complete
            {
                progress = existing.clone();
                break;
            }
            let candidate = TrimProgress {
                schema_version: 1,
                keep_from: request.keep_from,
                fixed_head,
                after: removed,
                stream_cut: previous_cut,
                complete: false,
            };
            if budget
                .io(
                    &key,
                    self.write(
                        &request.sid,
                        &key,
                        existing.map(|stored| stored.version),
                        &candidate,
                        &key,
                    ),
                )
                .await?
            {
                progress = self
                    .read::<TrimProgress>(&key)
                    .await?
                    .ok_or_else(|| unknown(&key))?;
                break;
            }
        }
        // Work resumes the original fixed cut even if a newer caller asks for a
        // larger boundary. It cannot claim that newer request has been trimmed.
        let target = progress.value.keep_from;
        for _ in 0..self.config.scan_pages {
            let page = self
                .stored_page(
                    &main_stream,
                    progress.value.after,
                    progress.value.fixed_head,
                )
                .await?;
            let finished = page.is_empty() || page.iter().any(|stored| stored.event.id >= target);
            let mut tasks = BTreeMap::<Tid, (EventId, TaskSnapshot)>::new();
            let mut completions = BTreeMap::<String, Completion>::new();
            let mut through = progress.value.after;
            for stored in page
                .into_iter()
                .take_while(|stored| stored.event.id < target)
            {
                if let Some(body) = &stored.final_body {
                    if body.effect.sid != request.sid {
                        return Err(invalid("trim_final_body_session"));
                    }
                    match self.retained_body(&body.tid, &body.effect).await? {
                        None => return Ok(TrimOutcome::NotCovered),
                        Some(confirmed) if confirmed == *body => {}
                        Some(_) => return Err(invalid("trim_final_body_receipt")),
                    }
                } else {
                    let proof_key = self.layout.effect_completion(&stored.effect)?;
                    if !completions.contains_key(&proof_key) {
                        let proof = self.stream_event_completion(&stored.effect, &stored.event).await?;
                        let Some(proof) = proof else {
                            return Ok(TrimOutcome::NotCovered);
                        };
                        completions.insert(proof_key.clone(), proof);
                    }
                    let covered = match completions.get(&proof_key).map(|proof| &proof.operation) {
                        Some(CompletedOperation::Append { first, last, .. }) =>
                            (*first..=*last).contains(&stored.event.id),
                        Some(CompletedOperation::Working { event, tid }) =>
                            *event == stored.event.id && *tid == stored.event.tid,
                        _ => false,
                    };
                    if stored.effect.sid != request.sid || !covered {
                        return Err(invalid("trim_append_proof"));
                    }
                }
                let event = stored.event;
                if let Some((last, _)) = tasks.get_mut(&event.tid) {
                    *last = event.id;
                } else {
                    let Some(task) = self
                        .read::<TaskSnapshot>(&self.layout.task(&event.tid)?)
                        .await?
                    else {
                        return Ok(TrimOutcome::NotCovered);
                    };
                    if task.value.sid != request.sid || task.value.tid != event.tid {
                        return Err(invalid("trim_task_identity"));
                    }
                    tasks.insert(event.tid.clone(), (event.id, task.value));
                }
                through = Some(event.id);
            }
            for (last, task) in tasks.values() {
                if task.snapshot_event_id.is_none_or(|covered| covered < *last) {
                    return Ok(TrimOutcome::NotCovered);
                }
                if let Some(status) = terminal_status(task.content.status) {
                    let Some(reference) = &task.content.result_ref else {
                        return Ok(TrimOutcome::NotCovered);
                    };
                    self.final_record(task, reference, status).await?;
                }
                self.advance_task_retention(task, *last).await?;
            }
            let mut candidate = progress.value.clone();
            candidate.after = through;
            if finished {
                candidate.stream_cut = Some(SessionTrimCut {
                    keep_from: target,
                    removed_through: through,
                });
                candidate.complete = true;
            }
            if !self
                .write(&request.sid, &key, Some(progress.version), &candidate, &key)
                .await?
            {
                return Err(unknown(&key));
            }
            if finished {
                // Persist the logical cut first. A retry can safely repeat native trim.
                self.trim_stream(&main_stream, target).await?;
                return Ok(if target == request.keep_from {
                    TrimOutcome::Trimmed
                } else {
                    TrimOutcome::NotCovered
                });
            }
            progress = self
                .read::<TrimProgress>(&key)
                .await?
                .ok_or_else(|| unknown(&key))?;
        }
        Err(unknown("output_trim_continue"))
    }

    async fn advance_task_retention(
        &self,
        task: &TaskSnapshot,
        through: EventId,
    ) -> Result<(), StoreError> {
        let key = self.layout.task_retention(&task.tid)?;
        let mut budget = CasBudget::new();
        loop {
            budget.attempt(&key).await?;
            let stored = budget.io(&key, self.read::<TaskRetention>(&key)).await?;
            if let Some(stored) = &stored {
                if stored.value.scope != task.scope || stored.value.sid != task.sid {
                    return Err(invalid("trim_task_scope"));
                }
                if stored.value.removed_through >= through {
                    return Ok(());
                }
            }
            let candidate = TaskRetention {
                schema_version: 1,
                scope: task.scope.clone(),
                sid: task.sid.clone(),
                removed_through: through,
            };
            if budget
                .io(
                    &key,
                    self.write(&task.sid, &key, stored.map(|stored| stored.version), &candidate, &key),
                )
                .await?
            {
                return Ok(());
            }
        }
    }
    async fn trim_stream(&self, key: &str, boundary: EventId) -> Result<(), StoreError> {
        tokio::time::timeout(
            self.config.io_timeout,
            self.stores
                .streams
                .trim(key, TrimPolicy::Before(stream_id(boundary))),
        )
        .await
        .map_err(|_| unknown(key))?
        .map_err(|error| crate::error::from_write(&error, key))?;
        Ok(())
    }
}
