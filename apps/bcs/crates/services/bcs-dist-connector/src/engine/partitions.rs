//! Partition ownership: which command partitions this process owns, and
//! handing them over on drain.
//!
//! Every command partition of the pool has one owner record
//! (`bcn:v1:<c>:<ns>:<pool>:p<nnnn>:owner`, through `ShardLeasePort`; a
//! partition is a `ShardId`, its owner epoch a `WorkerEpoch`). The owner reads
//! the partition's hints and runs its calls; its claims carry the owner
//! record's claim as proof, which lets it take a call over from any other
//! holder (see `StoreDispatchQueue`).
//!
//! - **Ownership round** (`own_partitions`, every `ownership_interval`):
//!   for each partition, a record naming this process is kept; a partition
//!   with no owner, or whose owner is `Dead`, is claimed by the best
//!   HRW-ranked live Connector (others wait `rank x candidate_backoff`). A
//!   live owner is never displaced; `Unknown` is not `Dead`.
//!   The partitions are visited concurrently (bounded by
//!   `ownership_concurrency`), from one member list and one liveness lookup
//!   per owner.
//! - **Recovery**: a partition this process just acquired is recovered at
//!   once: the calls its held index lists are claimed, instead of waiting for
//!   the Worker to re-post their hints.
//! - **Outgoing handoff** (`hand_off`, on drain, after every call stopped):
//!   each owned partition is offered to the best HRW-ranked live,
//!   non-draining peer over its control endpoint; the peer commits the
//!   transfer into the owner record. A refusal moves on to the next peer.
//!   The partitions are offered concurrently (bounded), from one member list.
//! - **Incoming handoff** (`accept`): the peer side of that offer.
//!
//! The Worker's `source_done` is not used: the source stops every call before
//! it offers a partition and retires right after, which makes it `Dead`; the
//! new owner clears the handoff mark on its next round.

use super::{ConnectorEngine, Inner, failed, lock};
use crate::config::Backoff;
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::common::PageRequest;
use bcs_service_api::port::repo::distributed::dispatch::PartitionAssignment;
use bcs_service_api::port::repo::distributed::ownership::{
    ClaimShard, HandoffOutcome, HandoffRequest, LeaseClaim, Liveness, MemberRecord, RuntimeRole, ShardClaim,
};
use bcs_service_api::types::dist_runtime::RuntimeError;
use futures::stream::{self, StreamExt};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, VecDeque};
use std::num::NonZeroU32;
use std::sync::atomic::Ordering;
use std::sync::{Arc, Mutex};
use tokio::sync::OnceCell;
use tokio::time::{Instant, timeout};

/// How many partitions a drain offers at once. Bounded so that a process
/// owning many partitions does not send the peers and the store one burst of
/// offers and owner-record reads.
const HANDOFF_CONCURRENCY: usize = 8;

/// Maximum future skew tolerated on a handoff cursor's `major` component (1 hour).
const MAX_CURSOR_FUTURE_SKEW_MS: u64 = 60 * 60 * 1_000;

fn parse_canonical_u64(part: &str) -> Option<u64> {
    if part.is_empty() || !part.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    if part.len() > 1 && part.starts_with('0') {
        return None;
    }
    part.parse().ok()
}

fn parse_canonical_cursor(raw: &str) -> Option<(u64, u64)> {
    let (major_str, minor_str) = raw.split_once('-')?;
    let major = parse_canonical_u64(major_str)?;
    let minor = parse_canonical_u64(minor_str)?;
    if (major == 0 && minor == 0) || major == u64::MAX || minor == u64::MAX {
        return None;
    }
    Some((major, minor))
}

fn validate_handoff_cursor(raw: &str, now_ms: i64) -> Option<(u64, u64)> {
    let (major, minor) = parse_canonical_cursor(raw)?;
    let max_major = u64::try_from(now_ms.max(0))
        .unwrap_or(0)
        .saturating_add(MAX_CURSOR_FUTURE_SKEW_MS);
    if major > max_major {
        return None;
    }
    Some((major, minor))
}

/// Highest-random-weight order of `candidates` for `partition`, best first.
/// Every Connector computes the same order from the same member list.
pub fn rank_candidates(partition: u32, candidates: &[Instance]) -> Vec<Instance> {
    let score = |instance: &Instance| {
        let mut h = Sha256::new();
        h.update(b"bcn-connector-hrw-v1");
        h.update(partition.to_be_bytes());
        h.update((instance.node.len() as u32).to_be_bytes());
        h.update(instance.node.as_bytes());
        h.update((instance.incarnation.len() as u32).to_be_bytes());
        h.update(instance.incarnation.as_bytes());
        <[u8; 32]>::from(h.finalize())
    };
    let mut ranked: Vec<([u8; 32], Instance)> = candidates.iter().map(|i| (score(i), i.clone())).collect();
    ranked.sort_by(|(a, x), (b, y)| b.cmp(a).then_with(|| (&x.node, &x.incarnation).cmp(&(&y.node, &y.incarnation))));
    ranked.dedup_by(|(_, a), (_, b)| a == b);
    ranked.into_iter().map(|(_, i)| i).collect()
}

/// One owned partition, binding its claim, optional planned-handoff seed, and
/// last contiguous handled cursor to the exact `(partition, ShardClaim)`.
#[derive(Clone)]
pub(super) struct OwnedPartition {
    pub claim: ShardClaim,
    /// Validated handoff seed cursor passed to `CommandFeedPort::assign` when
    /// this claim starts reading.
    pub seed: Option<String>,
    /// Last contiguous handled cursor (`<major>-<minor>`) for this exact claim.
    /// Initialized from `seed`, advanced under `claim_gate.read()` while not
    /// draining, and frozen under `claim_gate.write()` during `hand_off`.
    pub handled_cursor: Option<String>,
}

/// A partition acquired under `claim` whose held index still needs recovery.
#[derive(Clone)]
pub(super) struct PendingRecovery {
    pub partition: u32,
    pub claim: ShardClaim,
    pub retry_after: Option<Instant>,
}

/// Key identifying an in-flight incoming handoff whose validated seed is staged
/// before awaiting `partitions.handoff`: `(partition, target_epoch, request_id)`.
type PendingSeedKey = (u32, u64, String);

/// RAII guard that unstages an incoming handoff seed when `receive_handoff`
/// returns, errors, or is cancelled.
struct PendingSeedGuard {
    inner: Arc<Inner>,
    key: Option<PendingSeedKey>,
}

impl Drop for PendingSeedGuard {
    fn drop(&mut self) {
        if let Some(key) = self.key.take() {
            lock(&self.inner.ownership).unstage_handoff_seed(&key);
        }
    }
}

/// This process's view of partition ownership.
#[derive(Default)]
pub(super) struct Ownership {
    /// The partitions this process owns, bound to their exact `ShardClaim`,
    /// optional handoff seed, and handled cursor.
    pub owned: BTreeMap<u32, OwnedPartition>,
    /// Change counter of `owned`, bumped on every gain, epoch change, or loss.
    pub version: u64,
    /// Partitions acquired and not recovered yet (bound to exact `ShardClaim`).
    pub recover: Vec<PendingRecovery>,
    /// When a partition was first seen claimable (the HRW stagger starts).
    pub claimable_since: BTreeMap<u32, Instant>,
    /// Validated seeds for in-flight `receive_handoff` calls, keyed by exact
    /// `(partition, target_epoch, request_id)` with an active-call refcount.
    pending_seeds: BTreeMap<PendingSeedKey, (String, usize)>,
}

impl Ownership {
    fn stage_handoff_seed(&mut self, key: PendingSeedKey, seed: String) {
        match self.pending_seeds.get_mut(&key) {
            Some((_, refs)) => *refs += 1,
            None => {
                self.pending_seeds.insert(key, (seed, 1));
            }
        }
    }

    fn unstage_handoff_seed(&mut self, key: &PendingSeedKey) {
        if let Some((_, refs)) = self.pending_seeds.get_mut(key) {
            *refs = refs.saturating_sub(1);
            if *refs == 0 {
                self.pending_seeds.remove(key);
            }
        }
    }

    /// Installs a partition observed by `own_partition()`. If the store record
    /// carries a handoff matching an in-flight `receive_handoff()` for the
    /// exact `(partition, epoch, request_id)`, preserves its staged seed
    /// atomically without rewinding any already-active assignment.
    fn keep_discovered(
        &mut self,
        partition: u32,
        claim: ShardClaim,
        handoff_request_id: Option<&str>,
    ) {
        let seed = handoff_request_id.and_then(|request_id| {
            self.pending_seeds
                .get(&(partition, claim.owner.epoch.0, request_id.to_owned()))
                .map(|(seed, _)| seed.clone())
        });
        self.keep(partition, claim, seed);
    }
    /// Atomically publishes that this process owns `partition` under `claim`
    /// with optional validated handoff `seed`.
    ///
    /// - If `partition` is already owned at a strictly higher epoch, the stale
    ///   `claim` is ignored.
    /// - If `partition` is already owned under the exact same `claim`, nothing
    ///   changes (preserving any committed handoff seed and handled cursor, and
    ///   never rewinding an active assignment on duplicate `accept` or an
    ///   ownership round confirming the same claim).
    /// - Otherwise (unassigned -> assigned, or a newer epoch), atomically
    ///   installs `claim`, `seed`, and initial `handled_cursor = seed`, queues
    ///   recovery for `(partition, claim)`, and bumps `version`.
    fn keep(&mut self, partition: u32, claim: ShardClaim, seed: Option<String>) {
        if let Some(existing) = self.owned.get(&partition)
            && (existing.claim.owner.epoch > claim.owner.epoch || existing.claim == claim)
        {
            self.claimable_since.remove(&partition);
            return;
        }
        self.recover.retain(|entry| entry.partition != partition);
        self.recover.push(PendingRecovery {
            partition,
            claim: claim.clone(),
            retry_after: None,
        });
        self.owned.insert(
            partition,
            OwnedPartition {
                claim,
                seed: seed.clone(),
                handled_cursor: seed,
            },
        );
        self.version += 1;
        self.claimable_since.remove(&partition);
    }

    /// Monotonically advances `handled_cursor` for `(partition, claim)`.
    pub(super) fn record_cursor(&mut self, partition: u32, claim: &ShardClaim, cursor: String) {
        let Some(entry) = self.owned.get_mut(&partition) else {
            return;
        };
        if entry.claim != *claim {
            return;
        }
        let Some(next) = parse_canonical_cursor(&cursor) else {
            return;
        };
        if entry
            .handled_cursor
            .as_deref()
            .and_then(parse_canonical_cursor)
            .is_some_and(|cur| next <= cur)
        {
            return;
        }
        entry.handled_cursor = Some(cursor);
    }

    /// Drops `partition` only if currently owned under exact `claim`.
    pub(super) fn lose_claim(&mut self, partition: u32, claim: &ShardClaim) -> bool {
        if self.owned.get(&partition).is_none_or(|entry| entry.claim != *claim) {
            return false;
        }
        self.owned.remove(&partition);
        self.recover.retain(|entry| entry.partition != partition);
        self.version += 1;
        true
    }

    /// Drops `partition` when another owner was observed at `observed_epoch`,
    /// unless a newer local claim (`epoch > observed_epoch`) was already
    /// committed concurrently (e.g. via `accept`).
    /// Returns `(lost, kept_newer_claim)`.
    fn lose_up_to(&mut self, partition: u32, observed_epoch: WorkerEpoch) -> (bool, bool) {
        if let Some(entry) = self.owned.get(&partition) {
            if entry.claim.owner.epoch > observed_epoch {
                return (false, true);
            }
            self.owned.remove(&partition);
            self.recover.retain(|pending| pending.partition != partition);
            self.version += 1;
            return (true, false);
        }
        (false, false)
    }

    /// Drops `partition` when the store returned `None`, only if local
    /// ownership has not changed since `expected` was snapshotted before the
    /// read. Returns `(lost, changed_concurrently)`.
    fn lose_if_same(&mut self, partition: u32, expected: Option<&ShardClaim>) -> (bool, bool) {
        if self.owned.get(&partition).map(|entry| &entry.claim) != expected {
            return (false, true);
        }
        if expected.is_some() {
            self.owned.remove(&partition);
            self.recover.retain(|pending| pending.partition != partition);
            self.version += 1;
            return (true, false);
        }
        (false, false)
    }

    /// Re-queues a pending recovery entry if this process still owns its exact
    /// `(partition, claim)` and no entry for it is already queued.
    fn requeue_recovery(&mut self, entry: PendingRecovery) {
        if self
            .owned
            .get(&entry.partition)
            .is_some_and(|owned| owned.claim == entry.claim)
            && !self
                .recover
                .iter()
                .any(|existing| existing.partition == entry.partition && existing.claim == entry.claim)
        {
            self.recover.push(entry);
        }
    }
}

/// What the partitions of one ownership round share.
#[derive(Default)]
struct Round {
    /// The member list, `None` inside when it could not be read.
    candidates: OnceCell<Option<Vec<Instance>>>,
    liveness: Mutex<BTreeMap<(String, String), Arc<OnceCell<Liveness>>>>,
}

impl ConnectorEngine {
    /// The partition proof for a dispatch, if this process owns its partition.
    pub(super) fn proof_for(&self, did: &Did) -> Option<ShardClaim> {
        let partition = self.inner.ports.queue.partition_of(did);
        lock(&self.inner.ownership).owned.get(&partition).map(|entry| entry.claim.clone())
    }

    /// The owned partition numbers, for diagnostics and drain logging.
    pub(super) fn owned_partitions(&self) -> (u64, Vec<u32>) {
        let ownership = lock(&self.inner.ownership);
        (ownership.version, ownership.owned.keys().copied().collect())
    }

    /// The owned partition assignments (bound to exact `ShardClaim` and
    /// optional handoff seed) for `CommandFeedPort::assign`.
    pub(super) fn owned_assignments(&self) -> (u64, Vec<PartitionAssignment>) {
        let ownership = lock(&self.inner.ownership);
        let assignments = ownership
            .owned
            .values()
            .map(|entry| PartitionAssignment {
                claim: entry.claim.clone(),
                resume_cursor: entry.seed.clone(),
            })
            .collect();
        (ownership.version, assignments)
    }

    /// Whether any acquired partition is ready to run (or retry) held-index recovery.
    pub(super) fn has_ready_recovery(&self) -> bool {
        let now = Instant::now();
        lock(&self.inner.ownership)
            .recover
            .iter()
            .any(|entry| entry.retry_after.is_none_or(|at| at <= now))
    }

    /// Live, non-draining Connectors, this process included: every page of
    /// the member list.
    ///
    /// `None` when the list cannot be read (no claim this round). This
    /// process is added when the list does not show it yet (a registration
    /// not listed yet), unless it is draining.
    async fn candidates(&self) -> Option<Vec<MemberRecord>> {
        let inner = &self.inner;
        let me = &inner.config.me;
        let mut members = Vec::new();
        let mut after = None;
        loop {
            let page = inner
                .ports
                .membership
                .members(
                    RuntimeRole::Connector,
                    PageRequest {
                        after,
                        limit: NonZeroU32::new(100).unwrap_or(NonZeroU32::MIN),
                    },
                )
                .await;
            match page {
                Ok(page) => {
                    members.extend(page.items);
                    after = page.next;
                    if after.is_none() {
                        break;
                    }
                }
                Err(error) => {
                    tracing::warn!(?error, "Connector member list unavailable; no partition claim this round");
                    return None;
                }
            }
        }
        if !inner.draining.load(Ordering::SeqCst) && !members.iter().any(|m| m.instance == *me) {
            members.push(MemberRecord {
                instance: me.clone(),
                role: RuntimeRole::Connector,
                control_address: inner.config.control_address.clone(),
                draining: false,
            });
        }
        Some(members)
    }

    /// One ownership round over every partition; then recovers the
    /// partitions acquired by it (or by an accepted handoff).
    ///
    /// The partitions are visited side by side, at most
    /// `ownership_concurrency` at once. Each has its own owner record, HRW
    /// stagger and fenced claim, so a cold pool or a dead owner's partitions
    /// cost the store's round trips once per group instead of once per
    /// partition. They run inside this future: a drain stops new visits and
    /// claims, and dropping the round drops every call in flight.
    pub(super) async fn own_partitions(&self) {
        let inner = &self.inner;
        let count = inner.ports.queue.command_partitions();
        let round = Round::default();
        let draining = || inner.draining.load(Ordering::SeqCst);
        stream::iter((0..count).take_while(|_| !draining()))
            .map(|partition| self.own_partition(partition, &round))
            .buffer_unordered(inner.config.ownership_concurrency)
            .collect::<()>()
            .await;
        if draining() {
            return;
        }
        self.recover_acquired().await;
    }

    /// Confirms, releases or claims one partition.
    async fn own_partition(&self, partition: u32, round: &Round) {
        let inner = &self.inner;
        let me = &inner.config.me;
        let shard = ShardId(partition);
        let prior = lock(&inner.ownership).owned.get(&partition).map(|entry| entry.claim.clone());
        let current = match timeout(inner.config.peer_timeout, inner.ports.partitions.current(shard)).await {
            Ok(Ok(current)) => current,
            outcome => {
                tracing::warn!(partition, ?outcome, "partition owner unreadable; kept as it was");
                return;
            }
        };
        if let Some(record) = &current {
            if record.claim.owner.instance == *me {
                let handoff_id = record.handoff.as_ref().map(|h| h.request_id.0.as_str());
                lock(&inner.ownership).keep_discovered(partition, record.claim.clone(), handoff_id);
                if let Some(handoff) = &record.handoff {
                    // Allowed once the former owner is `Dead` (it retires
                    // right after a handoff); until then this is a no-op.
                    let cleared = inner.ports.partitions.clear_handoff(&record.claim, &handoff.request_id).await;
                    tracing::debug!(partition, ?cleared, "handoff mark cleanup");
                }
                return;
            }
            let (lost, kept_newer) = lock(&inner.ownership).lose_up_to(partition, record.claim.owner.epoch);
            if kept_newer {
                return;
            }
            if lost {
                tracing::info!(partition, pool = %inner.config.pool.0, owner = %record.claim.owner.instance.node,
                    epoch = record.claim.owner.epoch.0, "partition lost to another Connector");
            }
            if self.owner_liveness(&record.claim.owner.instance, round).await != Liveness::Dead {
                lock(&inner.ownership).claimable_since.remove(&partition);
                return;
            }
        } else {
            let (_lost, changed) = lock(&inner.ownership).lose_if_same(partition, prior.as_ref());
            if changed {
                return;
            }
        }
        // The member list is read only once a partition needs an owner, and
        // at most once per round: with healthy owners a round reads only the
        // owner records.
        let listed = round
            .candidates
            .get_or_init(|| async { Some(self.candidates().await?.into_iter().map(|m| m.instance).collect()) })
            .await;
        let Some(candidates) = listed else {
            return;
        };
        let Some(rank) = rank_candidates(partition, candidates).iter().position(|i| i == me) else {
            return;
        };
        let since = *lock(&inner.ownership).claimable_since.entry(partition).or_insert_with(Instant::now);
        if since.elapsed() < inner.config.candidate_backoff.saturating_mul(u32::try_from(rank).unwrap_or(u32::MAX)) {
            return;
        }
        // The owner read and the lookups took time: a drain that began
        // meanwhile must not gain a partition it would have to hand over.
        if inner.draining.load(Ordering::SeqCst) {
            return;
        }
        let previous_owner = current.as_ref().map(|r| r.claim.owner.instance.node.clone());
        let expected = current.map(|r| r.claim.owner.epoch);
        let previous_epoch = expected.map(|e| e.0);
        let request = ClaimShard {
            shard,
            me: me.clone(),
            expected_epoch: expected,
            request_id: RequestId(format!(
                "claim:{}:{}:{}:{}",
                me.node,
                me.incarnation,
                partition,
                expected.map_or(0, |e| e.0)
            )),
        };
        use crate::observer::{ConnectorEvent, OwnershipAction, OwnershipResult};
        let started = Instant::now();
        let result = timeout(inner.config.peer_timeout, inner.ports.partitions.claim(request)).await;
        let (outcome, epoch) = match &result {
            Ok(Ok(LeaseClaim::Claimed(claim) | LeaseClaim::AlreadyClaimed(claim))) =>
                (OwnershipResult::Confirmed, Some(claim.owner.epoch.0)),
            Ok(Ok(LeaseClaim::Conflict)) => (OwnershipResult::Conflict, previous_epoch),
            _ => (OwnershipResult::Unknown, previous_epoch),
        };
        self.observe(ConnectorEvent::Ownership {
            action: if expected.is_some() { OwnershipAction::Takeover } else { OwnershipAction::Claim },
            partition, epoch, outcome, elapsed: started.elapsed(),
        });
        match result {
            Ok(Ok(LeaseClaim::Claimed(claim) | LeaseClaim::AlreadyClaimed(claim))) => {
                // `previous_*` names the owner this claim replaced (failover), if any.
                tracing::info!(partition, pool = %inner.config.pool.0, epoch = claim.owner.epoch.0,
                    previous_owner = previous_owner.as_deref(), previous_epoch, "partition claimed");
                lock(&inner.ownership).keep(partition, claim, None);
            }
            Ok(Ok(LeaseClaim::Conflict)) => {}
            // Unknown: the next round reads the record and resolves it.
            outcome => tracing::warn!(partition, ?outcome, "partition claim outcome unknown"),
        }
    }

    /// Whether `owner` is alive: one lookup per instance and round. Partitions
    /// of the same owner visited at once wait for that lookup. A failed lookup
    /// is `Unknown`, which is not `Dead`, for the rest of the round.
    async fn owner_liveness(&self, owner: &Instance, round: &Round) -> Liveness {
        let cell = lock(&round.liveness)
            .entry((owner.node.clone(), owner.incarnation.clone()))
            .or_default()
            .clone();
        *cell
            .get_or_init(|| async {
                self.inner.ports.membership.liveness(owner).await.unwrap_or(Liveness::Unknown)
            })
            .await
    }

    /// Claims the calls listed for each partition acquired since the last
    /// recovery, up to the free capacity. Pending entries are retained across
    /// `free == 0` and `held_in` read errors so remaining partitions retry when
    /// capacity frees up or after backoff.
    pub(super) async fn recover_acquired(&self) {
        let inner = &self.inner;
        let now = Instant::now();
        let mut pending = VecDeque::new();
        {
            let mut ownership = lock(&inner.ownership);
            let mut deferred = Vec::new();
            for entry in std::mem::take(&mut ownership.recover) {
                if entry.retry_after.is_none_or(|at| at <= now) {
                    pending.push_back(entry);
                } else {
                    deferred.push(entry);
                }
            }
            ownership.recover = deferred;
        }
        while let Some(entry) = pending.pop_front() {
            if inner.draining.load(Ordering::SeqCst) {
                let mut ownership = lock(&inner.ownership);
                ownership.requeue_recovery(PendingRecovery { retry_after: None, ..entry });
                for rest in pending {
                    ownership.requeue_recovery(rest);
                }
                return;
            }
            let still_owned = lock(&inner.ownership)
                .owned
                .get(&entry.partition)
                .is_some_and(|owned| owned.claim == entry.claim);
            if !still_owned {
                continue;
            }
            let free = inner.config.max_active_calls.saturating_sub(self.live());
            let Some(limit) = u32::try_from(free).ok().and_then(NonZeroU32::new) else {
                self.observe(crate::observer::ConnectorEvent::AtCapacity);
                let mut ownership = lock(&inner.ownership);
                ownership.requeue_recovery(PendingRecovery { retry_after: None, ..entry });
                for rest in pending {
                    ownership.requeue_recovery(rest);
                }
                return;
            };
            let listed = inner.ports.queue.held_in(&inner.config.pool, entry.partition, limit).await;
            match listed {
                Ok(dids) => {
                    tracing::info!(partition = entry.partition, pool = %inner.config.pool.0, calls = dids.len(),
                        "recovering an acquired partition");
                    for did in dids {
                        if inner.draining.load(Ordering::SeqCst) {
                            let mut ownership = lock(&inner.ownership);
                            for rest in pending {
                                ownership.requeue_recovery(rest);
                            }
                            return;
                        }
                        // A failure is left to the re-posted hints.
                        if let Err(error) = self.claim_and_run(&did, "partition_recovery", None).await {
                            tracing::warn!(did = %did.0, pool = %inner.config.pool.0, partition = entry.partition,
                                ?error, "claim failed during partition recovery");
                        }
                    }
                }
                Err(error) => {
                    tracing::warn!(partition = entry.partition, ?error,
                        "held index of an acquired partition unreadable; retrying later");
                    lock(&inner.ownership).requeue_recovery(PendingRecovery {
                        retry_after: Some(Instant::now() + inner.config.backoff_min),
                        ..entry
                    });
                }
            }
        }
    }

    /// Hands every owned partition to a peer before `deadline` (drain only,
    /// after every call stopped and `claim_gate.write()` froze all cursors).
    /// Returns how many were not handed over; those are claimed by others once
    /// this process is `Dead`.
    pub(super) async fn hand_off(&self, deadline: Instant) -> usize {
        let owned: Vec<(u32, ShardClaim, Option<String>)> = lock(&self.inner.ownership)
            .owned
            .iter()
            .map(|(p, entry)| (*p, entry.claim.clone(), entry.handled_cursor.clone()))
            .collect();
        if owned.is_empty() {
            tracing::info!(pool = %self.inner.config.pool.0, "no partition owned; nothing to hand over");
            return 0;
        }
        let listed_at = Instant::now();
        if listed_at + self.inner.config.peer_timeout > deadline {
            tracing::warn!(partitions = owned.len(), "no time left to hand the partitions over");
            return owned.len();
        }
        // Bounded by the drain's deadline, like every step here: a slow
        // store must not keep the drain from retiring on time.
        let Ok(members) = tokio::time::timeout_at(deadline, self.candidates()).await else {
            tracing::warn!(partitions = owned.len(), "member list too slow; no partition handed over");
            return owned.len();
        };
        let members = members.unwrap_or_default();
        let members = members.as_slice();
        let offered = owned.len();
        let me = &self.inner.config.me;
        let peers: Vec<&str> = members
            .iter()
            .filter(|m| m.instance != *me && !m.draining)
            .map(|m| m.instance.node.as_str())
            .collect();
        tracing::info!(pool = %self.inner.config.pool.0, partitions = ?owned.iter().map(|(p, _, _)| *p).collect::<Vec<_>>(),
            peers = ?peers, "partition handoff started");
        let handed: Vec<bool> = stream::iter(owned)
            .map(|(partition, claim, resume_cursor)| async move {
                let handed = self
                    .hand_off_one(partition, &claim, resume_cursor.as_deref(), members, listed_at, deadline)
                    .await;
                if handed {
                    lock(&self.inner.ownership).lose_claim(partition, &claim);
                }
                handed
            })
            .buffer_unordered(HANDOFF_CONCURRENCY)
            .collect()
            .await;
        let left = handed.into_iter().filter(|handed| !handed).count();
        tracing::info!(pool = %self.inner.config.pool.0, offered, handed_over = offered - left, left,
            "partition handoff finished");
        left
    }

    /// Offers one partition to the peers in HRW order until one takes it, it
    /// is no longer this process's, or time runs out. `members` is the member
    /// list read by `hand_off` (from `listed_at` on); it is read again only
    /// once every peer on it refused.
    ///
    /// An attempt starts only while a whole `peer_timeout` is left, counted
    /// from before the member list in use was read: a slow read still gets
    /// its offer out, answered by the deadline at the latest.
    async fn hand_off_one(
        &self,
        partition: u32,
        claim: &ShardClaim,
        resume_cursor: Option<&str>,
        members: &[MemberRecord],
        listed_at: Instant,
        deadline: Instant,
    ) -> bool {
        let inner = &self.inner;
        let me = &inner.config.me;
        let mut refused: Vec<Instance> = Vec::new();
        let mut fresh: Option<Vec<MemberRecord>> = None;
        let mut since = listed_at;
        let mut attempt = 0u32;
        let mut backoff = Backoff::new(&inner.config);
        loop {
            if since + inner.config.peer_timeout > deadline {
                tracing::warn!(partition, "no time left to hand the partition over");
                return false;
            }
            let target = {
                let peers: Vec<&MemberRecord> = fresh
                    .as_deref()
                    .unwrap_or(members)
                    .iter()
                    .filter(|m| m.instance != *me && !m.draining && !refused.contains(&m.instance))
                    .collect();
                let instances: Vec<Instance> = peers.iter().map(|m| m.instance.clone()).collect();
                rank_candidates(partition, &instances)
                    .first()
                    .and_then(|best| peers.iter().find(|m| m.instance == *best))
                    .map(|m| (*m).clone())
            };
            let Some(target) = target else {
                if refused.is_empty() {
                    tracing::warn!(partition, "no peer to hand the partition to");
                    return false;
                }
                // Everyone refused: ask them again after a pause, from a
                // fresh member list (peers may have become ready or joined).
                refused.clear();
                backoff.wait_at_most(deadline.saturating_duration_since(Instant::now())).await;
                since = Instant::now();
                if since + inner.config.peer_timeout > deadline {
                    tracing::warn!(partition, "no time left to hand the partition over");
                    return false;
                }
                let Ok(members) = tokio::time::timeout_at(deadline, self.candidates()).await else {
                    tracing::warn!(partition, "member list too slow; partition not handed over");
                    return false;
                };
                fresh = Some(members.unwrap_or_default());
                continue;
            };
            attempt += 1;
            // Discovery took time: measure from now, and never wait past the
            // drain deadline for the peer's answer.
            let now = Instant::now();
            if now >= deadline {
                return false;
            }
            let answer_by = (now + inner.config.peer_timeout).min(deadline);
            let request = HandoffRequest {
                request_id: RequestId(format!(
                    "handoff:{}:{}:{}:{}:{attempt}",
                    me.node, me.incarnation, partition, claim.owner.epoch.0
                )),
                from: claim.clone(),
                target: target.instance.clone(),
                grace: deadline.saturating_duration_since(now),
                resume_cursor: resume_cursor.map(str::to_owned),
            };
            tracing::info!(partition, target = %target.instance.node, attempt, epoch = claim.owner.epoch.0,
                "offering partition to peer");
            let outcome = tokio::time::timeout_at(answer_by, inner.ports.peers.handoff(&target, request.clone())).await;
            match outcome {
                Ok(Ok(HandoffOutcome::Accepted(record)))
                    if record.claim.owner.instance == target.instance && record.claim.shard == claim.shard =>
                {
                    tracing::info!(partition, target = %target.instance.node, "partition handed over");
                    return true;
                }
                Ok(Ok(HandoffOutcome::Rejected)) => {
                    tracing::info!(partition, target = %target.instance.node, "peer refused the partition; trying the next");
                    refused.push(target.instance);
                }
                // Fenced, an unexpected answer, an error or no answer: the
                // owner record tells what happened. A transfer to this peer
                // that lands later is still safe: it needs this exact claim,
                // which a transfer to another peer replaces.
                other => {
                    tracing::warn!(partition, target = %target.instance.node, ?other, "handoff answer unclear");
                    // One store read, bounded like a peer's answer: a slow
                    // store must not use up the rest of the drain here.
                    let read_by = (Instant::now() + inner.config.peer_timeout).min(deadline);
                    match tokio::time::timeout_at(read_by, inner.ports.partitions.current(claim.shard)).await {
                        Ok(Ok(Some(record))) if record.claim != *claim => return true,
                        Ok(Ok(None)) => return true,
                        // Still this claim, or not known in time: the next
                        // peer. A transfer to this one that committed after
                        // all fences that offer, which then reads it here.
                        Ok(_) | Err(_) => refused.push(target.instance),
                    }
                }
            }
            // The next attempt reads no member list first: its time counts
            // from now.
            since = Instant::now();
        }
    }

    /// The target side of a handoff: commits the transfer of a partition to
    /// this process when it is ready and not draining. Otherwise it only
    /// confirms a transfer already committed (a retried request).
    pub(super) async fn accept(&self, request: HandoffRequest) -> Result<HandoffOutcome, RuntimeError> {
        use crate::observer::{ConnectorEvent, OwnershipAction, OwnershipResult};
        let partition = request.from.shard.0;
        let previous = request.from.owner.epoch.0;
        let started = Instant::now();
        let result = self.receive_handoff(request).await;
        let (outcome, epoch) = match &result {
            Ok(HandoffOutcome::Accepted(record)) => (OwnershipResult::Confirmed, record.claim.owner.epoch.0),
            Ok(HandoffOutcome::Rejected) => (OwnershipResult::Rejected, previous),
            Ok(HandoffOutcome::Fenced) => (OwnershipResult::Conflict, previous),
            Err(_) => (OwnershipResult::Unknown, previous),
        };
        self.observe(ConnectorEvent::Ownership {
            action: OwnershipAction::Handoff, partition, epoch: Some(epoch), outcome, elapsed: started.elapsed(),
        });
        result
    }

    async fn receive_handoff(&self, request: HandoffRequest) -> Result<HandoffOutcome, RuntimeError> {
        let inner = &self.inner;
        let partition = request.from.shard.0;
        let source = request.from.owner.instance.node.clone();
        if request.target != inner.config.me || partition >= inner.ports.queue.command_partitions() {
            tracing::info!(partition, %source, target = %request.target.node, "handoff offer fenced: not for this instance");
            return Ok(HandoffOutcome::Fenced);
        }
        let (started, draining) = (inner.ready.load(Ordering::SeqCst), inner.draining.load(Ordering::SeqCst));
        if !started || draining || request.grace.is_zero() {
            let current = timeout(inner.config.peer_timeout, inner.ports.partitions.current(request.from.shard))
                .await
                .map_err(|_| failed("partition_owner_unknown"))?
                .map_err(|_| failed("partition_owner_unknown"))?;
            let answer = match current {
                Some(record)
                    if record.claim.owner.instance == inner.config.me
                        && record.handoff.as_ref().is_some_and(|h| h.request_id == request.request_id) =>
                {
                    HandoffOutcome::Accepted(record)
                }
                Some(record) if record.claim == request.from => HandoffOutcome::Rejected,
                _ => HandoffOutcome::Fenced,
            };
            tracing::info!(partition, %source, ready = started, draining, grace_ms = request.grace.as_millis() as u64,
                answer = ?answer, "handoff offer not taken: this instance cannot take partitions now");
            return Ok(answer);
        }
        let seed = match request.resume_cursor.as_deref() {
            Some(raw) => match validate_handoff_cursor(raw, (inner.ports.now)().0) {
                Some(_) => Some(raw.to_owned()),
                None => {
                    tracing::warn!(partition, %source, cursor = raw,
                        "invalid or implausibly-ahead handoff cursor ignored");
                    None
                }
            },
            None => None,
        };
        // Stage the validated seed before awaiting `partitions.handoff` so
        // `own_partition()` preserves it if it reads the committed record first.
        let _staged_seed = match (&seed, request.from.owner.epoch.0.checked_add(1)) {
            (Some(seed), Some(target_epoch)) => {
                let key = (partition, target_epoch, request.request_id.0.clone());
                lock(&inner.ownership).stage_handoff_seed(key.clone(), seed.clone());
                Some(PendingSeedGuard {
                    inner: inner.clone(),
                    key: Some(key),
                })
            }
            _ => None,
        };
        let outcome = timeout(inner.config.peer_timeout, inner.ports.partitions.handoff(request))
            .await
            .map_err(|_| failed("partition_handoff_unknown"))?
            .map_err(|error| {
                tracing::warn!(partition, ?error, "partition handoff not committed");
                failed("partition_handoff_failed")
            })?;
        if let HandoffOutcome::Accepted(record) = &outcome {
            tracing::info!(partition, pool = %inner.config.pool.0, %source, epoch = record.claim.owner.epoch.0,
                resume_cursor = seed.as_deref(), "partition taken over by handoff");
            lock(&inner.ownership).keep(partition, record.claim.clone(), seed);
        } else {
            tracing::info!(partition, %source, answer = ?outcome, "handoff offer not committed by the owner record");
        }
        Ok(outcome)
    }
}
