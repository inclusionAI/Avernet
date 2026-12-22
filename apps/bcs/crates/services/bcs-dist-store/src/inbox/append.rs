use super::{StoreInboxProducer, storage::*};
use bcs_dist_model::Sid;
use bcs_service_api::port::repo::distributed::common::StoreError;
use bcs_store_api::{
    StoreError as PluginError,
    stream::{AppendId, StreamId},
};
use std::{collections::BTreeMap, num::NonZeroU32, ops::Bound, sync::atomic::Ordering};

impl StoreInboxProducer {
    pub(super) async fn append(
        &self,
        sid: &Sid,
        fields: &BTreeMap<String, Vec<u8>>,
        op: &str,
        deadline: bcs_dist_model::TimestampMillis,
    ) -> Result<StreamId, StoreError> {
        if crate::expiry::elapsed(deadline, self.inner.clock.now()) {
            return Err(invalid("session_expired"));
        }
        let id = self.append_inner(sid, fields, op).await?;
        if deadline.0 != 0 {
            let _permit = self.write_permit().await.map_err(|_| unknown(op))?;
            crate::expiry::stream(
                self.inner.stream.as_ref(), &self.inner.layout.inbox(sid)?, deadline, bcs_store_api::StreamAccess::Append,
            ).await.map_err(|_| unknown(op))?;
        }
        Ok(id)
    }
    async fn append_inner(
        &self,
        sid: &Sid,
        fields: &BTreeMap<String, Vec<u8>>,
        op: &str,
    ) -> Result<StreamId, StoreError> {
        let mut budget = EqBudget::new();
        let mut id = StreamId {
            major: self.writer.as_ref().map_or(1, |writer| writer.major.get()),
            minor: self.inner.clock.unix_micros(),
        };
        let mut uncertain = false;
        let key = self.inner.layout.inbox(sid)?;
        loop {
            budget.attempt_now(op)?;
            let result = budget
                .io(op, async {
                    let _permit = self.write_permit().await?;
                    Ok(self
                        .inner
                        .stream
                        .append(&key, AppendId::Explicit(id), fields)
                        .await)
                })
                .await
                .map_err(|error| if uncertain { unknown(op) } else { error })?;
            let rejected = match result {
                Ok(written) if written == id => return Ok(id),
                Err(PluginError::IdNotIncreasing) => true,
                Err(PluginError::OutcomeUnknown(_)) | Ok(_) => {
                    uncertain = true;
                    false
                }
                // A refusal only describes this attempt. The earlier write
                // may still land at the same ID.
                Err(_) if uncertain => false,
                Err(error) => return Err(crate::error::from_write(&error, op)),
            };
            let bound = Bound::Included(id);
            let rows = budget
                .io(op, async {
                    self.read_inputs(sid, bound, bound, NonZeroU32::MIN, false)
                        .await
                        .map_err(|_| unknown(op))
                })
                .await?;
            match rows.first() {
                Some(row) if row.id != id => return Err(unknown(op)),
                Some(row) if &row.fields == fields => return Ok(id),
                // Without a definitive rejection, a delayed append may still land.
                None if !rejected => continue,
                Some(_) | None => {}
            }

            let head = budget
                .io(op, async {
                    self.read_inputs(
                        sid,
                        Bound::Unbounded,
                        Bound::Unbounded,
                        NonZeroU32::MIN,
                        true,
                    )
                    .await
                    .map_err(|_| unknown(op))
                })
                .await?
                .first()
                .map(|row| row.id)
                .filter(|head| *head >= id)
                .ok_or_else(|| unknown(op))?;
            if head.major > id.major {
                if let Some(writer) = &self.writer {
                    writer.fenced.store(true, Ordering::Release);
                }
                return Err(crate::cell_generation::fenced());
            }
            let next = head
                .minor
                .checked_add(1)
                .ok_or_else(|| invalid("inbox_id_exhausted"))?;
            id.minor = self.inner.clock.unix_micros().max(next);
            uncertain = false;
        }
    }
}
