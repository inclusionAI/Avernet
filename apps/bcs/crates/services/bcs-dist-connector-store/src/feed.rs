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
//!     `0` means pure tail `COUNT 1` without replay). Large `initial_tail_replay`
//!     values are paginated in bounded chunks (`MAX_READ_CHUNK`). `XREVRANGE`
//!     errors retry per partition without falling back to `0-0` and without
//!     blocking healthy partitions. For `K > 0`, returned tail entries are
//!     deduplicated in memory by `did` (keeping one entry per unique `did`).
//! - `fetched_cursor` (where `XREAD` reads next) is tracked separately from
//!   `handled_cursor` (the last contiguous `StreamId` processed by the engine
//!   via `mark_handled` or skipped as malformed/deduped). Fetched entries sit
//!   in a per-partition `buffered` queue until delivered by `receive` (at most
//!   `MAX_DELIVERY_BATCH` per call), and only delivered entries enter `pending`
//!   (bounded by `MAX_PENDING_TRACKED`). This avoids false cursor freezing on
//!   large `read_batch` or `initial_tail_replay` configs while keeping bounded
//!   memory protection when a real unhandled gap exists.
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
use bcs_store_api::stream::{ReadOptions, StreamBatch, StreamEntry, StreamId, StreamRead};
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

/// Maximum entries fetched in one underlying `XREAD` or `XREVRANGE` chunk.
/// Preserves compatibility with arbitrarily large public `read_batch` and
/// `initial_tail_replay` configurations while avoiding oversized store replies
/// or falsely triggering the `MAX_PENDING_TRACKED` gap protection.
const MAX_READ_CHUNK: NonZeroU32 = match NonZeroU32::new(1_024) {
    Some(chunk) => chunk,
    None => NonZeroU32::MIN,
};

/// Maximum deliveries returned by one `receive()` call so incremental
/// `mark_handled()` drains `pending` well below `MAX_PENDING_TRACKED` even when
/// `read_batch` or `initial_tail_replay` exceeds 4,096.
const MAX_DELIVERY_BATCH: usize = 1_024;

/// Cap on unadvanced per-partition tracking entries when an earlier delivered
/// entry fails permanently. Once reached, `handled_cursor` remains frozen at
/// its last contiguous position without growing memory unboundedly.
const MAX_PENDING_TRACKED: usize = 4_096;

enum TaskOutcome {
    Seeded(Result<Vec<StreamEntry>, PluginError>),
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

struct BufferedEntry {
    id: StreamId,
    /// `None` for malformed or deduplicated entries that can advance
    /// `handled_cursor` as soon as all earlier entries are handled.
    delivery: Option<CommandDelivery>,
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
    /// Fetched entries in ascending stream-ID order awaiting delivery by `receive`.
    buffered: VecDeque<BufferedEntry>,
    /// Entries already delivered by `receive` (plus interleaved skipped IDs)
    /// awaiting `mark_handled`. Bounded by `MAX_PENDING_TRACKED`.
    pending: VecDeque<PendingEntry>,
    handled_frozen: bool,
    in_flight: Option<AbortHandle>,
    backoff: EmptyReadBackoff,
    retry_at: Option<Instant>,
}

impl ActivePartition {
    fn track_pending(&mut self, id: StreamId, handled: bool) {
        if self.handled_frozen {
            return;
        }
        if handled {
            if self.pending.is_empty() {
                self.handled_cursor = Some(id);
                return;
            }
            if let Some(back) = self.pending.back_mut()
                && back.handled
            {
                // Coalesce consecutive skipped/malformed entries into one slot.
                back.id = id;
                return;
            }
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
        if self.pending.is_empty() {
            while let Some(front) = self.buffered.front() {
                if front.delivery.is_some() {
                    break;
                }
                self.handled_cursor = Some(front.id);
                self.buffered.pop_front();
            }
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

/// Fetches the tail window for an unseeded partition acquisition.
/// - `tail_replay == 0`: one `XREVRANGE key + - COUNT 1` (pure tail).
/// - `tail_replay > 0`: paginates backwards in chunks of `MAX_READ_CHUNK` so
///   large configured values never request an oversized single store reply.
async fn seed_partition(
    shared: &Shared,
    key: &str,
    tail_replay: u32,
) -> Result<Vec<StreamEntry>, PluginError> {
    if tail_replay == 0 {
        let page = shared
            .stream
            .range(key, Bound::Unbounded, Bound::Unbounded, NonZeroU32::MIN, true)
            .await?;
        return Ok(page.entries);
    }
    let chunk_cap = MAX_READ_CHUNK.get();
    let mut entries = Vec::with_capacity((tail_replay as usize).min(chunk_cap as usize));
    let mut remaining = tail_replay;
    let mut end = Bound::Unbounded;
    while remaining > 0 {
        let limit = NonZeroU32::new(remaining.min(chunk_cap)).unwrap_or(NonZeroU32::MIN);
        let page = shared
            .stream
            .range(key, Bound::Unbounded, end, limit, true)
            .await?;
        let fetched = page.entries.len();
        let Some(oldest) = page.entries.last().map(|entry| entry.id) else {
            break;
        };
        entries.extend(page.entries);
        remaining = remaining.saturating_sub(fetched as u32);
        if fetched < limit.get() as usize {
            break;
        }
        end = Bound::Excluded(oldest);
    }
    Ok(entries)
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
    /// Per-partition assignment, cursor state, buffered entries, and spawned reader handle.
    partitions: Vec<PartitionState>,
    tx: mpsc::UnboundedSender<TaskEvent>,
    rx: mpsc::UnboundedReceiver<TaskEvent>,
    /// Round-robin start index across partitions in `take`.
    next_partition: usize,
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
            next_partition: 0,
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
    /// partition that has no buffered entries, none in flight, and is not in backoff.
    fn start_tasks(&mut self, deadline: Instant) -> Instant {
        let mut next = deadline;
        let now = Instant::now();
        for (partition, key) in self.keys.iter().enumerate() {
            let slot = &mut self.partitions[partition];
            let generation = slot.generation;
            let Some(active) = slot.active.as_mut() else {
                continue;
            };
            if active.in_flight.is_some() || !active.buffered.is_empty() {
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
                let tail_replay = shared.config.initial_tail_replay;
                tokio::spawn(async move {
                    let result = seed_partition(&shared, &key, tail_replay).await;
                    let _ = tx.send(TaskEvent {
                        partition,
                        generation,
                        outcome: TaskOutcome::Seeded(result),
                    });
                })
            } else {
                let after = active.fetched_cursor;
                let options = ReadOptions {
                    max_entries: shared.config.read_batch.min(MAX_READ_CHUNK),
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

    fn has_buffered(&self) -> bool {
        self.partitions
            .iter()
            .any(|slot| slot.active.as_ref().is_some_and(|a| !a.buffered.is_empty()))
    }

    fn on_task_event(&mut self, event: TaskEvent) -> Option<StoreError> {
        let slot = self.partitions.get_mut(event.partition)?;
        if slot.generation != event.generation {
            return None;
        }
        let active = slot.active.as_mut()?;
        active.in_flight = None;
        match event.outcome {
            TaskOutcome::Seeded(Ok(entries)) => {
                self.on_seeded(event.partition, entries);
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
                    self.accept_read_entries(event.partition, entries);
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

    fn on_seeded(&mut self, partition: usize, entries: Vec<StreamEntry>) {
        let Some(active) = self.partitions[partition].active.as_mut() else {
            return;
        };
        active.seeded = true;
        active.backoff = EmptyReadBackoff::default();
        active.retry_at = None;
        if entries.is_empty() {
            active.fetched_cursor = None;
            active.handled_cursor = None;
            return;
        }
        // `seed_partition` returns entries newest-first.
        let newest_id = entries[0].id;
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
        let mut classified: Vec<BufferedEntry> = Vec::with_capacity(entries.len());
        let mut malformed = 0usize;
        for entry in entries {
            let id = entry.id;
            match decode_entry(partition, backend, consumer, entry) {
                Some(delivery) => {
                    if seen_dids.insert(delivery.did.0.clone()) {
                        classified.push(BufferedEntry {
                            id,
                            delivery: Some(delivery),
                        });
                    } else {
                        classified.push(BufferedEntry { id, delivery: None });
                    }
                }
                None => {
                    malformed += 1;
                    classified.push(BufferedEntry { id, delivery: None });
                }
            }
        }
        // Reverse into ascending stream-ID order for incremental delivery.
        classified.reverse();
        active.buffered.extend(classified);
        active.fetched_cursor = Some(newest_id);
        active.advance_handled();
        if malformed > 0 {
            tracing::warn!(partition, count = malformed, "malformed command entries dropped");
        }
    }

    fn accept_read_entries(&mut self, partition: usize, entries: Vec<StreamEntry>) {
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
            let delivery = decode_entry(partition, backend, consumer, entry);
            if delivery.is_none() {
                malformed += 1;
            }
            active.buffered.push_back(BufferedEntry { id, delivery });
        }
        active.fetched_cursor = last_id;
        active.advance_handled();
        if malformed > 0 {
            tracing::warn!(partition, count = malformed, "malformed command entries dropped");
        }
    }

    fn take(&mut self, max: usize) -> Vec<CommandDelivery> {
        let limit = max.min(MAX_DELIVERY_BATCH);
        let count = self.partitions.len();
        if count == 0 || limit == 0 {
            return Vec::new();
        }
        let mut out = Vec::with_capacity(limit.min(64));
        let mut start = self.next_partition % count;
        while out.len() < limit {
            let mut progressed = false;
            for offset in 0..count {
                if out.len() >= limit {
                    break;
                }
                let partition = (start + offset) % count;
                let Some(active) = self.partitions[partition].active.as_mut() else {
                    continue;
                };
                while let Some(entry) = active.buffered.pop_front() {
                    match entry.delivery {
                        Some(delivery) => {
                            active.track_pending(entry.id, false);
                            out.push(delivery);
                            progressed = true;
                            start = (partition + 1) % count;
                            break;
                        }
                        None => {
                            active.track_pending(entry.id, true);
                            active.advance_handled();
                        }
                    }
                }
            }
            if !progressed {
                break;
            }
        }
        self.next_partition = start;
        out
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
    /// Returns up to `max` hints (bounded per call by `MAX_DELIVERY_BATCH`),
    /// waiting at most `timeout`.
    ///
    /// Long-blocking `XREAD` tasks stay alive across `receive` deadlines while
    /// their partition stays assigned. Dropping this future loses nothing:
    /// buffered deliveries remain per partition and in-flight tasks remain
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
            if self.has_buffered() {
                let batch = self.take(max);
                if !batch.is_empty() {
                    return Ok(batch);
                }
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
                    if let Some(err) = self.on_task_event(event) && !self.has_buffered() {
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
                    buffered: VecDeque::new(),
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
