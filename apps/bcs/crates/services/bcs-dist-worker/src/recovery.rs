use crate::runtime::*;
use bcs_dist_model::*;
use bcs_service_api::{
    port::repo::distributed::{common::*, inbox::*, ownership::*, session::*},
    types::dist_runtime::*,
};
use std::{num::NonZeroU32, time::Duration};
use tokio::time::{Instant, timeout};
mod acquisition;
mod cold;
mod flight;
pub(crate) use flight::{ColdState, Retry, RetryReason};
use flight::{Visit, VisitKind};
mod prefilter;
#[cfg(test)]
mod tests;
mod timers;

pub(crate) const COLD_WAKE_CONCURRENCY: usize = 16;

enum RecoveryVisit {
    Visited,
    Deferred,
}

impl WorkerRuntime {
    pub(crate) async fn recover_owned(&self, budget: &mut usize) -> Result<(), RuntimeError> {
        let started = Instant::now();
        self.prune_cold_timers()?;
        let start_cursor = self.state()?.recovery_cursor;
        let initial_budget = *budget;
        let mut deferred = false;
        let mut visited = std::collections::BTreeSet::new();
        let mut failure = None;
        for _ in 0..self.config.max_shards_per_tick {
            if *budget == 0 {
                break;
            }
            let claim = {
                let mut state = self.state()?;
                let priority = if state.recovery_turn && !state.recovery_priority.is_empty() {
                    state.recovery_turn = false;
                    state
                        .recovery_priority
                        .pop_front()
                        .and_then(|s| state.shards.get(&s).cloned())
                } else {
                    state.recovery_turn = true;
                    None
                };
                if let Some(claim) = priority {
                    Some((claim, false))
                } else {
                    let after = state.recovery_cursor;
                    state
                        .shards
                        .iter()
                        .filter(|(s, _)| after.is_none_or(|a| **s > a))
                        .chain(
                            state
                                .shards
                                .iter()
                                .filter(|(s, _)| after.is_some_and(|a| **s <= a)),
                        )
                        .find(|(s, _)| !visited.contains(*s))
                        .map(|(_, claim)| (claim.clone(), true))
                }
            };
            let Some((claim, normal)) = claim else {
                break;
            };
            if !visited.insert(claim.shard) {
                continue;
            }
            match self.recover_page(&claim, budget).await {
                // Keep both cursors so the next round starts with the first
                // shard that could not read a page.
                Ok(RecoveryVisit::Deferred) => {
                    deferred = true;
                    break;
                }
                Ok(RecoveryVisit::Visited) => {}
                Err(error) => {
                    failure.get_or_insert(error);
                }
            }
            if normal {
                self.state()?.recovery_cursor = Some(claim.shard);
            }
        }
        {
            let state = self.state()?;
            tracing::debug!(node=%self.instance.node, elapsed_ms=started.elapsed().as_millis() as u64,
                ?start_cursor, end_cursor=?state.recovery_cursor, selected_shards=visited.len(),
                deferred, acquire_used=initial_budget - *budget, owned_shards=state.shards.len(),
                active_sessions=state.sessions.len(), acquisitions=state.acquisitions.len(),
                active_visits=state.cold.in_progress(), cold_queue=state.cold.queue.len(),
                ready=self.ready_locked(&state), "Worker recovery scan summary");
        }
        failure.map_or(Ok(()), Err)
    }

    async fn recover_page(
        &self,
        claim: &ShardClaim,
        budget: &mut usize,
    ) -> Result<RecoveryVisit, RuntimeError> {
        if self.state()?.draining || *budget == 0 {
            return Ok(RecoveryVisit::Visited);
        }
        let need_page = self
            .state()?
            .scans
            .get(&claim.shard)
            .is_none_or(|s| s.queue.is_empty());
        if need_page {
            if self
                .state()?
                .scans
                .get(&claim.shard)
                .and_then(|s| s.restart_at)
                .is_some_and(|at| at > Instant::now())
            {
                return Ok(RecoveryVisit::Visited);
            }
            let after = self
                .state()?
                .scans
                .get(&claim.shard)
                .and_then(|s| s.next.clone());
            let page = timeout(
                self.config.request_timeout,
                self.inbox.enumerate_pending(
                    claim.shard,
                    PageRequest {
                        after,
                        limit: NonZeroU32::new(self.config.page_size)
                            .ok_or_else(|| err("page_size"))?,
                    },
                ),
            )
            .await
            .map_err(|_| err("store_outcome_unknown"))?;
            let page = match page {
                Err(StoreError::NotApplied { code }) if code == PENDING_SCAN_DEFERRED => {
                    self.observe(crate::observer::WorkerEvent::ScanPermit { granted: false });
                    return Ok(RecoveryVisit::Deferred);
                }
                result => result.map_err(store_error)?,
            };
            self.observe(crate::observer::WorkerEvent::ScanPermit { granted: true });
            self.state()?.scans.insert(
                claim.shard,
                Scan {
                    queue: page.items.into(),
                    restart_at: (page.next.is_none() && self.inbox.supports_sid_wakes())
                        .then(|| Instant::now() + self.config.check_interval),
                    next: page.next,
                },
            );
        }
        let mut failure = None;
        // Names, not Slots, are the unit of scan progress. A full worker still
        // visits later names (including already resident waiters missing a Final).
        for _ in 0..self.config.page_size {
            if *budget == 0 {
                break;
            }
            let sid = {
                let state = self.state()?;
                if !self.ready_locked(&state) || state.shards.get(&claim.shard) != Some(claim) {
                    break;
                }
                state
                    .scans
                    .get(&claim.shard)
                    .and_then(|s| s.queue.front().cloned())
            };
            let Some(sid) = sid else { break };
            let Some(visit) = self.begin_visit(&sid, claim, VisitKind::Scan)? else {
                self.state()?
                    .scans
                    .get_mut(&claim.shard)
                    .and_then(|s| s.queue.pop_front());
                continue;
            };
            let Some(permit) = self.begin_session_scan()? else {
                return Ok(RecoveryVisit::Deferred);
            };
            *budget -= 1;
            self.state()?
                .scans
                .get_mut(&claim.shard)
                .and_then(|s| s.queue.pop_front());
            match self.reconcile_sid(&visit, &permit).await {
                Ok(true) => self.request_space(&visit)?,
                Ok(false) => {}
                Err(error) => {
                    tracing::warn!(sid=%sid.0, shard=claim.shard.0, code=%error.code, "Worker session recovery will retry");
                    failure.get_or_insert(error);
                }
            }
        }
        failure.map_or(Ok(RecoveryVisit::Visited), Err)
    }
    fn retry_later(
        &self,
        visit: &Visit<'_>,
        reason: RetryReason,
        delay: Duration,
    ) -> Result<(), RuntimeError> {
        let mut state = visit.state()?;
        if !state.draining && state.shards.get(&visit.claim.shard) == Some(&visit.claim)
            && (state.retries.contains_key(&visit.sid)
                || state.retries.len() < self.config.max_active_sessions)
        {
            state.retries.insert(visit.sid.clone(), Retry::new(visit.claim.clone(), delay, reason));
            tracing::debug!(?reason, retry_ms=delay.as_millis() as u64, "Worker cold visit deferred");
        }
        Ok(())
    }
    pub(crate) async fn resolve_acquisitions(&self) -> Result<(), RuntimeError> {
        let mut budget = self.config.max_acquires_per_tick;
        self.resolve_acquisition_budget(&mut budget).await
    }
    pub(crate) async fn resolve_acquisition_budget(
        &self,
        budget: &mut usize,
    ) -> Result<(), RuntimeError> {
        let pending = {
            let state = self.state()?;
            let after = state.acquisition_cursor.as_ref();
            let mut due = state
                .acquisitions
                .iter()
                .filter(|(_, a)| a.retry_at <= Instant::now())
                .map(|(sid, a)| (sid.clone(), a.claim.clone()))
                .collect::<std::collections::BTreeMap<_, _>>();
            if self.ready_locked(&state) {
                let now = self.recovery_now();
                due.extend(
                    state
                        .recovery_timers
                        .iter()
                        .filter(|(_, (claim, at))| {
                            *at <= now && state.shards.get(&claim.shard) == Some(claim)
                        })
                        .map(|(sid, (claim, _))| (sid.clone(), claim.clone())),
                );
                due.extend(
                    state
                        .retries
                        .iter()
                        .filter(|(_, retry)| {
                            retry.due <= Instant::now()
                                && state.shards.get(&retry.claim.shard) == Some(&retry.claim)
                        })
                        .map(|(sid, retry)| (sid.clone(), retry.claim.clone())),
                );
            }
            due.iter()
                .filter(|(sid, _)| after.is_none_or(|after| *sid > after))
                .chain(
                    due.iter()
                        .filter(|(sid, _)| after.is_some_and(|after| *sid <= after)),
                )
                .take(*budget)
                .map(|(sid, claim)| (sid.clone(), claim.clone(), state.acquisitions.contains_key(sid)))
                .collect::<Vec<_>>()
        };
        let mut failure = None;
        for (sid, claim, resuming) in pending {
            let kind = if resuming { VisitKind::Retry } else { VisitKind::Scan };
            let Some(visit) = self.begin_visit(&sid, &claim, kind)? else { continue };
            let Some(permit) = self.begin_session_scan()? else {
                break;
            };
            *budget -= 1;
            self.state()?.acquisition_cursor = Some(sid.clone());
            let result = if resuming {
                self.advance_acquisition(&visit, &permit).await
            } else {
                match self.reconcile_sid(&visit, &permit).await {
                    Ok(true) => self.request_space(&visit),
                    other => other.map(|_| ()),
                }
            };
            if let Err(error) = result {
                failure.get_or_insert(error);
            }
        }
        failure.map_or(Ok(()), Err)
    }
}
