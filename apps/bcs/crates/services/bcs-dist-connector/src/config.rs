//! Engine settings and the ports it runs on.
//!
//! [`ConnectorConfig`] is plain data built by the composition root (nothing
//! is read from the environment here). [`ConnectorPorts`] is every outside
//! system the engine and its actors talk to, as trait objects, so tests and
//! the local stack swap in other implementations without code changes.
//! `Backoff` is the "sleep, then retry in place" helper used for store
//! writes that must complete before an actor can go on.
//!
//! Defaults at a glance (see [`ConnectorConfig::new`]):
//!
//! ```text
//! max_active_calls   1000       poll_interval     1.5 s (±20 % per call)
//! receive_timeout    1 s        max_inline_bytes  64 KiB
//! backoff_min/max    200 ms / 5 s (doubling)
//! not_sent_retries   3          membership_ttl/renew  3 s / 1 s
//! control_address    "" (set by the composition)
//! ownership_interval 1 s        candidate_backoff 500 ms
//! peer_timeout       2 s        handoff_reserve   5 s
//! ownership_concurrency 16
//! ```

use bcs_dist_model::{Did, Instance, PoolId, TimestampMillis};
use bcs_service_api::core::dist_connector::DistConnectorCoreService;
use bcs_service_api::port::dist_agent::DistAgentClientPort;
use bcs_service_api::port::dist_runtime::DistPeerPort;
use bcs_service_api::port::repo::distributed::dispatch::DispatchQueuePort;
use bcs_service_api::port::repo::distributed::inbox::InboxProducerPort;
use bcs_service_api::port::repo::distributed::ownership::{MembershipPort, ShardLeasePort};
use bcs_service_api::port::repo::distributed::result::BlobStorePort;
use std::sync::Arc;
use std::time::Duration;

/// Settings of one Connector process. Nothing is read from the environment.
#[derive(Debug, Clone)]
pub struct ConnectorConfig {
    /// This process: node name and incarnation (process start time, epoch ms).
    /// Together they are the holder `instance` written into every claim, and
    /// the consumer name `<node>:<incarnation>` in the command-stream group.
    pub me: Instance,
    /// The command-stream pool this Connector serves.
    pub pool: PoolId,
    /// Calls held at once (live actors). At the limit the engine reads no
    /// hints at all; the hints of its partitions wait until an actor ends
    /// (only the owner reads a partition, and owners are not rebalanced).
    pub max_active_calls: usize,
    /// How often a held call's dispatch is re-read for replies and cancels
    /// (the actor's tick, B14). Each call uses its own value spread over
    /// ±20 % (`ConnectorConfig::poll_interval_of`). Must not be zero.
    pub poll_interval: Duration,
    /// Longest wait of one read of the command feed. It also bounds how long
    /// the main loop waits at capacity before it looks again.
    pub receive_timeout: Duration,
    /// Event payloads above this size (serialized JSON bytes) are stored as
    /// blobs and reported by reference.
    pub max_inline_bytes: usize,
    /// Backoff of safe retries: starts here, doubles up to `backoff_max`.
    /// Used both by `Backoff` (sleep and retry in place) and by an actor's
    /// tick backoff ("not before time X"). Must not be zero.
    pub backoff_min: Duration,
    /// Upper bound of one backoff wait (default 5 s).
    pub backoff_max: Duration,
    /// Bound of repeated attempts whose outcome stays bad: a send that
    /// definitely did not leave the process (B16), a resend of an idempotent
    /// start or input whose outcome stays unknown, queries by request id, and
    /// reads of a task whose cancel answered "already finished". After it a
    /// send is left unresolved, and a finished task is reported from the
    /// cancel answer alone.
    pub not_sent_retries: u32,
    /// Treat a previously held Claimed dispatch as a potentially sent start.
    /// If recovery cannot resolve its outcome safely, report this reason and
    /// end the dispatch as failed. Omit to keep the ordinary recovery policy.
    pub conservative_recovery_reason: Option<String>,
    /// Lifetime of this process's membership record: without a renewal
    /// within it the record expires. A registration that
    /// is not confirmed within it fails the start-up.
    pub membership_ttl: Duration,
    /// Independent renewal interval; nonzero and well below the TTL.
    pub membership_renew: Duration,
    /// URL where other processes reach this process's control endpoint
    /// (where a draining Connector offers it a partition); stored in the
    /// member record at registration. The composition sets it per instance;
    /// the real membership provider refuses an empty or non-http value.
    pub control_address: String,
    /// How often the partition owner records are looked at: partitions this
    /// process owns are confirmed, unowned ones and those of a dead owner are
    /// claimed (see `engine::partitions`).
    pub ownership_interval: Duration,
    /// HRW stagger of partition claims: the Connector ranked `r` for a
    /// partition waits `r x candidate_backoff` after it first saw the
    /// partition claimable, so the best-ranked one normally wins. Also how
    /// long a draining Connector skips a peer that refused a handoff.
    pub candidate_backoff: Duration,
    /// Longest wait of one handoff request to a peer, and of one call to the
    /// partition owner records (`ShardLeasePort`: read, claim, or commit a
    /// handoff).
    pub peer_timeout: Duration,
    /// Partitions an ownership round reads and claims at once (1 through 64).
    /// These calls use the owner-record store's connection pool together
    /// with membership renewal and dispatch claims: keep this well below its
    /// size.
    pub ownership_concurrency: usize,
    /// Time a drain keeps back for handing the partitions over. Calls still
    /// running `handoff_reserve` before the drain deadline are stopped, and
    /// the rest of the grace goes to the handoffs. Capped at half the grace:
    /// with `drain(4 s)` and the 5 s default, calls get 2 s and handoffs 2 s.
    pub handoff_reserve: Duration,
}

impl ConnectorConfig {
    /// The defaults listed in the module docs.
    pub fn new(me: Instance, pool: PoolId) -> Self {
        Self {
            me,
            pool,
            max_active_calls: 1000,
            poll_interval: Duration::from_millis(1500),
            receive_timeout: Duration::from_secs(1),
            max_inline_bytes: 65_536,
            backoff_min: Duration::from_millis(200),
            backoff_max: Duration::from_secs(5),
            not_sent_retries: 3,
            conservative_recovery_reason: None,
            membership_ttl: Duration::from_secs(3),
            membership_renew: Duration::from_secs(1),
            control_address: String::new(),
            ownership_interval: Duration::from_secs(1),
            candidate_backoff: Duration::from_millis(500),
            peer_timeout: Duration::from_secs(2),
            ownership_concurrency: 16,
            handoff_reserve: Duration::from_secs(5),
        }
    }

    pub fn with_conservative_recovery(mut self, reason: impl Into<String>) -> Self {
        self.conservative_recovery_reason = Some(reason.into());
        self
    }

    /// The poll interval of one call, spread over ±20 % by its id so that
    /// calls claimed together do not all poll at the same instant. The spread
    /// is a fixed hash of the dispatch id, so one call always gets the same
    /// interval, on every holder.
    pub(crate) fn poll_interval_of(&self, did: &Did) -> Duration {
        let spread = did.0.bytes().fold(0u32, |acc, b| acc.wrapping_mul(31).wrapping_add(u32::from(b))) % 401;
        // 800..=1200 thousandths of the configured interval.
        self.poll_interval.mul_f64(f64::from(800 + spread) / 1000.0)
    }
}

/// Everything the engine reaches the outside through. Cloning copies the
/// `Arc`s only; every actor gets its own clone.
#[derive(Clone)]
pub struct ConnectorPorts {
    /// Wall clock in the same epoch as the dispatch's absolute start deadline.
    pub now: Arc<dyn Fn() -> TimestampMillis + Send + Sync>,
    /// The command stream (hints) and the `disp` documents: claim, resume,
    /// ack, and the per-call holder handle.
    pub queue: Arc<dyn DispatchQueuePort>,
    /// The session inbox: key events are admitted, intermediate events
    /// appended.
    pub inbox: Arc<dyn InboxProducerPort>,
    /// The downstream agents (A2A): start, send input, query, subscribe,
    /// cancel.
    pub agent: Arc<dyn DistAgentClientPort>,
    /// Registration of this process, the list of live Connectors and proof
    /// of death of others: the composition injects `CoordinationStore`.
    pub membership: Arc<dyn MembershipPort>,
    /// Owner records of the command partitions of `pool`: a
    /// `CoordinationStore` built `with_partition_owners(pool)`.
    pub partitions: Arc<dyn ShardLeasePort>,
    /// Reaches another Connector's control endpoint to offer it a partition
    /// on drain (`HttpPeer::connector`).
    pub peers: Arc<dyn DistPeerPort>,
    /// Immutable blobs: large event payloads, and requests or replies the
    /// Worker stored by reference.
    pub blobs: Arc<dyn BlobStorePort>,
    /// The pure rules; normally [`crate::rules::DistConnectorRules`].
    pub rules: Arc<dyn DistConnectorCoreService>,
}

/// Exponential backoff between safe retries: the caller sleeps and retries
/// the same operation in place (200 ms, 400 ms, … up to 5 s by default). Used
/// where nothing else may happen until the operation succeeds, such as a
/// holder write. A fresh value starts again at `backoff_min`.
///
/// Not to be confused with an actor's tick backoff (`Call::retry_after`),
/// which never sleeps: it only makes later ticks skip a remote retry until a
/// point in time, so the actor keeps serving its call meanwhile.
pub(crate) struct Backoff {
    /// The next wait.
    next: Duration,
    /// Cap of `next`.
    max: Duration,
}

impl Backoff {
    pub fn new(config: &ConnectorConfig) -> Self {
        Self {
            next: config.backoff_min,
            max: config.backoff_max,
        }
    }

    /// Sleeps the current wait, then doubles it (up to the cap).
    pub async fn wait(&mut self) {
        tokio::time::sleep(self.next).await;
        self.next = self.next.saturating_mul(2).min(self.max);
    }

    /// Like `wait`, but never sleeps longer than `limit` in one go, so the
    /// caller can do periodic work (a heartbeat) between slices.
    pub async fn wait_at_most(&mut self, limit: Duration) {
        tokio::time::sleep(self.next.min(limit)).await;
        self.next = self.next.saturating_mul(2).min(self.max);
    }
}
