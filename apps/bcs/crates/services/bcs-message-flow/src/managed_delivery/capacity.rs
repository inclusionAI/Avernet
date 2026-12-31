//! Re-admission of never-attempted private results. The scan is advisory.
//! Only the repository promotion transaction can grant a queued slot.
use super::*;
use bcs_domain::message_delivery::DeliveryWaitReason;
use bcs_service_api::ManagedDeliveryPreparationService;
use futures::{stream, StreamExt};
use std::time::{Duration, Instant};

const PAGE: usize = 32;
const CHECKS: usize = 4;

fn now() -> i64 { chrono::Utc::now().timestamp_millis() }

#[derive(Default)]
struct ScanOutcome {
    deferred: Vec<(PersistedMessageDelivery, bool)>,
    failures: Vec<ScanFailure>,
}

struct ScanFailure {
    bot_id: String,
    delivery_id: String,
    error: ManagedDeliveryError,
}

impl ManagedMessageDelivery {
    pub(super) async fn check_capacity(
        &self,
        preparation: &dyn ManagedDeliveryPreparationService,
        timeout: Duration,
    ) -> Result<usize, ManagedDeliveryError> {
        let start = Instant::now();
        let batch = self.repo.waiting_capacity(now(), PAGE).await;
        self.observe_operation("capacity_batch", start.elapsed().as_secs_f64(),
            batch.as_ref().map_or(0, Vec::len), batch.is_ok());
        let candidates = batch?;
        let scanned = candidates.len();
        if scanned == 0 { return Ok(0); }

        // Never hold a policy or writer lock during authorization. The version
        // and capacity are checked again after the reads, inside promotion.
        let policy = match &self.policy {
            Some(live) => live.snapshot.read().await.clone(),
            None => self.repo.load_policy().await?,
        };
        // All lane heads for one Bot share one count snapshot. Spend each
        // observed free slot only once, in scan order. A slow Bot must not
        // prevent other Bots in the page from committing their promotions.
        // Preserve the first due head of each Bot. A lexical sort would let
        // slow Bots consume every page deadline ahead of older, untried Bots.
        let mut bots = Vec::<Vec<WaitingCapacityCandidate>>::new();
        let mut positions = BTreeMap::new();
        for candidate in candidates {
            let index = positions.entry(candidate.delivery.target_bot_id.clone()).or_insert_with(|| {
                bots.push(Vec::new());
                bots.len() - 1
            });
            bots[*index].push(candidate);
        }
        let parallelism = CHECKS / bots.len().min(CHECKS);
        let deadline = tokio::time::Instant::now() + timeout;
        let work = stream::iter(bots).map(|rows| {
            let limit = policy.policy.bot(&rows[0].delivery.target_bot_id).max_queued;
            self.check_bot(rows, limit, policy.version,
                preparation, deadline, parallelism)
        }).buffer_unordered(CHECKS);
        futures::pin_mut!(work);
        let mut page = ScanOutcome::default();
        while let Some(batch) = work.next().await {
            page.deferred.extend(batch.deferred);
            page.failures.extend(batch.failures);
        }
        if let Some(live) = &self.policy {
            if live.snapshot.read().await.version != policy.version {
                page.deferred.retain(|(_, unavailable)| *unavailable);
            }
        }
        // Preserve the write error's precedence. Report every lane failure
        // that the caller won't see, including multiple failures on one Bot.
        let mut failures = page.failures.into_iter();
        let result = match self.defer_capacity(page.deferred).await {
            Err(error) => Err(error),
            Ok(()) => failures.next().map_or(Ok(scanned), |failure| Err(failure.error)),
        };
        for ScanFailure { bot_id, delivery_id, error } in failures {
            tracing::warn!(%bot_id, %delivery_id, %error, "additional RunResult capacity check failed");
        }
        result
    }

    async fn check_bot(
        &self,
        candidates: Vec<WaitingCapacityCandidate>,
        limit: u32,
        version: u64,
        preparation: &dyn ManagedDeliveryPreparationService,
        deadline: tokio::time::Instant,
        parallelism: usize,
    ) -> ScanOutcome {
        let mut free = u64::from(limit).saturating_sub(candidates[0].queued) as usize;
        let mut rows = candidates.into_iter().map(|c| c.delivery);
        let mut outcome = ScanOutcome::default();
        while free > 0 && rows.len() > 0 {
            let checks = stream::iter(rows.by_ref().take(free)).map(|row| async move {
                // A page shares one authorization budget. Leave unprobed
                // heads due, so a stalled dependency cannot take 32 timeouts.
                if tokio::time::Instant::now() >= deadline { return (row, None); }
                let allowed = tokio::time::timeout_at(deadline, preparation.authorize_capacity(&row)).await;
                (row, Some(allowed))
            // Each probed lane already has a distinct slot in this round.
            // A slow authorization cannot hold up a successful peer.
            }).buffer_unordered(parallelism);
            futures::pin_mut!(checks);
            while let Some((row, allowed)) = checks.next().await {
                let Some(allowed) = allowed else { continue; };
                let at = now();
                let expired = row.expire_at_ms.is_some_and(|t| t <= at);
                let terminal = expired || matches!(allowed, Ok(Ok(false)));
                let result = if terminal {
                    self.apply(DeliveryTransitionCommand {
                        delivery_id: row.delivery_id.clone(), expected_state_version: row.state.state_version,
                        event: if expired { Event::QueueExpired } else { Event::PreparationFailed },
                        now_ms: at, request_id: None, actor_id: None, reply: None,
                        transport_context_json: None, deadline_at_ms: None,
                    }).await.map(|_| true)
                } else if matches!(allowed, Ok(Ok(true))) {
                    self.promote(&row, version, limit).await
                } else {
                    tracing::warn!(delivery_id = %row.delivery_id, "RunResult authorization unavailable");
                    outcome.deferred.push((row, true));
                    continue;
                };
                match result {
                    Ok(true) if !terminal => free -= 1,
                    Ok(true) => {}
                    Ok(false) => outcome.deferred.push((row, false)),
                    Err(ManagedDeliveryError::Conflict | ManagedDeliveryError::NotFound
                        | ManagedDeliveryError::Repository(MessageDeliveryRepoError::Conflict)
                        | ManagedDeliveryError::Lifecycle(bcs_service_api::core::message_delivery::DeliveryLifecycleError::StaleVersion { .. })) => {
                        if let Some(hook) = &self.instrumentation { hook.event("capacity_conflict", &row); }
                    }
                    Err(error) => outcome.failures.push(ScanFailure {
                        bot_id: row.target_bot_id, delivery_id: row.delivery_id, error,
                    }),
                }
            }
        }
        outcome.deferred.extend(rows.map(|row| (row, false)));
        outcome
    }

    async fn promote(
        &self,
        original: &PersistedMessageDelivery,
        version: u64,
        limit: u32,
    ) -> Result<bool, ManagedDeliveryError> {
        let guards = self.mutations.acquire([original.target_bot_id.clone()]).await;
        let policy = match &self.policy {
            Some(live) => Some(live.snapshot.read().await),
            None => None,
        };
        if policy.as_ref().is_some_and(|p| p.version != version) {
            return Err(ManagedDeliveryError::Conflict);
        }
        let mut row = original.clone();
        let expected = row.state.state_version;
        row.state = MessageDeliveryCore.transition(row.state, expected, Event::CapacityAvailable)?.state;
        row.updated_at_ms = now();
        row.available_at_ms = row.updated_at_ms;
        row.last_error_code = None;
        row.wait_reason = None;
        let change = DeliveryCompareAndSet { delivery: row.clone(), expected_state_version: expected };
        let repo = self.repo.clone();
        let result = persist_with_guards(guards, async move {
            repo.promote_waiting(change, version, limit).await
        }).await;
        match result {
            Ok((false, _)) => return Ok(false),
            Ok((true, _guards)) => {
                if let Some(hook) = &self.instrumentation { hook.event("capacity_promoted", &row); }
                let _ = self.changes.send(vec![row]);
            }
            Err(error) if crate::storage_retry::managed_storage(&error) => {
                // COMMIT may have succeeded. Reconcile by both identities. A
                // later scheduler may already have sent or settled this row.
                let rows = self.repo.lookup(DeliveryLookup::Message(row.source_message_id.clone())).await?;
                let [current] = rows.as_slice() else { return Err(error); };
                if current.delivery_id != row.delivery_id || current.run_id != row.run_id
                    || current.source_message_id != row.source_message_id || current.env != row.env
                    || current.session_id != row.session_id || current.group_id != row.group_id
                    || current.source_session_seq != row.source_session_seq || current.target_bot_id != row.target_bot_id
                    || current.state.kind != DeliveryType::Send || current.state.state_version < row.state.state_version
                    || current.state.status == Status::WaitingCapacity
                {
                    return Err(error);
                }
                tracing::warn!(delivery_id = %row.delivery_id, status = ?current.state.status,
                    "reconciled RunResult after ambiguous capacity commit");
            }
            Err(error) => return Err(error),
        }
        Ok(true)
    }

    pub(super) async fn defer_capacity(
        &self,
        rows: Vec<(PersistedMessageDelivery, bool)>,
    ) -> Result<(), ManagedDeliveryError> {
        if rows.is_empty() { return Ok(()); }
        let guards = self.mutations.acquire(rows.iter().map(|(row, _)| row.target_bot_id.clone())).await;
        let mut changes = Vec::with_capacity(rows.len());
        let at = now();
        for (mut row, unavailable) in rows {
            let expected = row.state.state_version;
            row.state.state_version = expected.checked_add(1).ok_or(ManagedDeliveryError::Conflict)?;
            let delay = (row.available_at_ms.saturating_sub(row.updated_at_ms)).saturating_mul(2).clamp(500, 5000);
            row.updated_at_ms = at;
            row.available_at_ms = at.saturating_add(delay);
            row.wait_reason = Some(if unavailable { DeliveryWaitReason::RetryBackoff } else { DeliveryWaitReason::BotCapacity });
            row.last_error_code = unavailable.then(|| "run_result_check_unavailable".into());
            changes.push(DeliveryCompareAndSet { expected_state_version: expected, delivery: row });
        }
        let repo = self.repo.clone();
        // Only scan hints are independent. A queued preparation retry is a
        // normal lifecycle CAS, with the usual all-or-nothing guarantees.
        if changes.iter().all(|c| c.delivery.state.status == Status::WaitingCapacity) {
            persist_with_guards(guards, async move { repo.defer_waiting(changes).await }).await?;
            return Ok(());
        }
        match persist_with_guards(guards, async move { repo.commit_transition(changes, None).await }).await {
            Ok(_) | Err(ManagedDeliveryError::Repository(MessageDeliveryRepoError::Conflict)) => Ok(()),
            Err(error) => Err(error),
        }
    }
}
