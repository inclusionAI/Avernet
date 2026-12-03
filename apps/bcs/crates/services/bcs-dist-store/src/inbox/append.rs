use super::{StoreInboxProducer, storage::*};
use bcs_dist_model::{Digest, InboxPos, InputEnvelope, Sid};
use bcs_service_api::port::repo::distributed::common::StoreError;
use bcs_store_api::{
    StoreError as PluginError,
    stream::{AppendId, StreamId},
};
use serde::{Deserialize, Serialize};
use std::{
    collections::BTreeMap, num::NonZeroU32, ops::Bound, sync::atomic::Ordering, time::Duration,
};

pub(super) enum AppendResult {
    Applied,
    RetryAt(StreamId),
}

#[derive(Serialize, Deserialize)]
struct IntermediateAppend {
    digest: Digest,
    candidate: InboxPos,
}

impl StoreInboxProducer {
    pub(super) fn inbox_candidate(&self) -> StreamId {
        StreamId {
            major: self.inner.clock.now().0.max(1) as u64,
            minor: self.inner.inbox_candidates.fetch_add(1, Ordering::Relaxed),
        }
    }

    pub(super) async fn append_candidate(
        &self,
        sid: &Sid,
        id: StreamId,
        fields: &BTreeMap<String, Vec<u8>>,
        op: &str,
        fresh: bool,
    ) -> Result<AppendResult, StoreError> {
        if !fresh {
            match self.inbox_row_matches(sid, id, fields, op).await? {
                Some(true) => return Ok(AppendResult::Applied),
                Some(false) => return self.after_inbox_head(sid, id, op).await,
                None => {} // A late write can still arrive. Submit only the same ID.
            }
        }
        let key = self.inner.layout.inbox(sid)?;
        let result = {
            let _permit = self.io_permit().await?;
            // Leave time in the append episode to reconcile an uncertain reply.
            tokio::time::timeout(
                Duration::from_millis(250),
                self.inner
                    .stream
                    .append(&key, AppendId::Explicit(id), fields),
            )
            .await
        };
        let rejected = match result {
            Ok(Ok(written)) if written == id => return Ok(AppendResult::Applied),
            Ok(Err(PluginError::IdNotIncreasing)) => true,
            Err(_) | Ok(Err(PluginError::OutcomeUnknown(_)) | Ok(_)) => false,
            Ok(Err(error)) => return Err(crate::error::from_write(&error, op)),
        };
        match self.inbox_row_matches(sid, id, fields, op).await? {
            Some(true) => Ok(AppendResult::Applied),
            Some(false) => self.after_inbox_head(sid, id, op).await,
            // With a retained log, definitive rejection prevents every delayed
            // attempt at this ID from landing. A missing row after timeout alone
            // gives no such guarantee.
            None if rejected => self.after_inbox_head(sid, id, op).await,
            None => Err(unknown(op)),
        }
    }

    async fn inbox_row_matches(
        &self,
        sid: &Sid,
        id: StreamId,
        fields: &BTreeMap<String, Vec<u8>>,
        op: &str,
    ) -> Result<Option<bool>, StoreError> {
        let bound = Bound::Included(id);
        let rows = self
            .read_inputs(sid, bound, bound, NonZeroU32::MIN, false)
            .await
            .map_err(|_| unknown(op))?;
        match rows.first() {
            Some(row) if row.id == id => Ok(Some(&row.fields == fields)),
            Some(_) => Err(unknown(op)),
            None => Ok(None),
        }
    }

    async fn after_inbox_head(
        &self,
        sid: &Sid,
        rejected: StreamId,
        op: &str,
    ) -> Result<AppendResult, StoreError> {
        let head = self
            .read_inputs(
                sid,
                Bound::Unbounded,
                Bound::Unbounded,
                NonZeroU32::MIN,
                true,
            )
            .await
            .map_err(|_| unknown(op))?
            .first()
            .map(|row| row.id)
            .filter(|id| *id >= rejected)
            .ok_or_else(|| unknown(op))?;
        let next = if let Some(minor) = head.minor.checked_add(1) {
            StreamId {
                major: head.major,
                minor,
            }
        } else {
            StreamId {
                major: head
                    .major
                    .checked_add(1)
                    .ok_or_else(|| invalid("inbox_id_exhausted"))?,
                minor: 0,
            }
        };
        if next.major == self.inner.clock.now().0.max(1) as u64 {
            self.inner
                .inbox_candidates
                .fetch_max(next.minor.saturating_add(1), Ordering::Relaxed);
        }
        Ok(AppendResult::RetryAt(next))
    }

    pub(super) async fn append_intermediate_row(
        &self,
        input: &InputEnvelope,
        fields: &BTreeMap<String, Vec<u8>>,
    ) -> Result<InboxPos, StoreError> {
        let sid = &input.sid;
        let op = &input.input_id.0;
        let key = self.inner.layout.inbox_append(sid, &input.input_id)?;
        let mut budget = EqBudget::new();
        let mut saved = None;
        loop {
            budget.attempt(op).await?;
            let (version, mut record, fresh) = if let Some((version, record)) = saved.take() {
                (version, record, true)
            } else if let Some((version, record)) =
                budget.io(op, self.load::<IntermediateAppend>(&key)).await?
            {
                (version, record, false)
            } else {
                let record = IntermediateAppend {
                    digest: input.business_digest.clone(),
                    candidate: self.position(sid, self.inbox_candidate()),
                };
                let Some(version) = budget
                    .io(op, self.save_version(&key, None, &record, op))
                    .await?
                else {
                    continue;
                };
                (version, record, true)
            };
            if record.digest != input.business_digest {
                return Err(invalid("inbox_append_content_conflict"));
            }
            let id = self.cursor(sid, &record.candidate)?;
            match budget
                .io(op, self.append_candidate(sid, id, fields, op, fresh))
                .await?
            {
                AppendResult::Applied => return Ok(record.candidate),
                AppendResult::RetryAt(next) => record.candidate = self.position(sid, next),
            }
            if let Some(version) = budget
                .io(op, self.save_version(&key, Some(version), &record, op))
                .await?
            {
                saved = Some((version, record));
            }
        }
    }
}
