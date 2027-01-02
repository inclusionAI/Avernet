//! In-process cache for deserialized BCS run snapshots.
//!
//! `get_run_snapshot` reads the large, immutable `bcs_state_machine_definition_snapshots`
//! row (definition + execution plan + resolved participant bindings) and fully
//! deserializes it every time the state machine advances a node, renders a view,
//! recovers, reruns or emits a terminal IM. `save_run_snapshot` writes that row
//! exactly once with `ON CONFLICT DO NOTHING`, so within a Run's lifetime the
//! payload never changes: re-reading and re-parsing it on every step is pure
//! overhead. This cache stores the already-deserialized `StateMachineRunSnapshot`
//! for the current Run so only the first lookup hits the database.
//!
//! Correctness: snapshots are immutable, so a cached `Some` value can never go
//! stale. Only positive (`Some`) results are cached — a missing snapshot is not
//! cached because the row may be written later (e.g. when `create_rerun` copies
//! the source snapshot into the child run id), and error/parse-failure paths are
//! never cached. Memory is bounded by a small least-recently-accessed window
//! over the active hot set (see `RUN_SNAPSHOT_CACHE_CAPACITY`): stale or simply
//! less-active Runs age out by recency without any explicit
//! invalidation hook, and multiple store instances each keep their own cache and
//! stay consistent for the same reason. There is intentionally no TTL: an
//! immutable positive value is always correct to retain, and the LRU window is
//! the sole memory bound that must hold.

use std::{collections::HashMap, sync::Mutex};

use bcs_service_api::port::repo::StateMachineRunSnapshot;

/// Upper bound on the number of Runs whose deserialized snapshot stays cached.
///
/// The snapshot payload is immutable once written, so the cache stays correct
/// for every retained Run; this cap is a small LRU window over the hot set
/// rather than a large per-run buffer. Hot Runs (re-read every step) dominate
/// the lookup this cache targets, so a modest window keeps them resident while
/// bounding the worst-case footprint well below the GB-scale of an unbounded
/// count: a single deserialized snapshot carries the state-machine definition
/// plus an optional multi-megabyte execution plan, so `CAP * max_snapshot`
/// stays a controlled, predictable budget. Terminal or abandoned Runs drop
/// out by recency once enough newer Runs arrive.
const RUN_SNAPSHOT_CACHE_CAPACITY: usize = 32;

#[derive(Clone)]
struct CachedRunSnapshot {
    snapshot: StateMachineRunSnapshot,
    last_access: u64,
}

/// Bounded, least-recently-accessed cache for `StateMachineRunSnapshot`, keyed
/// by run id (the `env` dimension lives on the owning store, so it is
/// implicit). `last_access` is a process-monotonic counter incremented on
/// every `get`/`insert`, which is cheaper and sufficient for LRU than a clock.
#[derive(Default)]
pub(super) struct RunSnapshotCache {
    entries: HashMap<String, CachedRunSnapshot>,
    monotonic: u64,
}

impl RunSnapshotCache {
    /// Returns a cached snapshot if present, bumping its access time for LRU
    /// eviction. Only positive results are kept (missing/error reads are never
    /// inserted by the caller), so a missing row is never cached and stays
    /// visible to the uncached recovery path.
    pub(super) fn get(&mut self, run_id: &str) -> Option<StateMachineRunSnapshot> {
        let entry = self.entries.get_mut(run_id)?;
        self.monotonic = self.monotonic.wrapping_add(1);
        entry.last_access = self.monotonic;
        Some(entry.snapshot.clone())
    }

    /// Caches a freshly loaded positive snapshot, evicting the
    /// least-recently-accessed entries first while the cache is at capacity.
    /// Missing/error results are deliberately not cached by the caller.
    pub(super) fn insert(&mut self, run_id: String, snapshot: StateMachineRunSnapshot) {
        self.evict_to_capacity();
        self.monotonic = self.monotonic.wrapping_add(1);
        self.entries.insert(
            run_id,
            CachedRunSnapshot { snapshot, last_access: self.monotonic },
        );
    }

    /// Drops least-recently-accessed entries until the cache is below capacity.
    /// Run on every insert so the bound is enforced continuously, not only once
    /// the cache far exceeds the cap; under-cap inserts are a single cheap
    /// comparison.
    fn evict_to_capacity(&mut self) {
        while self.entries.len() >= RUN_SNAPSHOT_CACHE_CAPACITY {
            let Some(lru_key) = self
                .entries
                .iter()
                .min_by_key(|(_, entry)| entry.last_access)
                .map(|(key, _)| key.clone())
            else {
                break;
            };
            self.entries.remove(&lru_key);
        }
    }
}

/// Shared wrapper so `MySqlCollaborationStore` (shared across `Arc`) sees a
/// single cache. Held behind a `std::sync::Mutex` because cache operations are
/// pure and never await, so a blocking guard is cheaper than a tokio lock.
#[derive(Default)]
pub(super) struct SharedRunSnapshotCache(Mutex<RunSnapshotCache>);

impl SharedRunSnapshotCache {
    pub(super) fn new() -> Self {
        Self::default()
    }

    pub(super) fn get(&self, run_id: &str) -> Option<StateMachineRunSnapshot> {
        self.locked().get(run_id)
    }

    pub(super) fn insert(&self, run_id: String, snapshot: StateMachineRunSnapshot) {
        self.locked().insert(run_id, snapshot)
    }

    /// Acquire the lock, recovering the inner data even if a prior lock holder
    /// panicked, so a single failure does not poison every subsequent snapshot
    /// read.
    fn locked(&self) -> std::sync::MutexGuard<'_, RunSnapshotCache> {
        self.0.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
    }
}
