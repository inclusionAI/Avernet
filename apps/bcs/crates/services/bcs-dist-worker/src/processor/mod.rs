//! Worker execution policy. Storage and pure Runner boundaries stay injected.
mod cancel_fence;
mod capacity;
mod commit;
mod context;
mod decision;
mod effects;
mod encoding;
mod lifecycle;
mod references;
mod terminal_output;
mod transitions;

#[cfg(test)]
mod capacity_tests;
#[cfg(test)]
#[path = "tests/reference_tests.rs"]
mod reference_tests;
#[cfg(test)]
mod tests;

mod acquisition;
mod admin;
mod control;
mod diagnostics;
mod drive;
mod engine;
mod events;
mod observations;
mod timing;
mod prepare;
mod replay;
mod risk;
mod thinking;
pub use engine::{ProcessorConfig, ProcessorPorts, WorkerProcessor};
pub use observations::ProcessorObservations;
