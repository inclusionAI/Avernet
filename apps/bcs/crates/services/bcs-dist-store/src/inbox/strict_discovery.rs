//! Write-ahead discovery for the cross-document license CAS. A marker is not
//! an activation: only the matching checkpoint can authorize a Start. Put it
//! beyond all wall-clock scores so ordinary due/settle never touch it.
use super::{StoreInboxProducer, producer::AdmissionResult, storage::*};
use crate::{
    group_admission::{GroupRequestRow, decode_strict_license, strict_round_input_id},
    layout::KeyLayout,
};
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::{common::StoreError, inbox::AdmitOutcome};
use bcs_store_api::zset::{ZAddMode, ZSetEntry};
use serde::{Deserialize, Serialize};

pub(super) const PREFIX: &str = "strict-prepare:";
#[derive(Serialize, Deserialize)]
struct Marker {
    sid: Sid,
    head: u64,
    generation: u64,
    tid: Tid,
    request: RequestId,
    digest: Digest,
}

impl StoreInboxProducer {
    pub(crate) async fn index_license_cas(
        &self,
        r: &AcceptedRound,
        head: u64,
    ) -> Result<String, StoreError> {
        let key = &r.input.key;
        let marker = Marker {
            sid: key.sid.clone(),
            tid: key.tid.clone(),
            generation: key.generation.get(),
            head,
            request: r.request_id.clone(),
            digest: r.request_digest.clone(),
        };
        let member = format!(
            "{PREFIX}{}",
            serde_json::to_string(&marker).map_err(|_| invalid("strict_marker"))?
        );
        let index = self.inner.layout.active(KeyLayout::shard_of(&key.sid)?);
        let _permit = self.io_permit().await?;
        tokio::time::timeout(
            std::time::Duration::from_millis(100),
            self.inner.zset.add(
                &index,
                &[ZSetEntry {
                    member: member.clone(),
                    score: f64::MAX,
                }],
                ZAddMode::InsertOnly,
            ),
        )
        .await
        .map_err(|_| unknown(&index))?
        .map_err(|e| crate::error::from_write(&e, &index))?;
        Ok(member)
    }
    pub(crate) async fn clear_license_marker(
        &self,
        shard: ShardId,
        member: &str,
    ) -> Result<(), StoreError> {
        let index = self.inner.layout.active(shard);
        let _permit = self.io_permit().await?;
        tokio::time::timeout(
            std::time::Duration::from_millis(100),
            self.inner.zset.remove(&index, &[member.to_owned()]),
        )
        .await
        .map_err(|_| unknown(&index))?
        .map_err(|e| crate::error::from_write(&e, &index))?;
        Ok(())
    }
    /// Report a failed write/read to the caller. On its next page visit
    /// skip that one marker briefly so a broken session cannot starve all
    /// later keys in the shard. The durable marker is never acknowledged.
    pub(super) async fn visit_license_marker(
        &self,
        shard: ShardId,
        member: &str,
        deadline: tokio::time::Instant,
    ) -> Result<Option<Sid>, StoreError> {
        let backoff = || {
            self.inner
                .marker_backoff
                .lock()
                .map_err(|_| invalid("strict_marker_backoff"))
        };
        {
            let now = std::time::Instant::now();
            let mut retries = backoff()?;
            if let Some(until) = retries.get(member) {
                // Even the first visit AFTER expiry yields the cursor. An outer
                // cancellation may have dropped the repair before it returned.
                if now >= *until { retries.remove(member); }
                return Ok(None);
            }
            if retries.len() >= 128
                && let Some(oldest) = retries.iter().min_by_key(|(_, until)| **until).map(|(key, _)| key.clone())
            {
                retries.remove(&oldest);
            }
            retries.insert(member.to_owned(), now + std::time::Duration::from_secs(1));
        }
        let result = tokio::time::timeout_at(deadline, self.repair_license_marker(shard, member))
            .await.map_err(|_| unknown("strict_marker_repair"))?;
        if result.is_ok() { backoff()?.remove(member); }
        result
    }
    async fn repair_license_marker(
        &self,
        shard: ShardId,
        member: &str,
    ) -> Result<Option<Sid>, StoreError> {
        let m: Marker = serde_json::from_str(
            member
                .strip_prefix(PREFIX)
                .ok_or_else(|| invalid("strict_marker"))?,
        )
        .map_err(|_| invalid("strict_marker"))?;
        if KeyLayout::shard_of(&m.sid)? != shard {
            return Err(invalid("strict_marker_shard"));
        }
        let envelope = self
            .checkpoint(&m.sid)
            .await?
            .ok_or_else(|| invalid("strict_marker_checkpoint"))?;
        let checkpoint = envelope.checkpoint;
        let license = checkpoint
            .runner_state
            .and_then(|r| decode_strict_license(&r.state.value));
        let Some(license) = license.as_ref().filter(|l| {
            l.generation.get() == m.generation
                && l.sid == m.sid
                && l.tid == m.tid
                && l.request_id == m.request.0
                && l.request_digest == m.digest.0
        }) else {
            // An install against this exact head can no longer win. The
            // member includes the head, so a newer retry cannot be removed.
            if checkpoint.commit_seq.0 > m.head {
                if let Some(winner) = &license
                    && winner.generation.get() >= m.generation
                {
                    self.forfeit_losing_stage(winner, &m.tid, m.generation, &m.request, &m.digest)
                        .await?;
                }
                self.clear_license_marker(shard, member).await?;
            }
            return Ok(None);
        };
        let row_key =
            self.inner
                .layout
                .group_request(&license.scope, &license.group, &m.request)?;
        let (v, mut row) = self
            .load::<GroupRequestRow>(&row_key)
            .await?
            .ok_or_else(|| invalid("group_request_row_missing"))?;
        if row.request.input.key != license.round_key()
            || row.request.request_digest != m.digest
            || row.request.request_id != m.request
        {
            return Err(invalid("strict_marker_identity"));
        }
        if row.state == "prepared" {
            row.state = "accepted".into();
            if !self.save(&row_key, Some(v), &row, &row_key).await? {
                return Err(unknown(&row_key));
            }
        } else if row.state != "accepted" {
            return Err(invalid("strict_marker_state"));
        }
        let key = self
            .inner
            .layout
            .admission(&license.scope, &strict_round_input_id(&row.request)?)?;
        if !matches!(
            self.advance(&key, false).await?,
            AdmissionResult::Outcome(AdmitOutcome::Accepted(_) | AdmitOutcome::Duplicate(_))
        ) {
            return Err(invalid("strict_start_rejected"));
        }
        // Accepted and Duplicate both confirm revision-qualified discovery.
        self.clear_license_marker(shard, member).await?;
        Ok(Some(m.sid))
    }
    /// Also help bootstrap/legacy records that predate discovery registration.
    pub(super) async fn help_unlicensed_start(
        &self,
        c: &super::state::AdmissionRecord,
    ) -> Result<(), StoreError> {
        let Some(strict) = &c.strict else {
            return Ok(());
        };
        let Some(winner) = crate::group_admission::probe_strict_license(
            &self.inner.documents,
            &self.inner.layout,
            c.sid(),
        )
        .await?
        else {
            return Ok(());
        };
        if winner.generation.get() < strict.generation
            || winner.generation.get() == strict.generation
                && winner.request_id == strict.request_id
                && winner.tid == c.request.input.tid
        {
            return Ok(());
        }
        let InputBody::User {
            payload: Payload::Inline(v),
        } = &c.request.input.body
        else {
            return Err(invalid("strict_start_body"));
        };
        let r: AcceptedRound =
            serde_json::from_value(v.clone()).map_err(|_| invalid("strict_start_body"))?;
        if r.input.key.sid != *c.sid()
            || r.input.key.tid != c.request.input.tid
            || r.input.key.scope != winner.scope
            || r.input.key.group != winner.group
            || r.input.key.generation.get() != strict.generation
            || r.request_id.0 != strict.request_id
            || strict_round_input_id(&r)? != c.request.input.input_id
        {
            return Err(invalid("strict_start_binding"));
        }
        self.forfeit_losing_stage(
            &winner,
            &r.input.key.tid,
            strict.generation,
            &r.request_id,
            &r.request_digest,
        )
        .await
    }

    async fn forfeit_losing_stage(
        &self,
        winner: &crate::group_admission::StrictLicense,
        tid: &Tid,
        generation: u64,
        request: &RequestId,
        digest: &Digest,
    ) -> Result<(), StoreError> {
        // A changed head alone is NOT proof of loss (an unrelated commit may
        // have advanced it). Only another installed round fences this generation.
        let row_key = self
            .inner
            .layout
            .group_request(&winner.scope, &winner.group, request)?;
        let row = self.load::<GroupRequestRow>(&row_key).await?;
        if let Some((_, row)) = &row {
            let key = &row.request.input.key;
            if !matches!(row.state.as_str(), "prepared" | "abandoned")
                || key.scope != winner.scope
                || key.group != winner.group
                || key.sid != winner.sid
                || &key.tid != tid
                || key.generation.get() != generation
                || &row.request.request_id != request
                || &row.request.request_digest != digest
            {
                return Ok(());
            }
        }
        if winner.generation.get() > generation
            && let Some(entry) = crate::group_terminal::probe_cold_index(
                &self.inner.documents,
                &self.inner.layout,
                &winner.sid,
                tid,
            )
            .await?
            && entry.request_id == request.0
            && entry.request_digest == digest.0
        {
            return Ok(());
        }
        let id = crate::group_admission::strict_round_input_id_parts(
            &winner.scope,
            &winner.group,
            request,
            digest,
        )?;
        self.abandon_strict_id(
            &winner.scope,
            &id,
            &winner.sid,
            tid,
            super::StrictRound {
                request_id: request.0.clone(),
                generation,
            },
        )
        .await?;
        let Some((version, mut row)) = row else {
            return Ok(());
        };
        if row.state == "abandoned" {
            return Ok(());
        }
        row.state = "abandoned".into();
        if !self.save(&row_key, Some(version), &row, &row_key).await? {
            return Err(unknown(&row_key));
        }
        Ok(())
    }
}
