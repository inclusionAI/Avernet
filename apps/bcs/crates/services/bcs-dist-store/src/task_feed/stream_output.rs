//! The durable outbox fixes the event IDs and the
//! stream itself rejects insertion behind its last ID, including after trim.
use super::*;

impl StoreTaskFeed {
    pub(super) fn remember_stream_output(&self, sid: &Sid, last: EventId, body: Option<FinalBodyReceipt>) {
        if let Ok(mut tip) = self.stream_tip.lock() {
            if tip.as_ref().is_some_and(|tip| tip.sid == *sid && tip.event >= last) {
                return;
            }
            *tip = Some(StreamTip { sid: sid.clone(), event: last, body });
        }
    }

    fn known_tip(&self, sid: &Sid) -> Option<EventId> {
        self.stream_tip.lock().ok()?.as_ref()
            .filter(|tip| tip.sid == *sid).map(|tip| tip.event)
    }

    /// An interrupted append can already have stored some of its own entries.
    /// Look immediately before the first requested ID, not at the physical tail.
    pub(super) async fn stream_predecessor(
        &self, sid: &Sid, previous: Option<EventId>, first: EventId,
    ) -> Result<bool, StoreError> {
        if previous.is_some() && self.known_tip(sid) == previous {
            return Ok(true);
        }
        let key = self.layout.ev(sid)?;
        let page = self.io(async {
            self.stores.streams.range(&key, Bound::Unbounded, Bound::Excluded(stream_id(first)),
                NonZeroU32::MIN, true).await.map_err(|e| crate::error::from_read(&e))
        }).await?;
        let Some(row) = page.entries.first() else {
            return Ok(self.stream_removed_through(sid).await? == previous);
        };
        if Some(event_id(row.id)?) != previous {
            return Ok(false);
        }
        self.row_completed(sid, row).await
    }

    /// A snapshot can cover an older event from this session. A confirmed
    /// exact local position needs no read. Other positions need durable proof.
    pub(super) async fn stream_covers(&self, sid: &Sid, position: Option<EventId>) -> Result<bool, StoreError> {
        let Some(id) = position else { return Ok(true) };
        if self.known_tip(sid) == Some(id) { return Ok(true) }
        let key = self.layout.ev(sid)?;
        let point = Bound::Included(stream_id(id));
        let page = self.io(async {
            self.stores.streams.range(&key, point, point, NonZeroU32::MIN, false)
                .await.map_err(|e| crate::error::from_read(&e))
        }).await?;
        match page.entries.first() {
            Some(row) => self.row_completed(sid, row).await,
            None => Ok(self.stream_removed_through(sid).await?.is_some_and(|last| last >= id)),
        }
    }

    pub(super) async fn stream_event_completion(
        &self, effect: &EffectId, event: &OutputEvent,
    ) -> Result<Option<Completion>, StoreError> {
        if matches!(event.body, OutputBody::Terminal { .. })
            && let Some(proof) = self.terminal_append_completion(effect, &event.tid, Some(event)).await?
        {
            return Ok(Some(proof));
        }
        if let Some(proof) = self.completion(effect).await? {
            let CompletedOperation::Append { first, last, .. } = proof.operation else {
                return Err(invalid("output_event_receipt"));
            };
            if first == last && (matches!(event.body, OutputBody::Terminal { .. })
                || Self::single_text_output(std::slice::from_ref(event)))
            {
                return Err(invalid("output_event_receipt"));
            }
            return Ok(Some(proof));
        }
        if matches!(event.body, OutputBody::Status { status: TaskStatus::Working, .. }) {
            return self.working_completion_for(&event.tid, effect).await;
        }
        Ok(None)
    }

    async fn row_completed(&self, sid: &Sid, row: &StreamEntry) -> Result<bool, StoreError> {
        self.ensure_output_expiry(sid, &self.layout.ev(sid)?).await?;
        let (stored, _) = storage::StoredOutput::decode(row)?;
        if stored.effect.sid != *sid { return Err(invalid("output_stream_coverage")); }
        if stored.final_body.is_some() { return Ok(true); }
        let event = stored.event;
        let proof = self.stream_event_completion(&stored.effect, &event).await?;
        Ok(proof.is_some_and(|p| match p.operation {
            CompletedOperation::Append { first, last, .. } => (first..=last).contains(&event.id),
            CompletedOperation::Working { tid, event: id } => tid == event.tid && id == event.id,
            _ => false,
        }))
    }
}
