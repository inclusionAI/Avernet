use super::{StoreInboxProducer, storage::*};
use bcs_dist_model::Sid;
use bcs_service_api::port::repo::distributed::common::StoreError;
use bcs_store_api::{
    StoreError as PluginError,
    stream::{AppendId, StreamId},
};
use std::{collections::BTreeMap, num::NonZeroU32, ops::Bound, time::Duration};

impl StoreInboxProducer {
    pub(super) async fn append(
        &self,
        sid: &Sid,
        fields: &BTreeMap<String, Vec<u8>>,
        op: &str,
    ) -> Result<StreamId, StoreError> {
        let mut budget = EqBudget::new();
        let mut id = StreamId {
            major: 1,
            minor: self.inner.clock.unix_micros(),
        };
        let mut uncertain = false;
        let key = self.inner.layout.inbox(sid)?;
        loop {
            budget.attempt(op).await?;
            let result = budget
                .io(op, async {
                    let _permit = self.io_permit().await?;
                    // Leave time for the exact-ID read if the write reply is lost.
                    Ok(tokio::time::timeout(
                        Duration::from_millis(250),
                        self.inner
                            .stream
                            .append(&key, AppendId::Explicit(id), fields),
                    )
                    .await)
                })
                .await
                .map_err(|error| if uncertain { unknown(op) } else { error })?;
            let rejected = match result {
                Ok(Ok(written)) if written == id => return Ok(id),
                Ok(Err(PluginError::IdNotIncreasing)) => true,
                Err(_) | Ok(Err(PluginError::OutcomeUnknown(_)) | Ok(_)) => {
                    uncertain = true;
                    false
                }
                // A refusal only describes this attempt. The earlier write
                // may still land at the same ID.
                Ok(Err(_)) if uncertain => false,
                Ok(Err(error)) => return Err(crate::error::from_write(&error, op)),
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
            if head.major != 1 {
                return Err(invalid("inbox_id_format"));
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
