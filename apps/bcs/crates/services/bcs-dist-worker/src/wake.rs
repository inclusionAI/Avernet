//! Disposable shard wake signals. The committed Inbox position, not this cursor,
//! is authoritative. Readers never hold the Session feed lock while blocking.
use crate::runtime::{WorkerRuntime, err};
use bcs_dist_model::{ShardId, Sid};
use bcs_service_api::{
    port::repo::distributed::{inbox::*, ownership::ShardClaim},
    types::dist_runtime::RuntimeError,
};
use std::{
    collections::{BTreeMap, BTreeSet, VecDeque},
    sync::Arc,
    time::Duration,
};
use tokio::{
    sync::watch,
    task::{AbortHandle, JoinSet},
    time::{Instant, sleep, timeout},
};

#[derive(Default)]
pub(crate) struct Signals {
    queue: VecDeque<(ShardId, Sid, Instant)>,
    pending: BTreeSet<Sid>,
}
impl Signals {
    fn insert(&mut self, shard: ShardId, sid: Sid, limit: usize) -> bool {
        if self.queue.len() == limit {
            tracing::debug!(reason="mailbox_full", "Worker wake deferred to discovery");
            return false;
        }
        if !self.pending.insert(sid.clone()) {
            tracing::debug!(reason="mailbox", "Worker wake merged");
            return false;
        }
        self.queue.push_back((shard, sid, Instant::now()));
        true
    }
    fn take(&mut self, limit: usize) -> Vec<(ShardId, Sid, Instant)> {
        let rows: Vec<_> = self.queue.drain(..limit.min(self.queue.len())).collect();
        for (_, sid, _) in &rows {
            self.pending.remove(sid);
        }
        rows
    }
}
impl WorkerRuntime {
    pub(crate) fn signal_sid(&self, shard: ShardId, sid: Sid) -> Result<(), RuntimeError> {
        if sid.shard() != Ok(shard) || !self.inbox.supports_sid_wakes() {
            return Ok(());
        }
        let mut queue = self
            .signals
            .lock()
            .map_err(|_| err("wake_queue_poisoned"))?;
        if queue.insert(
            shard,
            sid,
            self.config.max_active_sessions.saturating_mul(2),
        ) {
            self.processor_notify.notify_one();
        }
        Ok(())
    }
    pub(crate) fn take_signals(&self, limit: usize) -> Result<Vec<(ShardId, Sid, Instant)>, RuntimeError> {
        let mut queue = self
            .signals
            .lock()
            .map_err(|_| err("wake_queue_poisoned"))?;
        let result = queue.take(limit);
        if !queue.queue.is_empty() {
            self.processor_notify.notify_one();
        }
        Ok(result)
    }
    pub(crate) async fn read_sid(
        &self,
        owner: &bcs_service_api::port::repo::distributed::common::SessionOwnership,
        limits: ReadLimits,
    ) -> Result<FeedBatch, RuntimeError> {
        {
            let state = self.state()?;
            if !self.ready_locked(&state)
                || !state
                    .shards
                    .get(&owner.shard)
                    .is_some_and(|claim| claim.owner == owner.owner)
                || !state
                    .sessions
                    .get(&owner.sid)
                    .is_some_and(|session| session.acquired.ownership == *owner)
            {
                return Err(err("worker_not_ready"));
            }
        }
        let feed = self.feed(owner.shard).await?;
        self.bounded(async {
            feed.lock()
                .await
                .as_mut()
                .ok_or_else(crate::runtime::reader_rebuilding)?
                .next_for(&owner.sid, limits)
                .await
        })
        .await
    }
    pub(crate) async fn listen_shards(
        self: &Arc<Self>,
        mut stop: watch::Receiver<bool>,
    ) -> Result<(), RuntimeError> {
        let mut jobs = JoinSet::new();
        let mut readers: BTreeMap<ShardId, (ShardClaim, AbortHandle)> = BTreeMap::new();
        let mut reconcile = tokio::time::interval(self.config.check_interval);
        reconcile.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
        loop {
            if *stop.borrow() {
                return Ok(());
            }
            tokio::select! {
                changed = stop.changed() => if changed.is_err() || *stop.borrow() { return Ok(()); },
                joined = jobs.join_next(), if !jobs.is_empty() => {
                    if let Some(Err(e)) = joined && !e.is_cancelled() { return Err(err("wake_reader_failed")); }
                },
                _ = reconcile.tick() => {
                    let owned = { let state = self.state()?; if self.ready_locked(&state) { state.shards.clone() } else { BTreeMap::new() } };
                    readers.retain(|shard, (claim, handle)| {
                        let keep = owned.get(shard) == Some(claim) && !handle.is_finished();
                        if !keep { handle.abort(); }
                        keep
                    });
                    for (shard, claim) in owned {
                        readers.entry(shard).or_insert_with(|| {
                            let runtime = self.clone(); let owned = claim.clone();
                            (claim, jobs.spawn(async move { runtime.listen_one(owned).await }))
                        });
                    }
                }
            }
        }
    }
    async fn listen_one(&self, claim: ShardClaim) {
        let mut cursor = None;
        let (wait, deadline) = self.config.wake_limits();
        let mut delay = Duration::ZERO;
        loop {
            let started = Instant::now();
            let page = timeout(deadline, self.inbox.read_wakes(claim.shard, cursor, wait))
                .await
                .map_err(|_| err("wake_read_timeout"))
                .and_then(|page| page.map_err(crate::runtime::store_error));
            if !self
                .state()
                .is_ok_and(|s| self.ready_locked(&s) && s.shards.get(&claim.shard) == Some(&claim))
            {
                break;
            }
            match page {
                Ok(page) => {
                    let advanced = page.through != cursor || !page.sids.is_empty();
                    cursor = page.through;
                    for sid in page.sids {
                        if self.signal_sid(claim.shard, sid).is_err() {
                            return;
                        }
                    }
                    if advanced || started.elapsed() >= wait {
                        delay = Duration::ZERO;
                    } else {
                        delay = (delay * 2).clamp(Duration::from_millis(100), Duration::from_secs(1));
                        sleep(delay).await;
                    }
                }
                Err(error) => {
                    tracing::warn!(shard=claim.shard.0, code=%error.code, "wake read failed; durable reconciliation remains active");
                    sleep(self.config.check_interval).await;
                }
            }
        }
    }
}
