//! Provider-independent Worker membership, ownership, recovery and graceful drain.
//! The embedding processor owns reducer execution and persisted-effect replay;
//! coordination never invents their completion from a successful owner update.
#[cfg(test)]
extern crate self as bcs_dist_worker;
mod config;
mod control;
mod processor;
mod recovery;
mod wake;
mod runtime;
mod ownership_scan;
pub use config::{HrwIdentity, MAX_EXECUTION_SHARDS, WorkerConfig, rank_candidates};
pub use runtime::{CheckpointInitializer, WorkerRuntime};

mod drain;

pub use processor::{ProcessorConfig, ProcessorObservations, ProcessorPorts, WorkerProcessor};

mod processor_runtime;

mod rebuilding_feed;
mod scan_resources;

pub mod supervisor;

mod admission;
pub use admission::WorkerTaskAdmission;
mod output;
pub use output::WorkerOutputReader;

mod runner_registry;
pub use runner_registry::RunnerRegistry;

mod target_runners;
pub use target_runners::TargetRunners;

mod node_history;
