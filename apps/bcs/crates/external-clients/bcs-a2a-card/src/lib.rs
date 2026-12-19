//! Guarded public AgentCard fetching and validation for BCS.
pub mod card_fetch;
pub use card_fetch::{HttpA2aCardFetcher, guarded_client};
