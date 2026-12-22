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

use super::{ConnectorEngine, failed, lock};
use crate::config::Backoff;
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::common::PageRequest;
use bcs_service_api::port::repo::distributed::ownership::{
    ClaimShard, HandoffOutcome, HandoffRequest, LeaseClaim, Liveness, MemberRecord, RuntimeRole, ShardClaim,
};
use bcs_service_api::types::dist_runtime::RuntimeError;
use futures::stream::{self, StreamExt};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::num::NonZeroU32;
use std::sync::atomic::Ordering;
use std::sync::{Arc, Mutex};
use tokio::sync::OnceCell;
use tokio::time::{Instant, timeout};

/// How many partitions a drain offers at once. Bounded so that a process
/// owning many partitions does not send the peers and the store one burst of
/// offers and owner-record reads.
const HANDOFF_CONCURRENCY: usize = 8;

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

/// This process's view of partition ownership.
#[derive(Default)]
pub(super) struct Ownership {
    /// The partitions this process owns, with the owner record's claim (the
    /// proof its dispatch claims carry).
    pub owned: BTreeMap<u32, ShardClaim>,
    /// Change counter of `owned`, bumped on every gain or loss. The main
    /// loop compares it with the value it last applied and re-points its
    /// command feed only when it differs, so it does not rebuild the
    /// partition list on every pass. Needed because `owned` also changes
    /// outside the main loop: an accepted handoff (`accept`, on the control
    /// path) adds a partition between rounds.
    pub version: u64,
    /// Partitions acquired and not recovered yet.
    pub recover: Vec<u32>,
    /// When a partition was first seen claimable (the HRW stagger starts).
    pub claimable_since: BTreeMap<u32, Instant>,
}

impl Ownership {
    /// Records that this process owns `partition` under `claim` (the owner
    /// record's claim, the proof its dispatch claims carry). A partition not
    /// owned before is queued for recovery (`recover`) and bumps `version`;
    /// a new claim for an owned one (a higher epoch) only replaces the proof
    /// and bumps `version`; the same claim again changes nothing. Either way
    /// the partition is no longer waiting to be claimed.
    fn keep(&mut self, partition: u32, claim: ShardClaim) {
        if self.owned.get(&partition) != Some(&claim) {
            if !self.owned.contains_key(&partition) {
                self.recover.push(partition);
            }
            self.owned.insert(partition, claim);
            self.version += 1;
        }
        self.claimable_since.remove(&partition);
    }

    /// Records that this process no longer owns `partition` (another owner
    /// is recorded, a claim answered `NotOwner`, or it was handed over):
    /// drops the proof and any pending recovery, and bumps `version` if it
    /// was owned.
    /// `true` when the partition was owned here until now.
    pub(super) fn lose(&mut self, partition: u32) -> bool {
        let owned = self.owned.remove(&partition).is_some();
        if owned {
            self.version += 1;
        }
        self.recover.retain(|p| *p != partition);
        owned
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
        lock(&self.inner.ownership).owned.get(&partition).cloned()
    }

    /// The owned partitions, for the feed.
    pub(super) fn owned_partitions(&self) -> (u64, Vec<u32>) {
        let ownership = lock(&self.inner.ownership);
        (ownership.version, ownership.owned.keys().copied().collect())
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
        let current = match timeout(inner.config.peer_timeout, inner.ports.partitions.current(shard)).await {
            Ok(Ok(current)) => current,
            outcome => {
                tracing::warn!(partition, ?outcome, "partition owner unreadable; kept as it was");
                return;
            }
        };
        if let Some(record) = &current {
            if record.claim.owner.instance == *me {
                lock(&inner.ownership).keep(partition, record.claim.clone());
                if let Some(handoff) = &record.handoff {
                    // Allowed once the former owner is `Dead` (it retires
                    // right after a handoff); until then this is a no-op.
                    let cleared = inner.ports.partitions.clear_handoff(&record.claim, &handoff.request_id).await;
                    tracing::debug!(partition, ?cleared, "handoff mark cleanup");
                }
                return;
            }
            if lock(&inner.ownership).lose(partition) {
                tracing::info!(partition, pool = %inner.config.pool.0, owner = %record.claim.owner.instance.node,
                    epoch = record.claim.owner.epoch.0, "partition lost to another Connector");
            }
            if self.owner_liveness(&record.claim.owner.instance, round).await != Liveness::Dead {
                lock(&inner.ownership).claimable_since.remove(&partition);
                return;
            }
        } else {
            lock(&inner.ownership).lose(partition);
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
                lock(&inner.ownership).keep(partition, claim);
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
    /// recovery, up to the free capacity. The rest arrive as re-posted hints.
    async fn recover_acquired(&self) {
        let inner = &self.inner;
        let partitions = std::mem::take(&mut lock(&inner.ownership).recover);
        for partition in partitions {
            let free = inner.config.max_active_calls.saturating_sub(self.live());
            let Some(limit) = u32::try_from(free).ok().and_then(NonZeroU32::new) else {
                self.observe(crate::observer::ConnectorEvent::AtCapacity);
                return;
            };
            let listed = inner.ports.queue.held_in(&inner.config.pool, partition, limit).await;
            match listed {
                Ok(dids) => {
                    tracing::info!(partition, pool = %inner.config.pool.0, calls = dids.len(), "recovering an acquired partition");
                    for did in dids {
                        if inner.draining.load(Ordering::SeqCst) {
                            return;
                        }
                        // A failure is left to the re-posted hints.
                        if let Err(error) = self.claim_and_run(&did, "partition_recovery", None).await {
                            tracing::warn!(did = %did.0, pool = %inner.config.pool.0, partition,
                                ?error, "claim failed during partition recovery");
                        }
                    }
                }
                Err(error) => tracing::warn!(partition, ?error, "held index of an acquired partition unreadable"),
            }
        }
    }

    /// Hands every owned partition to a peer before `deadline` (drain only,
    /// after every call of this process stopped). Returns how many were not
    /// handed over; those are claimed by others once this process is `Dead`.
    ///
    /// The partitions are offered side by side (at most `HANDOFF_CONCURRENCY`
    /// at once): each has its own owner record and claim, so one slow peer or
    /// store read costs its own partition's time, not that of the partitions
    /// after it. The member list is read once and shared by every partition.
    pub(super) async fn hand_off(&self, deadline: Instant) -> usize {
        let owned: Vec<(u32, ShardClaim)> = lock(&self.inner.ownership)
            .owned
            .iter()
            .map(|(p, c)| (*p, c.clone()))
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
        tracing::info!(pool = %self.inner.config.pool.0, partitions = ?owned.iter().map(|(p, _)| *p).collect::<Vec<_>>(),
            peers = ?peers, "partition handoff started");
        let handed: Vec<bool> = stream::iter(owned)
            .map(|(partition, claim)| async move {
                let handed = self.hand_off_one(partition, &claim, members, listed_at, deadline).await;
                if handed {
                    lock(&self.inner.ownership).lose(partition);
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
        let outcome = timeout(inner.config.peer_timeout, inner.ports.partitions.handoff(request))
            .await
            .map_err(|_| failed("partition_handoff_unknown"))?
            .map_err(|error| {
                tracing::warn!(partition, ?error, "partition handoff not committed");
                failed("partition_handoff_failed")
            })?;
        if let HandoffOutcome::Accepted(record) = &outcome {
            tracing::info!(partition, pool = %inner.config.pool.0, %source, epoch = record.claim.owner.epoch.0, "partition taken over by handoff");
            lock(&inner.ownership).keep(partition, record.claim.clone());
        } else {
            tracing::info!(partition, %source, answer = ?outcome, "handoff offer not committed by the owner record");
        }
        Ok(outcome)
    }
}
