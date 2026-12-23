//! `BotPolicyServiceImpl` conformance driver.
//!
//! The fixture composes the production constructor over a real
//! `MemoryBotRepo` → authority hook → `BotPolicyCore` chain:
//!
//! ```text
//! BotPolicyServiceImpl::new(registry, authority, policy)
//! ```
//!
//! and drives the shared application contract harness plus the authority
//! cutover scenarios (Owner/Manager, ownership transfers, a count/barrier
//! proxy, cold registrations, restart, tombstone, and infrastructure
//! failures).

#![allow(
    clippy::expect_used,
    reason = "test assertions intentionally fail fast"
)]

use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};

use async_trait::async_trait;
use bcs_app_bot::{BotPolicyServiceImpl, BotServiceConfig, BotServiceImpl};
use bcs_bot::{BotControlPlaneCore, BotCore};
use bcs_bot_store::{MemoryBotRepo, MemoryProviderStore};
use bcs_edge_permission::BotPolicyCore;
use bcs_service_api::application::v1::bot_policy::{
    BotPolicyService, GetBotPolicy, PatchBotPolicy,
};
use bcs_service_api::application::v1::{
    AuthenticatedCaller, AuthenticatedUserIdentity, BotPatch, BotService, GetBot,
    ListMyBots, UpdateBot,
};
use bcs_service_api::core::bot_authority::BotAuthorityCoreService;
use bcs_service_api::core::bot_policy::BotPolicyCoreService;
use bcs_service_api::port::bot_authority::BotAuthorityPort;
use bcs_service_api::port::repo::bot_policy::BotPolicyRepoPort;
use bcs_service_api::port::repo::BotRepoPort;
use bcs_service_api::types::bot_authority::TransferAction;
use bcs_service_api::types::bot_policy::{
    BotPolicyFact, PolicyChange, PolicyWrite,
};
use bcs_service_api::{
    BotCandidateSearchCoreResult, BotCandidateSearchCoreService, BotCandidateSearchMode,
    BotCandidateSearchQuery, BotCapabilities, BotControlPlaneCoreService,
    LegacyBotCandidateSearchCoreResult, ServiceError, ServiceResult,
};
use bcs_test_support::contract::application::bot_policy::bot_policy_service_contract_tests;
use bcs_test_support::contract::bot_transfer_contract::{
    human_mutation, next_mutation_id, transfer_cmd,
};
use bcs_test_support::{authority_hook_for, failing_authority_hook, grant_manager_edge,
    grant_owner_edge};
use bcs_edge_permission::BotAuthorityCoreServiceImpl;

fn human_caller(staff_no: &str) -> AuthenticatedCaller {
    AuthenticatedCaller {
        tenant: Some("tenant-1".into()),
        user: Some(AuthenticatedUserIdentity {
            id: staff_no.into(),
            username: staff_no.into(),
            display_name: None,
            full_name: None,
        }),
        bot: None,
        app: None,
        access_key: None,
    }
}

fn public_caps() -> BotCapabilities {
    BotCapabilities {
        name: Some("fixture bot".into()),
        visibility: "public".into(),
        ..Default::default()
    }
}

struct Fixture {
    repo: Arc<MemoryBotRepo>,
    registry: Arc<BotCore>,
    authority: Arc<BotAuthorityCoreServiceImpl>,
    service: BotPolicyServiceImpl,
    // Holds the per-test persistence root while the fixture lives.
    _temp: tempfile::TempDir,
}

impl Fixture {
    async fn new() -> Self {
        let temp = tempfile::tempdir().expect("temp dir");
        let repo = Arc::new(MemoryBotRepo::with_base_dir(temp.path().to_path_buf()));
        let registry = Arc::new(BotCore::with_repo(repo.clone()));
        let authority = authority_hook_for(repo.clone());
        let policy: Arc<dyn BotPolicyCoreService> = Arc::new(BotPolicyCore::new(repo.clone()));
        let service =
            BotPolicyServiceImpl::new(registry.clone(), authority.clone(), policy);
        Self {
            repo,
            registry,
            authority,
            service,
            _temp: temp,
        }
    }

    /// A public Bot whose registration seeded `allow=true`, with the
    /// current Owner edge granted.
    async fn add_public_bot(&self, bot_id: &str, owner: &str) {
        self.repo
            .register_with_owner_and_token(
                bot_id.to_string(),
                public_caps(),
                owner,
                "token",
            )
            .await
            .expect("register public fixture bot");
        grant_owner_edge(&self.repo, bot_id, owner).await;
    }

    /// A legacy (version 0) registration with `created_by` and NO policy
    /// row: the compatibility fallback owns it only while enabled.
    async fn add_legacy_bot(&self, bot_id: &str, creator: &str) {
        // Simulate a pre-policy disk registration. A fresh register now seeds
        // the policy before the first admission, so it is not a legacy fixture.
        let directory = self._temp.path().join(bot_id);
        std::fs::create_dir_all(&directory).unwrap();
        std::fs::write(directory.join("bot.json"), serde_json::json!({
            "bot_id": bot_id, "registration_env": bcs_config::resolve_env_str(),
            "registered_at": 1, "created_by": creator, "visibility": "public"
        }).to_string()).unwrap();
        self.repo
            .register(bot_id.to_string(), public_caps())
            .await
            .expect("register legacy fixture bot");
        self.repo
            .save_created_by(bot_id, creator, true)
            .await
            .expect("seed legacy creator");
    }
}

fn query(caller: AuthenticatedCaller, bot_id: &str) -> GetBotPolicy {
    GetBotPolicy {
        caller,
        bot_id: bot_id.to_string(),
    }
}

fn patch(caller: AuthenticatedCaller, bot_id: &str, value: bool) -> PatchBotPolicy {
    PatchBotPolicy {
        caller,
        bot_id: bot_id.to_string(),
        allow_public_workflow_usage: value,
    }
}

// ── 7.3: the shared application contract over the real service ──

#[tokio::test]
async fn bot_policy_service_contract_composed() {
    let fx = Fixture::new().await;
    fx.add_public_bot("bot-public", "alice").await;
    grant_manager_edge(&fx.repo, "bot-public", "mallory").await;

    bot_policy_service_contract_tests(
        &fx.service,
        human_caller("alice"),
        human_caller("mallory"),
        "bot-public",
    )
    .await;
}

#[tokio::test]
async fn manager_denial_uses_the_registry_and_never_initializes_a_policy() {
    let fx = Fixture::new().await;
    fx.add_legacy_bot("bot-legacy", "alice").await;
    // The manager has no relation to this legacy subject (and the
    // compatibility fallback is off), so both operations deny.
    let manager = human_caller("mallory");
    assert_eq!(
        fx.service
            .get_policy(query(manager.clone(), "bot-legacy"))
            .await
            .unwrap_err()
            .code(),
        "forbidden"
    );
    assert_eq!(
        fx.service
            .patch_policy(patch(manager, "bot-legacy", false))
            .await
            .unwrap_err()
            .code(),
        "forbidden"
    );
    assert!(
        fx.repo
            .facts(&["bot-legacy".to_string()])
            .await
            .expect("policy facts")
            .is_empty(),
        "a denied request never initializes the policy row"
    );
}

// ── 7.3: the historical version-0 Owner works without `mine` ──

#[tokio::test]
async fn historical_version_zero_owner_is_accepted_only_with_compatibility() {
    let fx = Fixture::new().await;
    fx.add_legacy_bot("bot-legacy", "alice").await;

    // Compatibility disabled (store default): the historical creator is
    // denied and NOTHING is initialized.
    let denied = fx
        .service
        .get_policy(query(human_caller("alice"), "bot-legacy"))
        .await
        .expect_err("strict posture denies version 0");
    assert_eq!(denied.code(), "forbidden");
    assert!(
        fx.repo
            .facts(&["bot-legacy".to_string()])
            .await
            .expect("policy facts")
            .is_empty()
    );

    fx.repo.set_legacy_created_by_fallback(true);

    // Direct call, with NO preceding `mine`: the compatibility contract
    // resolves the historical owner and seeds the policy once.
    let view = fx
        .service
        .get_policy(query(human_caller("alice"), "bot-legacy"))
        .await
        .expect("historical owner reads directly");
    assert_eq!(view.bot_id, "bot-legacy");
    assert!(view.allow_public_workflow_usage);

    let saved = fx
        .service
        .patch_policy(patch(human_caller("alice"), "bot-legacy", false))
        .await
        .expect("historical owner patches directly");
    assert!(!saved.allow_public_workflow_usage);
    assert_eq!(
        fx.service
            .get_policy(query(human_caller("alice"), "bot-legacy"))
            .await
            .expect("saved read"),
        saved
    );
}

// ── 7.5: the authorization follows transfers / cancellation ──

#[tokio::test]
async fn owner_authority_follows_pending_accept_and_cancel() {
    let fx = Fixture::new().await;
    fx.add_public_bot("bot-transfer", "alice").await;
    fx.repo.ensure_human_actor("bob", "bob").await.unwrap();
    fx.repo.ensure_human_actor("carol", "carol").await.unwrap();
    fx.service
        .get_policy(query(human_caller("alice"), "bot-transfer"))
        .await
        .expect("owner read");

    fx.authority
        .change_transfer(transfer_cmd(
            "bot-transfer",
            "bob",
            TransferAction::RequestOrRefresh,
            human_mutation(next_mutation_id(), "alice"),
        ))
        .await
        .expect("request transfer");

    // Pending: the original owner keeps access; the recipient denies.
    fx.service
        .get_policy(query(human_caller("alice"), "bot-transfer"))
        .await
        .expect("old owner reads while pending");
    assert_eq!(
        fx.service
            .patch_policy(patch(human_caller("bob"), "bot-transfer", false))
            .await
            .unwrap_err()
            .code(),
        "forbidden",
        "the pending recipient is not the owner yet"
    );

    fx.authority
        .change_transfer(transfer_cmd(
            "bot-transfer",
            "bob",
            TransferAction::Accept,
            human_mutation(next_mutation_id(), "bob"),
        ))
        .await
        .expect("accept transfer");

    // Accepted: the old owner denies; the new owner reads and writes.
    assert_eq!(
        fx.service
            .get_policy(query(human_caller("alice"), "bot-transfer"))
            .await
            .unwrap_err()
            .code(),
        "forbidden"
    );
    assert!(
        fx.service
            .get_policy(query(human_caller("bob"), "bot-transfer"))
            .await
            .expect("new owner read")
            .allow_public_workflow_usage
    );
    assert!(
        !fx.service
            .patch_policy(patch(human_caller("bob"), "bot-transfer", false))
            .await
            .expect("new owner write")
            .allow_public_workflow_usage
    );

    // Cancellation changes nothing.
    fx.authority
        .change_transfer(transfer_cmd(
            "bot-transfer",
            "carol",
            TransferAction::RequestOrRefresh,
            human_mutation(next_mutation_id(), "bob"),
        ))
        .await
        .expect("request second transfer");
    fx.authority
        .change_transfer(transfer_cmd(
            "bot-transfer",
            "carol",
            TransferAction::Cancel,
            human_mutation(next_mutation_id(), "bob"),
        ))
        .await
        .expect("cancel second transfer");
    fx.service
        .get_policy(query(human_caller("bob"), "bot-transfer"))
        .await
        .expect("owner unchanged after cancel");
    assert_eq!(
        fx.service
            .get_policy(query(human_caller("carol"), "bot-transfer"))
            .await
            .unwrap_err()
            .code(),
        "forbidden"
    );
}

// ── 7.5: one `require_owner` per request, even across a transfer ──

#[derive(Default)]
struct CountingAuthority {
    inner: Option<Arc<dyn BotAuthorityPort>>,
    require_owner_calls: AtomicUsize,
}

#[async_trait]
impl BotAuthorityPort for CountingAuthority {
    async fn role(
        &self,
        user_id: &str,
        bot_id: &str,
    ) -> ServiceResult<Option<bcs_service_api::types::bot_authority::BotAccessRelation>> {
        self.inner.as_ref().expect("inner").role(user_id, bot_id).await
    }

    async fn roles_for(
        &self,
        queries: &[bcs_service_api::types::bot_authority::BotRoleQuery],
    ) -> ServiceResult<Vec<Option<bcs_service_api::types::bot_authority::BotAccessRelation>>> {
        self.inner.as_ref().expect("inner").roles_for(queries).await
    }

    async fn can_manage(&self, user_id: &str, bot_id: &str) -> ServiceResult<bool> {
        self.inner.as_ref().expect("inner").can_manage(user_id, bot_id).await
    }

    async fn require_owner(&self, user_id: &str, bot_id: &str) -> ServiceResult<()> {
        self.require_owner_calls.fetch_add(1, Ordering::SeqCst);
        self.inner.as_ref().expect("inner").require_owner(user_id, bot_id).await
    }

    async fn require_manage(&self, user_id: &str, bot_id: &str) -> ServiceResult<()> {
        self.inner.as_ref().expect("inner").require_manage(user_id, bot_id).await
    }

    async fn ownerships_for(
        &self,
        bot_ids: &[String],
    ) -> ServiceResult<Vec<Option<bcs_service_api::types::bot_authority::BotOwnershipView>>> {
        self.inner.as_ref().expect("inner").ownerships_for(bot_ids).await
    }
}

struct PausingPolicy {
    inner: Arc<dyn BotPolicyCoreService>,
    entered: Arc<tokio::sync::Semaphore>,
    release: Arc<tokio::sync::Semaphore>,
}

#[async_trait]
impl BotPolicyCoreService for PausingPolicy {
    async fn facts(&self, ids: &[String]) -> ServiceResult<Vec<BotPolicyFact>> {
        self.inner.facts(ids).await
    }

    async fn blocking(&self, ids: &[String]) -> ServiceResult<Vec<String>> {
        self.inner.blocking(ids).await
    }

    async fn registration_epoch(&self, id: &str) -> ServiceResult<u64> {
        self.inner.registration_epoch(id).await
    }

    async fn ensure_at(&self, id: &str, epoch: u64) -> ServiceResult<PolicyWrite> {
        self.inner.ensure_at(id, epoch).await
    }

    async fn save_at(&self, change: &PolicyChange, epoch: u64) -> ServiceResult<PolicyWrite> {
        self.entered.add_permits(1);
        self.release
            .acquire()
            .await
            .expect("release permit")
            .forget();
        self.inner.save_at(change, epoch).await
    }
}

#[tokio::test]
async fn one_owner_check_authorizes_a_patch_even_across_acceptance() {
    let fx = Fixture::new().await;
    fx.add_public_bot("bot-barrier", "alice").await;
    fx.repo.ensure_human_actor("bob", "bob").await.unwrap();
    fx.service
        .get_policy(query(human_caller("alice"), "bot-barrier"))
        .await
        .expect("seed the policy");

    let counting = Arc::new(CountingAuthority {
        inner: Some(fx.authority.clone()),
        require_owner_calls: AtomicUsize::new(0),
    });
    let entered = Arc::new(tokio::sync::Semaphore::new(0));
    let release = Arc::new(tokio::sync::Semaphore::new(0));
    let policy: Arc<dyn BotPolicyCoreService> = Arc::new(PausingPolicy {
        inner: Arc::new(BotPolicyCore::new(fx.repo.clone())),
        entered: entered.clone(),
        release: release.clone(),
    });
    let service = Arc::new(BotPolicyServiceImpl::new(
        fx.registry.clone(),
        counting.clone(),
        policy,
    ));

    let task = {
        let service = service.clone();
        tokio::spawn(async move {
            service
                .patch_policy(patch(human_caller("alice"), "bot-barrier", false))
                .await
        })
    };

    // The request is already authorized and paused immediately before save.
    entered.acquire().await.expect("entered").forget();
    fx.authority
        .change_transfer(transfer_cmd(
            "bot-barrier",
            "bob",
            TransferAction::RequestOrRefresh,
            human_mutation(next_mutation_id(), "alice"),
        ))
        .await
        .expect("request transfer");
    fx.authority
        .change_transfer(transfer_cmd(
            "bot-barrier",
            "bob",
            TransferAction::Accept,
            human_mutation(next_mutation_id(), "bob"),
        ))
        .await
        .expect("accept transfer");
    release.add_permits(1);

    let saved = task
        .await
        .expect("patch task")
        .expect("the already-authorized patch completes");
    assert!(!saved.allow_public_workflow_usage);
    assert_eq!(
        counting.require_owner_calls.load(Ordering::SeqCst),
        1,
        "PATCH consults require_owner exactly once"
    );

    // Each GET — including one that already finds a materialized policy and
    // one that denies — consults require_owner exactly once as well.
    service
        .get_policy(query(human_caller("bob"), "bot-barrier"))
        .await
        .expect("new owner read");
    assert_eq!(counting.require_owner_calls.load(Ordering::SeqCst), 2);
    assert_eq!(
        service
            .get_policy(query(human_caller("alice"), "bot-barrier"))
            .await
            .unwrap_err()
            .code(),
        "forbidden"
    );
    assert_eq!(counting.require_owner_calls.load(Ordering::SeqCst), 3);
}

#[tokio::test]
async fn authorized_patch_cannot_cross_provider_reactivation() {
    use bcs_bot_store::provider::MemoryBotProviderStore;
    use bcs_service_api::bot_provider::{BotConnectionMode, BotProviderRecord};
    use bcs_service_api::core::provider::{ProviderRetire, ProviderRetireBranch};
    use bcs_service_api::port::repo::bot_provider::BotProviderRepoPort;
    use bcs_service_api::types::bot_authority::{AuthorityActor, AuthorityMutation, OwnershipInitialization};

    let fx = Fixture::new().await;
    let store = MemoryBotProviderStore::new(fx.repo.clone(), Arc::new(MemoryProviderStore::new()));
    let record = BotProviderRecord {
        bot_uuid: "same-id".into(), provider_id: "p".into(), provider_bot_ref: "ref".into(),
        connection_mode: BotConnectionMode::Plugin, webhook_url: None, is_deleted: false,
    };
    let mutation = || AuthorityMutation {
        mutation_id: next_mutation_id(), actor: AuthorityActor::Provider { provider_id: "p".into() },
    };
    let init = |owner: &str| OwnershipInitialization {
        owner_user_id: owner.into(), initial_manager_user_ids: vec![], mutation: mutation(),
    };
    let caps = BotCapabilities { visibility: "protected".into(), ..public_caps() };
    store.create_provider_admin_bot_with_ownership(
        record.clone(), caps.clone(), "alice", "first", init("alice"),
    ).await.expect("register");
    let entered = Arc::new(tokio::sync::Semaphore::new(0));
    let release = Arc::new(tokio::sync::Semaphore::new(0));
    let service = BotPolicyServiceImpl::new(fx.registry.clone(), fx.authority.clone(), Arc::new(PausingPolicy {
        inner: Arc::new(BotPolicyCore::new(fx.repo.clone())), entered: entered.clone(), release: release.clone(),
    }));
    let task = tokio::spawn(async move {
        service.patch_policy(patch(human_caller("alice"), "same-id", true)).await
    });
    tokio::time::timeout(std::time::Duration::from_secs(5), entered.acquire()).await
        .expect("authorized request reached save").expect("permit").forget();
    store.retire_with_authority(ProviderRetire {
        provider_id: "p".into(), bot_id: "same-id".into(), provider_bot_ref: "ref".into(),
        mutation: mutation(), expected_branch: ProviderRetireBranch::Metadata,
    }).await.expect("retire");
    store.restore_provider_bot_with_ownership(record, caps, "bob", "second", init("bob"))
        .await.expect("reactivate");
    release.add_permits(1);
    let result = task.await.expect("patch task");
    assert!(!fx.service.get_policy(query(human_caller("bob"), "same-id")).await
        .expect("new owner reads initial value").allow_public_workflow_usage);
    assert_eq!(result.expect_err("old registration").code(), "conflict");
}

// ── 7.5: cold registration / restart / tombstone / failures ──

#[tokio::test]
async fn cold_registration_keeps_authority_but_restart_does_not_restore_it() {
    let temp = tempfile::tempdir().expect("temp dir");
    let first = Arc::new(MemoryBotRepo::with_base_dir(temp.path().to_path_buf()));
    let first_authority = authority_hook_for(first.clone());
    first
        .register_with_owner_and_token(
            "bot-cold".to_string(),
            public_caps(),
            "alice",
            "token",
        )
        .await
        .expect("register bot");
    grant_owner_edge(&first, "bot-cold", "alice").await;
    let first_policy: Arc<dyn BotPolicyCoreService> = Arc::new(BotPolicyCore::new(first.clone()));
    let first_registry = Arc::new(BotCore::with_repo(first.clone()));
    let first_service = BotPolicyServiceImpl::new(
        first_registry,
        first_authority.clone(),
        first_policy,
    );
    first_service
        .get_policy(query(human_caller("alice"), "bot-cold"))
        .await
        .expect("initialize policy on the first process");

    let snapshot = first.authority_state().read().await.clone();

    // Same durable root, no live registration: a cold registration keeps
    // the in-process authority grant and can GET/PATCH.
    let second = Arc::new(MemoryBotRepo::with_base_dir(temp.path().to_path_buf()));
    *second.authority_state().write().await = snapshot;
    second.ensure_human_actor("alice", "alice").await.unwrap();
    let second_authority = authority_hook_for(second.clone());
    let second_policy: Arc<dyn BotPolicyCoreService> = Arc::new(BotPolicyCore::new(second.clone()));
    let second_registry = Arc::new(BotCore::with_repo(second.clone()));
    let second_service = BotPolicyServiceImpl::new(
        second_registry,
        second_authority,
        second_policy,
    );
    assert!(
        second_service
            .get_policy(query(human_caller("alice"), "bot-cold"))
            .await
            .expect("cold registration read")
            .allow_public_workflow_usage
    );
    assert!(
        !second_service
            .patch_policy(patch(human_caller("alice"), "bot-cold", false))
            .await
            .expect("cold registration write")
            .allow_public_workflow_usage
    );

    // A true restart over the same files restores the SAVED policy but
    // NEVER authority from the file: the request is denied 403.
    let restarted = Arc::new(MemoryBotRepo::with_base_dir(temp.path().to_path_buf()));
    let restarted_authority = authority_hook_for(restarted.clone());
    let restarted_policy: Arc<dyn BotPolicyCoreService> =
        Arc::new(BotPolicyCore::new(restarted.clone()));
    let restarted_registry = Arc::new(BotCore::with_repo(restarted));
    let restarted_service = BotPolicyServiceImpl::new(
        restarted_registry,
        restarted_authority,
        restarted_policy,
    );
    let denied = restarted_service
        .get_policy(query(human_caller("alice"), "bot-cold"))
        .await
        .expect_err("restart restores no management authority");
    assert_eq!(denied.code(), "forbidden");
}

#[tokio::test]
async fn tombstoned_bot_is_not_found() {
    let fx = Fixture::new().await;
    fx.add_public_bot("bot-gone", "alice").await;
    fx.service
        .get_policy(query(human_caller("alice"), "bot-gone"))
        .await
        .expect("live read");

    assert!(fx.repo.soft_delete("bot-gone").await);
    assert_eq!(
        fx.service
            .get_policy(query(human_caller("alice"), "bot-gone"))
            .await
            .unwrap_err()
            .code(),
        "bot_not_found"
    );
    assert_eq!(
        fx.service
            .patch_policy(patch(human_caller("alice"), "bot-gone", true))
            .await
            .unwrap_err()
            .code(),
        "bot_not_found"
    );
}

#[tokio::test]
async fn human_target_is_an_invalid_bot_kind() {
    let fx = Fixture::new().await;
    fx.repo.ensure_human_actor("alice", "alice").await.unwrap();

    let error = fx
        .service
        .patch_policy(patch(human_caller("bob"), "human_alice", true))
        .await
        .expect_err("Human rows are not policy targets");
    assert_eq!(error.code(), "invalid_bot_kind");
}

#[tokio::test]
async fn storage_and_authority_failures_are_internal_errors() {
    let fx = Fixture::new().await;
    fx.add_public_bot("bot-fail", "alice").await;

    struct FailingPolicy;
    #[async_trait]
    impl BotPolicyCoreService for FailingPolicy {
        async fn facts(&self, _ids: &[String]) -> ServiceResult<Vec<BotPolicyFact>> {
            Err(ServiceError::InternalError("unavailable".into()))
        }
        async fn blocking(&self, _ids: &[String]) -> ServiceResult<Vec<String>> {
            Err(ServiceError::InternalError("unavailable".into()))
        }
        async fn registration_epoch(&self, _id: &str) -> ServiceResult<u64> {
            Err(ServiceError::InternalError("unavailable".into()))
        }
        async fn ensure_at(&self, _id: &str, _: u64) -> ServiceResult<PolicyWrite> {
            Err(ServiceError::InternalError("unavailable".into()))
        }
        async fn save_at(&self, _change: &PolicyChange, _: u64) -> ServiceResult<PolicyWrite> {
            Err(ServiceError::InternalError("unavailable".into()))
        }
    }

    let storage_failure = BotPolicyServiceImpl::new(
        fx.registry.clone(),
        fx.authority.clone(),
        Arc::new(FailingPolicy),
    );
    assert_eq!(
        storage_failure
            .get_policy(query(human_caller("alice"), "bot-fail"))
            .await
            .unwrap_err()
            .code(),
        "internal_error"
    );
    assert_eq!(
        storage_failure
            .patch_policy(patch(human_caller("alice"), "bot-fail", false))
            .await
            .unwrap_err()
            .code(),
        "internal_error"
    );

    let authority_failure = BotPolicyServiceImpl::new(
        fx.registry.clone(),
        failing_authority_hook(),
        Arc::new(BotPolicyCore::new(fx.repo.clone())),
    );
    assert_eq!(
        authority_failure
            .get_policy(query(human_caller("alice"), "bot-fail"))
            .await
            .unwrap_err()
            .code(),
        "internal_error"
    );
}

// ── Ordinary Bot operations never touch the policy repository ──

struct RecordingPolicyRepo {
    inner: Arc<MemoryBotRepo>,
    calls: AtomicUsize,
}

impl RecordingPolicyRepo {
    fn new(inner: Arc<MemoryBotRepo>) -> Self {
        Self {
            inner,
            calls: AtomicUsize::new(0),
        }
    }

    fn calls(&self) -> usize {
        self.calls.load(Ordering::SeqCst)
    }
}

#[async_trait]
impl BotPolicyRepoPort for RecordingPolicyRepo {
    async fn facts(&self, ids: &[String]) -> ServiceResult<Vec<BotPolicyFact>> {
        self.calls.fetch_add(1, Ordering::SeqCst);
        self.inner.facts(ids).await
    }

    async fn registration_epoch(&self, id: &str) -> ServiceResult<u64> {
        self.calls.fetch_add(1, Ordering::SeqCst);
        self.inner.registration_epoch(id).await
    }

    async fn ensure_at(&self, id: &str, epoch: u64) -> ServiceResult<PolicyWrite> {
        self.calls.fetch_add(1, Ordering::SeqCst);
        self.inner.ensure_at(id, epoch).await
    }

    async fn save_at(&self, change: &PolicyChange, epoch: u64) -> ServiceResult<PolicyWrite> {
        self.calls.fetch_add(1, Ordering::SeqCst);
        self.inner.save_at(change, epoch).await
    }
}

struct StubCandidateSearch;

#[async_trait]
impl BotCandidateSearchCoreService for StubCandidateSearch {
    async fn search_candidates(
        &self,
        _query: BotCandidateSearchQuery,
    ) -> ServiceResult<BotCandidateSearchCoreResult> {
        Ok(BotCandidateSearchCoreResult {
            hits: Vec::new(),
            mode: BotCandidateSearchMode::NameFallback,
        })
    }

    async fn search_candidates_for_legacy(
        &self,
        _query: BotCandidateSearchQuery,
    ) -> ServiceResult<LegacyBotCandidateSearchCoreResult> {
        Ok(LegacyBotCandidateSearchCoreResult {
            result: BotCandidateSearchCoreResult {
                hits: Vec::new(),
                mode: BotCandidateSearchMode::NameFallback,
            },
            recommend_response: None,
        })
    }
}

/// The ordinary Bot application path is composed over the SAME
/// store, while the dedicated policy use cases are the ONLY consumer of
/// the recording `BotPolicyRepoPort`. The test first proves the recording
/// instrument is live (the dedicated GET and PATCH increment it), then
/// drives ordinary Bot GET/PATCH/mine through the real app-service layer
/// and requires that the count does not move. A future change that wires
/// the policy repo/core into the ordinary path therefore fails this test.
#[tokio::test]
async fn ordinary_bot_get_patch_and_mine_never_touch_the_policy_repo() {
    let fx = Fixture::new().await;
    fx.add_public_bot("bot-ordinary", "alice").await;

    // The ONLY policy consumer in this composition is the dedicated
    // policy service, over the recording port.
    let recording = Arc::new(RecordingPolicyRepo::new(fx.repo.clone()));
    let dedicated = BotPolicyServiceImpl::new(
        fx.registry.clone(),
        fx.authority.clone(),
        Arc::new(BotPolicyCore::new(recording.clone())),
    );

    // Negative control: the instrument is live and counts both read and
    // write traffic when the dedicated surface actually uses it.
    assert!(
        dedicated
            .get_policy(query(human_caller("alice"), "bot-ordinary"))
            .await
            .expect("dedicated policy read")
            .allow_public_workflow_usage
    );
    assert_eq!(recording.calls(), 2, "GET snapshots the registration then reads policy");
    assert!(
        !dedicated
            .patch_policy(patch(human_caller("alice"), "bot-ordinary", false))
            .await
            .expect("dedicated policy write")
            .allow_public_workflow_usage
    );
    assert_eq!(recording.calls(), 4, "PATCH snapshots the registration then saves policy");
    let before_ordinary = recording.calls();

    // The ordinary app-service composition: same store, no policy
    // argument exists in `BotServiceImpl::new`.
    let providers = Arc::new(MemoryProviderStore::new());
    let control_plane: Arc<dyn BotControlPlaneCoreService> =
        Arc::new(BotControlPlaneCore::new(
            fx.repo.clone(),
            providers.clone(),
            providers,
        ));
    let service = BotServiceImpl::new(
        control_plane,
        fx.registry.clone(),
        Arc::new(bcs_test_support::NoopConnectService),
        Arc::new(StubCandidateSearch),
        BotServiceConfig {
            env: bcs_config::resolve_env_str(),
        },
    )
    .with_bot_authority_hook(fx.authority.clone());

    service
        .get(GetBot {
            caller: human_caller("stranger"),
            bot_id: "bot-ordinary".into(),
        })
        .await
        .expect("ordinary Bot GET stays a read");
    service
        .update(UpdateBot {
            caller: human_caller("alice"),
            bot_id: "bot-ordinary".into(),
            patch: BotPatch {
                name: Some("Renamed".into()),
                ..Default::default()
            },
        })
        .await
        .expect("ordinary Bot PATCH");
    service
        .list_mine(ListMyBots {
            caller: human_caller("alice"),
            kind: None,
            name: None,
            status: None,
            reachability: None,
            offset: 0,
            limit: 50,
        })
        .await
        .expect("mine stays unchanged");

    assert_eq!(
        recording.calls(),
        before_ordinary,
        "ordinary Bot GET, PATCH, and mine add no policy repository calls"
    );
}
