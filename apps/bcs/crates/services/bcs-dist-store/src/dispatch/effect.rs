use super::*;

impl StoreDispatch {
    async fn confirmed_receipt(&self, intent: &Intent) -> Result<Option<ReceiptResult>, StoreError> {
        let did = intent.did()?;
        let Some(doc) = self.document(did).await? else {
            return Ok(None);
        };
        let result = doc.value.receipt(intent);
        if result.is_some() && doc.value.due.is_some() {
            let shard = KeyLayout::shard_of(&doc.value.view.spec.sid)?;
            self.register_generation(shard, did, doc.value.receipts.len(), doc.value.expires_at_ms).await?;
        }
        Ok(result)
    }

    pub(super) async fn authorize(
        &self,
        source: &EffectSource,
        kind: EffectKind,
    ) -> Result<(Intent, Option<ReceiptResult>), StoreError> {
        let mut intent = Intent {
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
        if source.require_current_owner {
            self.io(self.verifier.verified_checkpoint(source, &mut intent.kind), false, "dispatch_effect_verify").await?;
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
        if let Err(error) = self.io(
            self.verifier.verified_checkpoint(source, &mut intent.kind), false, "dispatch_effect_verify",
        ).await
        {
            if let Some(receipt) = self.confirmed_receipt(&intent).await?
            {
                return Ok((intent, Some(receipt)));
            }
            return Err(error);
        }
        Ok((intent, None))
    }
    pub(super) async fn apply(
        &self,
        intent: &Intent,
        mut fresh_create: bool,
    ) -> Result<(ReceiptResult, bool, Option<(usize, TimestampMillis)>), StoreError> {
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
                let due_generation = d.value.due.is_some().then_some((d.value.receipts.len(), d.value.expires_at_ms));
                return Ok((receipt, false, due_generation));
            }
            let (version, mut doc, result) = match current {
                None => {
                    let EffectKind::CreateDispatch { spec } = &intent.kind else {
                        return Err(unknown(&key));
                    };
                    (
                        None,
                        Document {
                            expires_at_ms: self.deadlines.get(&spec.sid, &self.layout, self.stores.documents.as_ref()).await?,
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
                                    direct_message: None,
                                    rejected_input: None,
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
            self.check_receipt_capacity(&doc, intent)?;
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
                return Ok((result, true, Some((doc.receipts.len(), doc.expires_at_ms))));
            }
        }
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
