use super::*;

enum Reservation {
    NewDispatch(Versioned<Journal>),
    Pending,
    Completed(ReceiptResult),
}

impl StoreDispatch {
    async fn confirmed_receipt(&self, intent: &Intent) -> Result<Option<ReceiptResult>, StoreError> {
        let did = intent.did()?;
        let Some(doc) = self.document(did).await? else {
            return Ok(None);
        };
        let result = doc.value.receipt(intent);
        if result.is_some() && self.config.journal_free && doc.value.due.is_some() {
            let shard = KeyLayout::shard_of(&doc.value.view.spec.sid)?;
            self.register_generation(shard, did, doc.value.receipts.len()).await?;
        }
        Ok(result)
    }

    pub(super) async fn authorize(
        &self,
        source: &EffectSource,
        kind: EffectKind,
    ) -> Result<(Intent, Option<ReceiptResult>), StoreError> {
        let intent = Intent {
            identity: completion_identity(source)?,
            effect: source.effect_id.clone(),
            kind,
        };
        let did = intent.did()?;
        if !did.0.starts_with(&format!("{}.", source.commit.sid.0)) {
            return Err(invalid("dispatch_source_session"));
        }
        if KeyLayout::shard_of(&Sid(did.0.clone()))? != KeyLayout::shard_of(&source.commit.sid)? {
            return Err(invalid("dispatch_source_shard"));
        }
        if bytes(&intent)? > 80 * 1024 {
            return Err(invalid("dispatch_effect_size"));
        }
        let verify = || self.io(
            self.verifier.verify(source, &intent.kind), false, "dispatch_effect_verify",
        );
        if source.control_revision.is_some() {
            verify().await?;
            return Ok((intent, None));
        }
        if !matches!(intent.kind, EffectKind::CreateDispatch { .. })
            && let Some(receipt) = self.confirmed_receipt(&intent).await?
        {
            return Ok((intent, Some(receipt)));
        }
        if matches!(intent.kind, EffectKind::CreateDispatch { .. })
            && self.sessions.as_ref().is_some_and(|s| s.has_committed_dispatch(source, &intent.kind))
        {
            crate::evidence::verify_effect_content(source, &intent.kind)?;
            return Ok((intent, None));
        }
        // For create, check the outbox first. A completed replay can instead
        // prove itself by the immutable receipt even after the outbox advanced.
        if let Err(error) = verify().await
        {
            if let Some(receipt) = self.confirmed_receipt(&intent).await?
            {
                return Ok((intent, Some(receipt)));
            }
            return Err(error);
        }
        Ok((intent, None))
    }
    async fn reserve(&self, intent: &Intent) -> Result<Reservation, StoreError> {
        let did = intent.did()?;
        let shard = KeyLayout::shard_of(&Sid(did.0.clone()))?;
        let key = self.layout.dispatch_journal(shard);
        let mut cached = if matches!(intent.kind, EffectKind::CreateDispatch { .. }) {
            self.last_create.try_lock().ok().and_then(|mut slot| {
                let last = slot.as_mut().filter(|last| last.shard == shard)?;
                last.journal.take().filter(|j| !j.value.directory.iter().any(|d| d.did == *did))
            })
        } else {
            None
        };
        let mut budget = Budget::new();
        loop {
            budget.next(&key).await?;
            let from_cache = cached.is_some();
            let (version, mut root) = match cached.take() {
                Some(j) => (Some(j.version), j.value),
                None => budget.io(&key, self.journal(shard)).await?,
            };
            if let Some(existing) = root.pending.iter().find(|p| p.effect == intent.effect) {
                return if existing == intent {
                    Ok(Reservation::Pending)
                } else {
                    Err(invalid("dispatch_intent_conflict"))
                };
            }
            // Recheck after reading the reservation root. A completed retry need not
            // consume quota even if the original root slot was already released.
            let entry = root.directory.iter().position(|d| d.did == *did);
            if entry.is_some()
                && let Some(receipt) = budget
                    .io(&key, self.document(did))
                    .await?
                    .and_then(|d| d.value.receipt(intent))
            {
                return Ok(Reservation::Completed(receipt));
            }
            let size = bytes(intent)?;
            // Reserve receipt plus queued content and the largest subsequent
            // send/remote evidence before making the intent discoverable.
            let retained = size * 2 + 16 * 1024;
            let critical = intent.critical();
            let pending_limit = self.config.max_pending - if critical { 0 } else { 8 };
            let byte_limit = self.config.pending_bytes - if critical { 0 } else { 64 * 1024 };
            if root.pending.len() >= pending_limit || bytes(&root.pending)? + size > byte_limit {
                return Err(unavailable("dispatch_pending_capacity"));
            }
            let new_did = entry.is_none();
            let entry = if let Some(index) = entry {
                index
            } else {
                if !matches!(intent.kind, EffectKind::CreateDispatch { .. }) {
                    return Err(unavailable("dispatch_missing"));
                }
                if root.directory.len() >= self.config.max_dispatches {
                    if from_cache { continue; }
                    return Err(unavailable("dispatch_history_capacity"));
                }
                root.directory.push(Directory {
                    did: did.clone(),
                    receipts: 0,
                    bytes: 0,
                });
                root.directory.len() - 1
            };
            let count_limit = self.config.max_receipts - if critical { 0 } else { 16 };
            let receipt_limit = self.config.receipt_bytes - if critical { 0 } else { 64 * 1024 };
            let d = &mut root.directory[entry];
            if d.receipts >= count_limit || d.bytes + retained > receipt_limit {
                return Err(unavailable("dispatch_receipt_capacity"));
            }
            d.receipts += 1;
            d.bytes += retained;
            root.pending.push(intent.clone());
            if bytes(&root.directory)? > 256 * 1024 {
                if from_cache { continue; }
                return Err(unavailable("dispatch_directory_capacity"));
            }
            if let Some(written) = budget.io(&key, self.write_version(&key, version, &root)).await? {
                return Ok(if new_did {
                    Reservation::NewDispatch(Versioned { version: written, value: root })
                } else {
                    Reservation::Pending
                });
            }
        }
    }
    pub(super) async fn clear_pending(&self, intent: &Intent) -> Result<(), StoreError> {
        let shard = KeyLayout::shard_of(&Sid(intent.did()?.0.clone()))?;
        let key = self.layout.dispatch_journal(shard);
        let mut budget = Budget::new();
        loop {
            budget.next(&key).await?;
            let (version, mut root) = budget.io(&key, self.journal(shard)).await?;
            let before = root.pending.len();
            root.pending.retain(|p| p != intent);
            if root.pending.len() == before {
                return Ok(());
            }
            if budget.io(&key, self.write_version(&key, version, &root)).await?.is_some() {
                return Ok(());
            }
        }
    }
    pub(super) async fn apply(&self, intent: &Intent, mut fresh_create: bool) -> Result<(ReceiptResult, bool, usize), StoreError> {
        let did = intent.did()?;
        let key = self.layout.disp(did)?;
        let mut budget = Budget::new();
        loop {
            budget.next(&key).await?;
            // On first create, Absent+Replace arbitrates with concurrent helpers.
            // A conflict retries against the actual document and its receipts.
            let current = if std::mem::take(&mut fresh_create) {
                None
            } else {
                budget.io(&key, self.document(did)).await?
            };
            if let Some(d) = &current
                && let Some(receipt) = d.value.receipt(intent)
            {
                return Ok((receipt, false, d.value.receipts.len()));
            }
            let (version, mut doc, result) = match current {
                None => {
                    let EffectKind::CreateDispatch { spec } = &intent.kind else {
                        return Err(unknown(&key));
                    };
                    (
                        None,
                        Document {
                            view: DispatchView {
                                spec: spec.clone(),
                                control: DispatchControlState {
                                    cancel: None,
                                    pending_input: vec![],
                                },
                                execution: DispatchExecution {
                                    holder: None,
                                    phase: DispatchPhase::Created,
                                    remote: None,
                                    confirmed_input_through: None,
                                    cancellation: CancelObservation::NotSent,
                                    outcome: None,
                                },
                            },
                            receipts: vec![],
                            due: Some(TimestampMillis(0)),
                            connector: None,
                        },
                        ReceiptResult::Applied,
                    )
                }
                Some(stored) => {
                    let mut doc = stored.value;
                    let result = apply_control(&mut doc, intent)?;
                    (Some(stored.version), doc, result)
                }
            };
            if self.config.journal_free {
                self.check_receipt_capacity(&doc, intent)?;
            }
            doc.receipts.push(Receipt {
                intent: intent.clone(),
                result: result.clone(),
            });
            doc.due = Some(TimestampMillis(0));
            let mut patch = serde_json::Map::new();
            if version.is_some() {
                doc.discard_confirmed();
                patch.insert("control".into(), encode_json(&doc.view.control)?);
                patch.insert("receipts".into(), encode_json(&doc.receipts)?);
                patch.insert("due".into(), encode_json(&doc.due)?);
            }
            if budget
                .io(&key, self.mutate_disp(&key, version, &doc, patch))
                .await?
            {
                return Ok((result, true, doc.receipts.len()));
            }
        }
    }
    pub(super) async fn execute(
        &self,
        intent: &Intent,
    ) -> Result<(ReceiptResult, bool), StoreError> {
        if self.config.journal_free {
            return self.execute_indexed(intent).await;
        }
        let reserved = match self.reserve(intent).await? {
            Reservation::Completed(receipt) => {
                self.repair_existing(intent).await?;
                return Ok((receipt, false));
            }
            Reservation::NewDispatch(journal) => Some(journal),
            Reservation::Pending => None,
        };
        let did = intent.did()?;
        let id = self.layout.disp(did)?;
        let (result, new, _) = self.apply(intent, reserved.is_some()).await.map_err(|e| after_write(e, &id))?;
        let result = (result, new);
        if let (Some(mut journal), EffectKind::CreateDispatch { spec }, (ReceiptResult::Applied, _)) =
            (reserved, &intent.kind, &result)
        {
            let shard = KeyLayout::shard_of(&spec.sid)?;
            let key = self.layout.dispatch_journal(shard);
            journal.value.pending.retain(|p| p != intent);
            let written = self.write_version(&key, Some(journal.version), &journal.value)
                .await.map_err(|e| after_write(e, &id))?;
            if written.is_none() {
                // Another writer changed the shard. Remove only our own intent from the latest root.
                self.clear_pending(intent).await.map_err(|e| after_write(e, &id))?;
            }
            if let Ok(mut slot) = self.last_create.lock() {
                *slot = Some(ConfirmedCreate {
                    did: did.clone(),
                    pool: spec.pool.clone(),
                    shard,
                    journal: written.filter(|_| journal.value.pending.is_empty())
                        .map(|version| Versioned { version, value: journal.value }),
                });
            }
            // The directory and disp.due already register this creation with scan_due.
            return Ok(result);
        }
        self.clear_pending(intent).await.map_err(|e| after_write(e, &id))?;
        if let Some(doc) = self.document(did).await.map_err(|e| after_write(e, &id))? {
            let _ = self.hint(&doc.value).await;
        }
        Ok(result)
    }
}
fn apply_control(doc: &mut Document, intent: &Intent) -> Result<ReceiptResult, StoreError> {
    match &intent.kind {
        EffectKind::CreateDispatch { .. } => Ok(ReceiptResult::Conflict),
        EffectKind::RequestCancel { intent: cancel, .. } => {
            // Distinct committed effects can share the same remote obligation.
            // Keep each accepted request ID bound to its content even when it
            // did not become the remote cancellation identity.
            let changed_request = |old: &CancelIntent| {
                old.request_id == cancel.request_id && old != cancel
            };
            if doc.view.control.cancel.as_ref().is_some_and(changed_request)
                || doc.receipts.iter().any(|receipt| {
                    receipt.result != ReceiptResult::Conflict
                        && matches!(&receipt.intent.kind,
                            EffectKind::RequestCancel { intent, .. } if changed_request(intent))
                })
            {
                return Ok(ReceiptResult::Conflict);
            }
            if let Some(result) = superseded(doc) {
                return Ok(result);
            }
            if doc.view.control.cancel.is_none() {
                doc.view.control.cancel = Some(cancel.clone());
            }
            Ok(ReceiptResult::Applied)
        }
        EffectKind::PushInput { input, .. } => {
            if let Some(old) = doc
                .receipts
                .iter()
                .filter(|r| r.result == ReceiptResult::Applied)
                .find_map(|r| match &r.intent.kind {
                    EffectKind::PushInput { input: old, .. }
                        if old.seq == input.seq || old.input_id == input.input_id =>
                    {
                        Some(old)
                    }
                    _ => None,
                })
            {
                return Ok(if old == input {
                    ReceiptResult::Applied
                } else {
                    ReceiptResult::Conflict
                });
            }
            if let Some(result) = superseded(doc) {
                return Ok(result);
            }
            if input.seq.0 == 0 {
                return Err(invalid("dispatch_input_zero"));
            }
            doc.view.control.pending_input.push(input.clone());
            doc.view.control.pending_input.sort_by_key(|p| p.seq.0);
            Ok(ReceiptResult::Applied)
        }
        _ => Err(invalid("dispatch_effect_kind")),
    }
}
fn superseded(doc: &Document) -> Option<ReceiptResult> {
    doc.final_outcome()
        .zip(doc.connector.as_ref().and_then(|c| c.finish_evidence.clone()))
        .map(|(outcome, evidence)| ReceiptResult::Superseded { outcome, evidence })
}
