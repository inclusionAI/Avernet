//! BCS fusion service implementations.
//!
//! Provides a local fallback implementation and a BCSFuse-backed implementation.

pub mod core;

pub use core::{
    FuseBackedFusionService, FuseClientLifecycle, FuseClientService, FuseWorkerProfileService, LlmClient,
    LocalFusionService, build_participant_id, build_sync_request, delete_worker_with_retry,
    load_bot_context, normalize_worker_id, sync_worker_availability_with_retry,
    sync_worker_with_retry, AvailabilitySyncOutcome,
};

pub use core::card_sync::{CardChangeQueue, FuseCardSyncLifecycle};
pub use core::http_fuse_card_catalog_write::HttpFuseCardCatalogWritePort;
pub use core::card_worker_profiles::FuseCardWorkerProfileService;
