//! The `CommandFeedPort` provider: pure-read, single-key blocking `XREAD`
//! (`StreamStorePlugin::read`) over owned command-stream partitions, with
//! per-partition in-memory cursors and planned handoff cursor passing.
//!
//! - A Connector reads only the partitions it owns (`assign`), one spawned
//!   single-key blocking `XREAD` task per assigned partition. Before the first
//!   `assign` it reads nothing.
//! - Each assigned partition is bound to its exact `ShardClaim` (partition and
//!   epoch). Calling `assign` with the same `ShardClaim` preserves its
//!   in-memory cursors and in-flight read without rewinding.
//! - When a partition transitions unassigned -> assigned (or changes
//!   `ShardClaim` epoch):
//!   - Planned handoff (`resume_cursor = Some("<major>-<minor>")`): validates
//!     the canonical cursor (guarding against malformed or implausibly-ahead
//!     IDs) and starts `XREAD` directly after that `StreamId`.
//!   - Cold start / failover / invalid seed (`resume_cursor = None`): seeds
//!     via `XREVRANGE key + - COUNT K` (`K = initial_tail_replay`, default 64;
//!     `0` means pure tail `COUNT 1` without replay). `XREVRANGE` errors retry
//!     per partition without falling back to `0-0` and without blocking healthy
//!     partitions. For `K > 0`, returned tail entries are deduplicated in memory
//!     by `did` (keeping one entry per unique `did`).
//! - `fetched_cursor` (where `XREAD` reads next) is tracked separately from
//!   `handled_cursor` (the last contiguous `StreamId` processed by the engine
//!   via `mark_handled` or skipped as malformed/deduped). `handled_cursor`
//!   never advances past an unhandled, buffered, or failed entry.
//! - Revoking a partition via `assign` or dropping the feed immediately aborts
//!   its spawned task via `AbortHandle`, freeing the blocking connection
//!   without waiting for another `receive` call. Stale completions are filtered
//!   by `(partition, generation)`.

use crate::shared::Shared;
use async_trait::async_trait;
use bcs_dist_model::{Did, Instance, PoolId};
use bcs_dist_store::blocking_read::EmptyReadBackoff;
use bcs_dist_store::command::DID_FIELD;
use bcs_dist_store::error::from_read;
use bcs_service_api::port::repo::distributed::common::StoreError;
use bcs_service_api::port::repo::distributed::dispatch::{
    CommandDelivery, CommandFeedPort, PartitionAssignment,
};
use bcs_service_api::port::repo::distributed::ownership::ShardClaim;
use bcs_store_api::StoreError as PluginError;
use bcs_store_api::stream::{ReadOptions, StreamBatch, StreamEntry, StreamId, StreamPage, StreamRead};
use std::collections::{HashSet, VecDeque};
use std::num::NonZeroU32;
use std::ops::Bound;
use std::sync::Arc;
use std::time::Duration;
use tokio::sync::mpsc;
use tokio::task::AbortHandle;
use tokio::time::Instant;

/// Maximum future skew tolerated on a handoff seed cursor's `major` component
/// relative to the local clock (1 hour). Guards against fabricated or corrupt
/// far-future cursors that would wedge `XREAD` indefinitely.
const MAX_SEED_FUTURE_SKEW_MS: u64 = 60 * 60 * 1_000;

/// Cap on unadvanced per-partition tracking entries when an earlier entry fails
/// permanently. Once reached, `handled_cursor` remains frozen at its last
/// contiguous position without growing memory unboundedly.
const MAX_PENDING_TRACKED: usize = 4_096;

enum TaskOutcome {
    Seeded(Result<StreamPage, PluginError>),
    Read {
        elapsed: Duration,
        result: Result<Vec<StreamBatch>, PluginError>,
    },
}

struct TaskEvent {
    partition: usize,
    generation: u64,
    outcome: TaskOutcome,
}

struct PendingEntry {
    id: StreamId,
    handled: bool,
}

struct ActivePartition {
    claim: ShardClaim,
    seeded: bool,
    fetched_cursor: Option<StreamId>,
    handled_cursor: Option<StreamId>,
    pending: VecDeque<PendingEntry>,
    handled_frozen: bool,
    in_flight: Option<AbortHandle>,
    backoff: EmptyReadBackoff,
    retry_at: Option<Instant>,
}

impl ActivePartition {
    fn track(&mut self, id: StreamId, handled: bool) {
        if self.handled_frozen {
            return;
        }
        if self.pending.len() >= MAX_PENDING_TRACKED {
            self.handled_frozen = true;
            self.pending.clear();
            return;
        }
        self.pending.push_back(PendingEntry { id, handled });
    }

    fn advance_handled(&mut self) {
        if self.handled_frozen {
            return;
        }
        while let Some(front) = self.pending.front() {
            if !front.handled {
                break;
            }
            self.handled_cursor = Some(front.id);
            self.pending.pop_front();
        }
    }

    fn abort_in_flight(&mut self) {
        if let Some(handle) = self.in_flight.take() {
            handle.abort();
        }
    }
}

#[derive(Default)]
struct PartitionState {
    active: Option<ActivePartition>,
    generation: u64,
}

/// The `CommandFeedPort` provider: one per Connector process run, opened by
/// `StoreDispatchQueue::notifications`. Used by one task at a time (`&mut`).
pub struct StoreCommandFeed {
    shared: Arc<Shared>,
    pool: PoolId,
    /// `<node>:<incarnation>`: identifies this process run in delivery logs.
    consumer: String,
    /// One stream key per partition, indexed by partition number.
    keys: Vec<String>,
    /// Per-partition assignment, cursor state, and spawned reader handle.
    partitions: Vec<PartitionState>,
    tx: mpsc::UnboundedSender<TaskEvent>,
    rx: mpsc::UnboundedReceiver<TaskEvent>,
    /// Deliveries fetched for an active `(partition, generation)` and not yet
    /// returned by `receive`.
    buffer: VecDeque<(usize, u64, CommandDelivery)>,
}

impl Drop for StoreCommandFeed {
    fn drop(&mut self) {
        for slot in &mut self.partitions {
            if let Some(active) = slot.active.as_mut() {
                active.abort_in_flight();
            }
        }
    }
}

impl StoreCommandFeed {
    /// Validates the instance and builds the partition keys. Sends zero store
    /// commands on open; partitions are read only after `assign`.
    pub(crate) async fn open(
        shared: Arc<Shared>,
        pool: PoolId,
        me: &Instance,
    ) -> Result<Self, StoreError> {
        let consumer = bcs_dist_store::layout::KeyLayout::instance_text(me)?;
        let mut keys = Vec::new();
        for partition in 0..shared.config.streams.partitions() {
            keys.push(shared.layout.command(&pool, partition)?);
        }
        let (tx, rx) = mpsc::unbounded_channel();
        let partitions = (0..keys.len()).map(|_| PartitionState::default()).collect();
        let feed = Self {
            pool,
            consumer,
            partitions,
            tx,
            rx,
            buffer: VecDeque::new(),
            keys,
            shared,
        };
        tracing::info!(
            pool = %feed.pool.0,
            consumer = %feed.consumer,
            partitions = feed.keys.len(),
            initial_tail_replay = feed.shared.config.initial_tail_replay,
            "command feed opening"
        );
        Ok(feed)
    }

    /// Spawns a seed (`XREVRANGE`) or blocking `XREAD` task for every assigned
    /// partition that has none in flight and is not in backoff.
    fn start_tasks(&mut self, deadline: Instant) -> Instant {
        let mut next = deadline;
        let now = Instant::now();
        for (partition, key) in self.keys.iter().enumerate() {
            let slot = &mut self.partitions[partition];
            let generation = slot.generation;
            let Some(active) = slot.active.as_mut() else {
                continue;
            };
            if active.in_flight.is_some() {
                continue;
            }
            if let Some(at) = active.retry_at {
                if at > now {
                    next = next.min(at);
                    continue;
                }
                active.retry_at = None;
            }
            let shared = self.shared.clone();
            let key = key.clone();
            let tx = self.tx.clone();
            let handle = if !active.seeded {
                let limit = NonZeroU32::new(shared.config.initial_tail_replay)
                    .unwrap_or(NonZeroU32::MIN);
                tokio::spawn(async move {
                    let result = shared
                        .stream
                        .range(&key, Bound::Unbounded, Bound::Unbounded, limit, true)
                        .await;
                    let _ = tx.send(TaskEvent {
                        partition,
                        generation,
                        outcome: TaskOutcome::Seeded(result),
                    });
                })
            } else {
                let after = active.fetched_cursor;
                let options = ReadOptions {
                    max_entries: shared.config.read_batch,
                    block: Some(shared.config.read_block),
                };
                tokio::spawn(async move {
                    let started = Instant::now();
                    let read = [StreamRead { key, after }];
                    let result = shared.stream.read(&read, options).await;
                    let _ = tx.send(TaskEvent {
                        partition,
                        generation,
                        outcome: TaskOutcome::Read {
                            elapsed: started.elapsed(),
                            result,
                        },
                    });
                })
            };
            active.in_flight = Some(handle.abort_handle());
        }
        next
    }

    fn has_in_flight(&self) -> bool {
        self.partitions
            .iter()
            .any(|slot| slot.active.as_ref().is_some_and(|a| a.in_flight.is_some()))
    }

    fn on_task_event(&mut self, event: TaskEvent) -> Option<StoreError> {
        let slot = self.partitions.get_mut(event.partition)?;
        if slot.generation != event.generation {
            return None;
        }
        let active = slot.active.as_mut()?;
        active.in_flight = None;
        match event.outcome {
            TaskOutcome::Seeded(Ok(page)) => {
                self.on_seeded(event.partition, event.generation, page);
                None
            }
            TaskOutcome::Seeded(Err(error)) => {
                let store_error = from_read(&error);
                let delay = active
                    .backoff
                    .observe(true, Duration::ZERO, self.shared.config.read_block);
                active.retry_at = delay.map(|d| Instant::now() + d);
                tracing::warn!(
                    partition = event.partition,
                    pool = %self.pool.0,
                    consumer = %self.consumer,
                    scope = %self.shared.layout.namespace_identity(),
                    error = ?store_error,
                    "command feed seed range failed; retrying partition"
                );
                None
            }
            TaskOutcome::Read {
                elapsed,
                result: Ok(batches),
            } => {
                let entries = batches
                    .into_iter()
                    .next()
                    .map(|batch| batch.page.entries)
                    .unwrap_or_default();
                active.retry_at = active
                    .backoff
                    .observe(entries.is_empty(), elapsed, self.shared.config.read_block)
                    .map(|delay| Instant::now() + delay);
                if !entries.is_empty() {
                    self.accept_read_entries(event.partition, event.generation, entries);
                }
                None
            }
            TaskOutcome::Read {
                elapsed,
                result: Err(error),
            } => {
                let store_error = from_read(&error);
                let delay = active
                    .backoff
                    .observe(true, Duration::ZERO, self.shared.config.read_block);
                active.retry_at = delay.map(|d| Instant::now() + d);
                tracing::warn!(
                    partition = event.partition,
                    pool = %self.pool.0,
                    consumer = %self.consumer,
                    scope = %self.shared.layout.namespace_identity(),
                    elapsed_ms = elapsed.as_millis() as u64,
                    error = ?store_error,
                    "command feed read failed"
                );
                Some(store_error)
            }
        }
    }

    fn on_seeded(&mut self, partition: usize, generation: u64, page: StreamPage) {
        let Some(active) = self.partitions[partition].active.as_mut() else {
            return;
        };
        active.seeded = true;
        active.backoff = EmptyReadBackoff::default();
        active.retry_at = None;
        if page.entries.is_empty() {
            active.fetched_cursor = None;
            active.handled_cursor = None;
            return;
        }
        // `range(..., reverse=true)` returns entries newest-first.
        let newest_id = page.entries[0].id;
        if self.shared.config.initial_tail_replay == 0 {
            active.fetched_cursor = Some(newest_id);
            active.handled_cursor = Some(newest_id);
            return;
        }
        // Scan newest-first to keep one entry per unique `did` (the newest ID
        // for each `did`, so advancing `handled_cursor` past an earlier deduped
        // entry never skips an unhandled `did`).
        let backend = &self.shared.config.backend;
        let consumer = &self.consumer;
        let mut seen_dids = HashSet::new();
        let mut classified: Vec<(StreamId, Option<CommandDelivery>)> =
            Vec::with_capacity(page.entries.len());
        let mut malformed = 0usize;
        for entry in page.entries {
            let id = entry.id;
            match decode_entry(partition, backend, consumer, entry) {
                Some(delivery) => {
                    if seen_dids.insert(delivery.did.0.clone()) {
                        classified.push((id, Some(delivery)));
                    } else {
                        classified.push((id, None));
                    }
                }
                None => {
                    malformed += 1;
                    classified.push((id, None));
                }
            }
        }
        // Reverse into ascending stream-ID order for delivery and contiguous tracking.
        classified.reverse();
        for (id, delivery) in classified {
            match delivery {
                Some(delivery) => {
                    active.track(id, false);
                    self.buffer.push_back((partition, generation, delivery));
                }
                None => active.track(id, true),
            }
        }
        active.fetched_cursor = Some(newest_id);
        active.advance_handled();
        if malformed > 0 {
            tracing::warn!(partition, count = malformed, "malformed command entries dropped");
        }
    }

    fn accept_read_entries(
        &mut self,
        partition: usize,
        generation: u64,
        entries: Vec<StreamEntry>,
    ) {
        let Some(active) = self.partitions[partition].active.as_mut() else {
            return;
        };
        let backend = &self.shared.config.backend;
        let consumer = &self.consumer;
        let mut malformed = 0usize;
        let mut last_id = active.fetched_cursor;
        for entry in entries {
            let id = entry.id;
            last_id = Some(id);
            match decode_entry(partition, backend, consumer, entry) {
                Some(delivery) => {
                    active.track(id, false);
                    self.buffer.push_back((partition, generation, delivery));
                }
                None => {
                    malformed += 1;
                    active.track(id, true);
                }
            }
        }
        active.fetched_cursor = last_id;
        active.advance_handled();
        if malformed > 0 {
            tracing::warn!(partition, count = malformed, "malformed command entries dropped");
        }
    }

    fn take(&mut self, max: usize) -> Vec<CommandDelivery> {
        let count = self.buffer.len().min(max);
        self.buffer
            .drain(..count)
            .map(|(_, _, delivery)| delivery)
            .collect()
    }
}

fn decode_entry(
    partition: usize,
    backend: &bcs_dist_model::BackendId,
    consumer: &str,
    entry: StreamEntry,
) -> Option<CommandDelivery> {
    let did = entry
        .fields
        .get(DID_FIELD)
        .and_then(|bytes| std::str::from_utf8(bytes).ok())
        .filter(|did| !did.is_empty())?;
    let hop = bcs_dist_store::codec::decode_hop(&entry.fields).ok()?;
    let origin = entry.fields.get("origin").map(Vec::as_slice)?;
    if !matches!(origin, b"create" | b"retry" | b"compensation") {
        return None;
    }
    Some(CommandDelivery {
        hop,
        compensation: origin == b"compensation",
        redelivered: origin == b"retry",
        did: Did(did.to_owned()),
        backend: backend.clone(),
        consumer_generation: consumer.to_owned(),
        opaque: format!("p{partition}:{}-{}", entry.id.major, entry.id.minor),
    })
}

fn format_stream_id(id: StreamId) -> String {
    format!("{}-{}", id.major, id.minor)
}

fn parse_canonical_u64(part: &str) -> Option<u64> {
    if part.is_empty() || !part.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    if part.len() > 1 && part.starts_with('0') {
        return None;
    }
    part.parse().ok()
}

/// Parses a canonical `<u64>-<u64>` stream ID, rejecting `0-0`, saturated IDs,
/// and `major` values implausibly ahead of `now_ms`.
fn parse_seed_cursor(raw: &str, now_ms: i64) -> Option<StreamId> {
    let (major_str, minor_str) = raw.split_once('-')?;
    let major = parse_canonical_u64(major_str)?;
    let minor = parse_canonical_u64(minor_str)?;
    if (major == 0 && minor == 0) || major == u64::MAX || minor == u64::MAX {
        return None;
    }
    let max_major = u64::try_from(now_ms.max(0))
        .unwrap_or(0)
        .saturating_add(MAX_SEED_FUTURE_SKEW_MS);
    if major > max_major {
        return None;
    }
    Some(StreamId { major, minor })
}

/// Reverses the `opaque` of a delivery: `p3:1794370950123-0` ->
/// `(3, StreamId { major: 1794370950123, minor: 0 })`.
fn parse_opaque(opaque: &str) -> Option<(usize, StreamId)> {
    let (partition, id) = opaque.strip_prefix('p')?.split_once(':')?;
    let (major, minor) = id.split_once('-')?;
    Some((
        partition.parse().ok()?,
        StreamId {
            major: parse_canonical_u64(major)?,
            minor: parse_canonical_u64(minor)?,
        },
    ))
}

#[async_trait]
impl CommandFeedPort for StoreCommandFeed {
    /// Returns up to `max` hints, waiting at most `timeout`.
    ///
    /// Long-blocking `XREAD` tasks stay alive across `receive` deadlines while
    /// their partition stays assigned. Dropping this future loses nothing:
    /// buffered deliveries remain in `buffer` and in-flight tasks remain
    /// tracked until `assign` revokes them or the feed is dropped.
    async fn receive(
        &mut self,
        max: NonZeroU32,
        timeout: Duration,
    ) -> Result<Vec<CommandDelivery>, StoreError> {
        let max = max.get() as usize;
        let deadline = Instant::now() + timeout;
        loop {
            let mut read_error = None;
            while let Ok(event) = self.rx.try_recv() {
                if let Some(err) = self.on_task_event(event) {
                    read_error = Some(err);
                }
            }
            if !self.buffer.is_empty() {
                return Ok(self.take(max));
            }
            if let Some(err) = read_error {
                return Err(err);
            }
            if Instant::now() >= deadline {
                return Ok(Vec::new());
            }
            let next = self.start_tasks(deadline);
            if !self.has_in_flight() {
                tokio::time::sleep_until(next).await;
                continue;
            }
            match tokio::time::timeout_at(next, self.rx.recv()).await {
                Ok(Some(event)) => {
                    if let Some(err) = self.on_task_event(event) && self.buffer.is_empty() {
                        return Err(err);
                    }
                }
                Ok(None) => return Ok(Vec::new()),
                Err(_) => continue,
            }
        }
    }

    fn assign(&mut self, assignments: &[PartitionAssignment]) {
        let mut desired: Vec<Option<&PartitionAssignment>> = vec![None; self.keys.len()];
        for assignment in assignments {
            let partition = assignment.partition() as usize;
            if partition < self.keys.len() {
                desired[partition] = Some(assignment);
            }
        }
        let now_ms = self.shared.clock.now().0;
        for (partition, want) in desired.into_iter().enumerate() {
            let slot = &mut self.partitions[partition];
            if let (Some(req), Some(cur)) = (want, slot.active.as_ref())
                && cur.claim == req.claim
            {
                continue;
            }
            if let Some(mut old) = slot.active.take() {
                old.abort_in_flight();
            }
            slot.generation = slot.generation.wrapping_add(1);
            self.buffer.retain(|(part, _, _)| *part != partition);
            if let Some(req) = want {
                let seed = match req.resume_cursor.as_deref() {
                    Some(raw) => match parse_seed_cursor(raw, now_ms) {
                        Some(id) => Some(id),
                        None => {
                            tracing::warn!(
                                partition,
                                pool = %self.pool.0,
                                epoch = req.claim.owner.epoch.0,
                                cursor = raw,
                                "invalid or implausibly-ahead handoff seed cursor ignored; seeding from tail"
                            );
                            None
                        }
                    },
                    None => None,
                };
                slot.active = Some(ActivePartition {
                    claim: req.claim.clone(),
                    seeded: seed.is_some(),
                    fetched_cursor: seed,
                    handled_cursor: seed,
                    pending: VecDeque::new(),
                    handled_frozen: false,
                    in_flight: None,
                    backoff: EmptyReadBackoff::default(),
                    retry_at: None,
                });
            }
        }
    }

    fn mark_handled(&mut self, delivery: &CommandDelivery) -> Option<(ShardClaim, String)> {
        let (partition, id) = parse_opaque(&delivery.opaque)?;
        let active = self.partitions.get_mut(partition)?.active.as_mut()?;
        if !active.handled_frozen {
            if let Some(entry) = active.pending.iter_mut().find(|entry| entry.id == id) {
                entry.handled = true;
            }
            active.advance_handled();
        }
        active
            .handled_cursor
            .map(|cursor| (active.claim.clone(), format_stream_id(cursor)))
    }

    fn handled_cursor(&self, partition: u32) -> Option<(ShardClaim, String)> {
        let active = self.partitions.get(partition as usize)?.active.as_ref()?;
        active
            .handled_cursor
            .map(|cursor| (active.claim.clone(), format_stream_id(cursor)))
    }
}
