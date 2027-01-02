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
//! never cached. Memory is bounded by a capacity cap (approximate LRU by last
//! access) plus a TTL, so terminal or abandoned Runs age out without any
//! explicit invalidation hook; multiple store instances each keep their own
//! cache and stay consistent for the same reason.

use std::{
    collections::HashMap,
    sync::Mutex,
    time::{Duration, Instant},
};

use bcs_service_api::port::repo::StateMachineRunSnapshot;

/// Upper bound on the number of recently-active Runs whose deserialized
/// snapshot is retained in memory. Active Runs dominate cache hits; this caps
/// the worst-case memory footprint for long-lived/idle stores.
const RUN_SNAPSHOT_CACHE_CAPACITY: usize = 256;

/// Upper bound on how long an idle snapshot stays cached. Completed Runs stop
/// being read, so their entries decay via TTL/access recency without an
/// explicit terminal-invalidation hook.
const RUN_SNAPSHOT_CACHE_TTL: Duration = Duration::from_secs(30 * 60);

#[derive(Clone)]
struct CachedRunSnapshot {
    snapshot: StateMachineRunSnapshot,
    last_access: Instant,
}

/// Bounded, TTL-guarded positive cache for `StateMachineRunSnapshot` keyed by
/// run id (the `env` dimension lives on the owning store, so it is implicit).
#[derive(Default)]
pub(super) struct RunSnapshotCache {
    entries: HashMap<String, CachedRunSnapshot>,
}

impl RunSnapshotCache {
    /// Returns a cached snapshot if present and not stale; bumps last-access
    /// for approximated LRU eviction.
    pub(super) fn get(&mut self, run_id: &str, now: Instant) -> Option<StateMachineRunSnapshot> {
        let entry = self.entries.get_mut(run_id)?;
        if now.duration_since(entry.last_access) > RUN_SNAPSHOT_CACHE_TTL {
            self.entries.remove(run_id);
            return None;
        }
        entry.last_access = now;
        Some(entry.snapshot.clone())
    }

    /// Caches a freshly loaded positive snapshot, evicting if over capacity.
    /// Missing/error results are deliberately not cached by the caller.
    pub(super) fn insert(&mut self, run_id: String, snapshot: StateMachineRunSnapshot, now: Instant) {
        if self.entries.len() >= RUN_SNAPSHOT_CACHE_CAPACITY {
            self.evict(now);
        }
        self.entries.insert(
            run_id,
            CachedRunSnapshot { snapshot, last_access: now },
        );
    }

    fn evict(&mut self, now: Instant) {
        // Drop TTL-expired entries first; if still at/over the cap, evict the
        // least-recently-accessed entry until there is room for one more insert.
        self.entries
            .retain(|_, entry| now.duration_since(entry.last_access) <= RUN_SNAPSHOT_CACHE_TTL);
        while self.entries.len() >= RUN_SNAPSHOT_CACHE_CAPACITY {
            let lru_key = self
                .entries
                .iter()
                .min_by_key(|(_, entry)| entry.last_access)
                .map(|(key, _)| key.clone());
            match lru_key {
                Some(key) => {
                    self.entries.remove(&key);
                }
                None => break,
            }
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
        // Recover the inner data even if a prior lock holder panicked, so a
        // single failure does not poison every subsequent snapshot read.
        let mut cache = self.0.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        cache.get(run_id, Instant::now())
    }

    pub(super) fn insert(&self, run_id: String, snapshot: StateMachineRunSnapshot) {
        let mut cache = self.0.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        cache.insert(run_id, snapshot, Instant::now());
    }
}

