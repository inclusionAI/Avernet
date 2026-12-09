//! Rule 25 driver: runs the `PermissionProfileRepoPort` conformance suite
//! against the in-memory Bot repo seen through
//! [`WeakMemoryPermissionProfileRepo`].
//!
//! The weak repo is the cycle-breaking delegate the in-memory composition
//! uses between `MemoryBotRepo` and the shared edge store; this entry proves
//! it satisfies the same port contract as the direct stores (D12 default
//! profile seeding, idempotency and revision upserts).

use std::sync::Arc;

use bcs_bot_store::MemoryBotRepo;
use bcs_bot_store::WeakMemoryPermissionProfileRepo;
use bcs_test_support::contract::repo::permission_profile_repo_port_contract_tests;

#[tokio::test]
async fn permission_profile_repo_contract_weak_memory_view() {
    let repo = Arc::new(MemoryBotRepo::new());
    let view = WeakMemoryPermissionProfileRepo::new(&repo);
    permission_profile_repo_port_contract_tests(&view, "test").await;
}
