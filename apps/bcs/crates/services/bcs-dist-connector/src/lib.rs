//! Connector engine of the distributed executor plane.
//!
//! The Connector makes the downstream A2A calls (one call = one dispatch) and
//! reports agent events to the session's inbox. This crate holds the rules and
//! the engine; it reaches storage and agents only through ports
//! ([`ConnectorPorts`]), so the same code runs against the local and the
//! production stores.
//!
//! # How it fits together
//!
//! ```text
//! command stream hint ("look at disp:<did>")
//!        │
//!        ▼
//! engine: receive → claim → ack          (one engine per Connector process)
//!        │ Acquired: spawn one actor      OwnedByMe: poke the live actor
//!        ▼
//! actor (Call): run → drive → follow loop (one tokio task per held call)
//!        │ tick every ~1.5 s, or at once on a poke
//!        ▼
//! disp document (replies, cancels) ⇄ agent (A2A) → inbox (agent events)
//! ```
//!
//! - The **engine** reads hints from the command stream, claims the dispatch
//!   they name, and acks the hint once the claim decision is made (B2). A
//!   claim that wins makes this process the **holder** of the call and starts
//!   one **actor** for it.
//! - Each command **partition** has one owner Connector (`engine::partitions`):
//!   the engine reads only the partitions it owns, and its claims carry the
//!   ownership as proof, which lets it take a call over from any former
//!   holder. On drain, calls stop at a safe point and each partition is
//!   handed to a peer.
//! - The **actor** (`Call`, private module `call`) owns that one call for one
//!   holder generation: it sends the start, follows the remote task, reports
//!   events, forwards human replies and carries out cancels until the call
//!   ends or another generation takes it.
//! - A **tick** is the actor's periodic re-read of its `disp` document; it is
//!   how the holder learns of replies and cancels (B14). A **poke** is the
//!   engine asking a live actor to tick now, because a hint for its call
//!   arrived.
//!
//! When an entire runtime is retired, [`ConnectorEngine::quiesce_and_retire`]
//! stops claims and actors and retires membership without a peer handoff. A
//! host that loses store access can cancel a scoped drain and call
//! [`ConnectorEngine::abort`] to stop local tasks without issuing store I/O.
//! [`ConnectorConfig::with_conservative_recovery`] opts into resolving a
//! previously held `Claimed` dispatch as potentially sent. It uses the same
//! request identity and capability checks as `Sending`. A recovered start
//! that cannot be safely resolved admits a terminal error with the configured
//! reason before marking the dispatch failed.
//!
//! The command feed recreates a missing consumer group from the start of the
//! retained stream. Earlier hints remain safe to replay because each claim
//! checks the durable dispatch. Stream retention bounds replay.
//!
//! Renewal ticks skip missed intervals rather than bursting after slow IO.
//! Controlled `membership_latency` tests cover slow reads, slow hint batches,
//! transient renewal errors and an in-flight claim during drain. They measure
//! scheduling, not provider outage timing or pool capacity.
//!
//! # Where to start reading
//!
//! 1. [`engine`]: the main loop (receive → claim → ack), drain and snapshot;
//!    `engine/partitions.rs`: partition ownership and handoff.
//! 2. `call.rs`: the actor's life (`run`, `drive`, `follow`, `tick`).
//! 3. `send.rs` (start, resolve an uncertain start, re-attach),
//!    `control.rs` (replies and cancels), `context.rs` (durable bindings and
//!    direct Message replay), `report.rs` (events to the inbox).
//! 4. [`rules`]: the pure decisions (`DistConnectorCoreService`), testable
//!    without any store or agent.
//!
//! Other modules:
//! - [`identity`]: stable request, input and interaction ids (re-exported
//!   from `bcs_dist_encoding::connector`).
//! - [`config`]: settings and ports.
//!
//! The per-call actor lives in the private modules `call`, `send`, `control`, `context`
//! and `report`; they all add methods to the one `Call` type.

mod call;
mod context;
mod control;
mod report;
mod send;

pub mod config;
pub mod engine;
pub mod identity;
pub mod observer;
pub mod rules;

pub use config::{ConnectorConfig, ConnectorPorts};
pub use engine::ConnectorEngine;
pub use observer::{observe_outbound, observe_resolution};
