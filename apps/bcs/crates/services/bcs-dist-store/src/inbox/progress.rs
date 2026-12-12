//! Each repair visit advances one durable phase. Normal RTT cannot force every
//! retry to repeat an unbounded prefix before reaching its next write.
use super::{
    StoreInboxProducer,
    admission::{OccupiedSlot, Registration},
    state::*,
    storage::*,
};
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::{common::StoreError, inbox::AdmitOutcome};
use bcs_store_api::{
    Version,
    zset::{ZAddMode, ZSetEntry},
};
use std::time::Duration;

pub(super) enum Progress {
    Changed(Version, Box<AdmissionRecord>),
    AppendGranted(Version, Box<AdmissionRecord>),
    Retry,
    Done(AdmitOutcome),
    Full(OccupiedSlot),
}
impl StoreInboxProducer {
    pub(super) async fn progress(
        &self,
        v: Version,
        mut c: AdmissionRecord,
        key: &str,
        new: bool,
    ) -> Result<Progress, StoreError> {
        if let Some(decision) = &c.decision {
            if *decision == Decision::Accepted {
                // Includes replay of a committed decision whose publication was
                // canceled. Never release the slot/return success on a lost index.
                self.ensure_publication(c.sid()).await?;
            }
            self.release_slot(key, &c).await?;
            return Ok(Progress::Done(self.outcome(&c, decision, new)));
        }
        match c.phase {
            Phase::Created => match self.register(key, &c).await? {
                Registration::Full(slot) => return Ok(Progress::Full(slot)),
                Registration::Ready(Some(decision)) => c.decision = Some(decision),
                Registration::Ready(None) => {
                    c.registered = true;
                    c.phase = if c.request.create_session.is_some() {
                        Phase::Registered
                    } else if c.request.create_task.is_some() {
                        Phase::SpecReady
                    } else {
                        Phase::TaskReady
                    };
                }
            },
            Phase::Registered => {
                if let Some(spec) = &c.request.create_session {
                    let spec_key = self.inner.layout.spec(&spec.sid)?;
                    if !self.save(&spec_key, None, spec, key).await? {
                        let (_, stored) = self
                            .load::<SessionSpec>(&spec_key)
                            .await?
                            .ok_or_else(|| unknown(key))?;
                        if stored.scope != spec.scope || stored.target != spec.target {
                            return self.finish_content_conflict(v, c, key).await;
                        }
                    }
                }
                c.phase = if c.request.create_task.is_some() {
                    Phase::SpecReady
                } else {
                    Phase::TaskReady
                };
            }
            Phase::SpecReady | Phase::ScopeIndexed => {
                let task = c
                    .request
                    .create_task
                    .as_ref()
                    .ok_or_else(|| invalid("initial_task_missing"))?;
                let indexes = [
                    self.inner.layout.tasks(&task.scope)?,
                    self.inner.layout.session_tasks(&task.sid)?,
                ];
                // Both additions are insert-only and invisible as Tasks until
                // the document exists. An interrupted pair can repeat safely.
                let start = usize::from(c.phase == Phase::ScopeIndexed);
                for index in &indexes[start..] {
                    let _permit = self.write_permit().await?;
                    tokio::time::timeout(
                        Duration::from_millis(500),
                        self.inner.zset.add(
                            index,
                            &[ZSetEntry {
                                member: task.tid.0.clone(),
                                score: 0.0,
                            }],
                            ZAddMode::InsertOnly,
                        ),
                    )
                    .await
                    .map_err(|_| unknown(key))?
                    .map_err(|e| crate::error::from_write(&e, key))?;
                }
                c.phase = Phase::SessionIndexed;
            }
            Phase::SessionIndexed => {
                let task = c
                    .request
                    .create_task
                    .as_ref()
                    .ok_or_else(|| invalid("initial_task_missing"))?;
                let task_key = self.inner.layout.task(&task.tid)?;
                if !self.save(&task_key, None, task, key).await? {
                    let (_, stored) = self
                        .load::<TaskSnapshot>(&task_key)
                        .await?
                        .ok_or_else(|| unknown(key))?;
                    if stored.scope != task.scope
                        || stored.sid != task.sid
                        || stored.tid != task.tid
                    {
                        return self.finish_content_conflict(v, c, key).await;
                    }
                }
                c.phase = Phase::TaskReady;
            }
            Phase::TaskReady if c.position.is_some() => {
                c.decision = Some(self.decide_slot(key, &c, Decision::Accepted).await?);
            }
            Phase::TaskReady => return self.grant_append(v, c, key).await,
        }
        if c.phase == Phase::TaskReady && c.decision.is_none() && c.position.is_none() {
            return self.grant_append(v, c, key).await;
        }
        self.save_progress(v, c, key).await
    }
    async fn finish_content_conflict(
        &self,
        v: Version,
        mut c: AdmissionRecord,
        key: &str,
    ) -> Result<Progress, StoreError> {
        // These identity fields are frozen. After an interrupted write, the
        // same phase finds the conflict again and copies the existing slot decision.
        c.decision = Some(self.decide_slot(key, &c, Decision::ContentConflict).await?);
        self.save_progress(v, c, key).await
    }
    async fn save_progress(
        &self,
        v: Version,
        c: AdmissionRecord,
        key: &str,
    ) -> Result<Progress, StoreError> {
        Ok(if let Some(written) = self.save_version(key, Some(v), &c, key).await? {
            Progress::Changed(written, Box::new(c))
        } else {
            Progress::Retry
        })
    }
    async fn grant_append(
        &self,
        v: Version,
        mut c: AdmissionRecord,
        key: &str,
    ) -> Result<Progress, StoreError> {
        // Persist the attempt before issuing IO. A retry may append another row,
        // but only the position selected by CAS can be delivered.
        c.append_attempts = c
            .append_attempts
            .checked_add(1)
            .ok_or_else(|| invalid("append_attempt_exhausted"))?;
        let Some(claimed) = self.save_version(key, Some(v), &c, key).await? else {
            return Ok(Progress::Retry);
        };
        Ok(Progress::AppendGranted(claimed, Box::new(c)))
    }

    pub(super) async fn apply_granted_append(&self, claimed: Version, mut c: AdmissionRecord, key: &str) -> Result<Progress, StoreError> {
        let mut fields = crate::codec::encode_inbox_entry(&c.request.input)?;
        fields.insert("admission".into(), key.as_bytes().to_vec());
        let id = self.append(c.sid(), &fields, key).await?;
        c.position = Some(self.position(c.sid(), id));
        // A racing claim/decision may win. Its position/decision is authoritative;
        // this append remains a physical duplicate with durable responsibility.
        self.save_progress(claimed, c, key).await
    }
}
