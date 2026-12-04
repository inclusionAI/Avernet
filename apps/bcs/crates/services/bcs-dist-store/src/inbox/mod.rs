//! Durable Inbox admission, consumption and scheduling.
//! All ports share authoritative DocumentCAS state and revision-qualified durable
//! discovery; wake notifications remain optional.
//! See `README.md` for retained data, budgets and Worker integration obligations.

mod admission;
mod append;
mod discovery;
mod closure;
pub use closure::StoreAdmissionControl;
mod consumer;
mod journal;
mod listener;
mod maintenance;
mod producer;
mod progress;
mod scheduling;
mod state;
mod storage;
mod streaming;
mod validation;

pub use listener::{ListenerState, read_listener};
pub use producer::{InboxProducerConfig, StoreInboxProducer};

use bcs_dist_model::TimestampMillis;

/// Wall clock for `active` scores and Inbox ID proposals.
pub trait Clock: Send + Sync {
    fn now(&self) -> TimestampMillis;

    fn unix_micros(&self) -> u64 {
        let micros = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_micros())
            .unwrap_or_default();
        u64::try_from(micros).unwrap_or(u64::MAX)
    }
}

/// The system clock.
#[derive(Debug, Default, Clone, Copy)]
pub struct SystemClock;

impl Clock for SystemClock {
    fn now(&self) -> TimestampMillis {
        let millis = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_millis())
            .unwrap_or_default();
        TimestampMillis(i64::try_from(millis).unwrap_or(i64::MAX))
    }
}
