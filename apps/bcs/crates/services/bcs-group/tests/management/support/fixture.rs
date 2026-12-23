use super::*;

use bcs_edge_permission_store::memory::{MemoryEdgeGrantStore, MemoryPermissionProfileStore};
use bcs_service_api::core::bot_policy::BotPolicyCoreService;
use bcs_service_api::port::repo::{EdgeGrantRepoPort, PermissionProfileRepoPort};
use bcs_service_api::types::bot_policy::{
    initial_usage, BotPolicyFact, PolicyChange, PolicyWrite,
};

/// Explicit, independent public-Group policy table for management tests.
///
/// It is a real policy source: a missing entry blocks exactly like a missing
/// persisted row, so tests can express `public + denied` and
/// `private/protected + granted` without any blanket allow.
#[derive(Default)]
pub(super) struct TestBotPolicy {
    values: RwLock<HashMap<String, bool>>,
}

impl TestBotPolicy {
    fn seed(&self, bot_uuid: &str, visibility: &str) {
        self.values
            .write()
            .unwrap()
            .insert(bot_uuid.to_string(), initial_usage(visibility));
    }

    pub(super) fn set(&self, bot_uuid: &str, granted: bool) {
        self.values
            .write()
            .unwrap()
            .insert(bot_uuid.to_string(), granted);
    }
}

#[async_trait]
impl BotPolicyCoreService for TestBotPolicy {
    async fn facts(&self, ids: &[String]) -> ServiceResult<Vec<BotPolicyFact>> {
        let values = self.values.read().unwrap();
        Ok(ids
            .iter()
            .filter_map(|id| {
                values.get(id).map(|granted| BotPolicyFact {
                    id: id.clone(),
                    granted: *granted,
                })
            })
            .collect())
    }

    async fn blocking(&self, ids: &[String]) -> ServiceResult<Vec<String>> {
        let facts = self.facts(ids).await?;
        Ok(bcs_service_api::types::bot_policy::blocking_ids(ids, &facts))
    }

    async fn registration_epoch(&self, _: &str) -> ServiceResult<u64> {
        Ok(0)
    }

    async fn ensure_at(&self, id: &str, _: u64) -> ServiceResult<PolicyWrite> {
        Ok(self
            .values
            .read()
            .unwrap()
            .get(id)
            .map_or(PolicyWrite::Missing, |granted| PolicyWrite::Saved(*granted)))
    }

    async fn save_at(&self, change: &PolicyChange, _: u64) -> ServiceResult<PolicyWrite> {
        self.set(&change.id, change.value);
        Ok(PolicyWrite::Saved(change.value))
    }
}

pub(super) struct Fixture {
    pub(super) group: Arc<GroupStore>,
    registry: Arc<FakeRegistry>,
    profiles: Arc<dyn PermissionProfileRepoPort>,
    grants: Arc<dyn EdgeGrantRepoPort>,
    pub(super) relation: Arc<FakeRelationCoreService>,
    provider_downlink_bots: Arc<RwLock<HashSet<String>>>,
    /// The explicit public-Group policy source for every service instance.
    policy: Arc<TestBotPolicy>,
    /// The authority chain backing the control
    /// legs (rows 14/15/16): a LAZY-seed live hook
    /// whose owner edges the sync `with_bot`
    /// builder enqueues.
    authority: Arc<bcs_test_support::LazySeedAuthorityHook>,
}

impl Fixture {
    pub(super) fn new() -> Self {
        let profiles = Arc::new(MemoryPermissionProfileStore::new());
        Self::with_edge_stores(
            profiles.clone(),
            Arc::new(MemoryEdgeGrantStore::new(profiles)),
        )
    }

    pub(super) fn with_edge_stores(
        profiles: Arc<dyn PermissionProfileRepoPort>,
        grants: Arc<dyn EdgeGrantRepoPort>,
    ) -> Self {
        Self {
            group: Arc::new(GroupStore::new()),
            registry: Arc::new(FakeRegistry::default()),
            grants,
            profiles,
            relation: Arc::new(FakeRelationCoreService::default()),
            provider_downlink_bots: Arc::new(RwLock::new(HashSet::new())),
            policy: Arc::new(TestBotPolicy::default()),
            authority: bcs_test_support::lazy_authority_chain().hook,
        }
    }

    pub(super) fn service_with_limits(
        &self,
        max_group_members: usize,
        max_groups_as_driver: usize,
        max_groups_as_member: usize,
    ) -> GroupManagement {
        self.service_with_limits_and_session(
            max_group_members,
            max_groups_as_driver,
            max_groups_as_member,
            Arc::new(StaticSessionManagement::new(test_session(
                "group-under-test:abcdef12",
                "group-under-test",
                Vec::new(),
            ))),
        )
    }

    pub(super) fn service_with_limits_and_session(
        &self,
        max_group_members: usize,
        max_groups_as_driver: usize,
        max_groups_as_member: usize,
        session_management: Arc<StaticSessionManagement>,
    ) -> GroupManagement {
        GroupManagement::new(
            self.group.clone(),
            self.registry.clone(),
            self.grants.clone(),
            self.relation.clone(),
            GroupConfig {
                max_group_members,
                max_groups_as_driver,
                max_groups_as_member,
                relation_env: "dev".to_string(),
            },
            session_management.clone(),
            Arc::new(NoopSystemMessageService),
        )
        .with_bot_authority(self.authority.clone())
        .with_bot_runtime(Arc::new(FakeBotRuntimeConnectionService {
            provider_downlink_bots: self.provider_downlink_bots.clone(),
        }))
        .with_session_authorization(session_management)
        .with_bot_policy(self.policy.clone())
    }

    pub(super) fn service_with_system_message(
        &self,
        system_message: Arc<dyn SystemMessageService>,
    ) -> GroupManagement {
        let session_management = Arc::new(StaticSessionManagement::new(test_session(
            "group-under-test:abcdef12",
            "group-under-test",
            Vec::new(),
        )));
        GroupManagement::new(
            self.group.clone(),
            self.registry.clone(),
            self.grants.clone(),
            self.relation.clone(),
            GroupConfig {
                max_group_members: 5,
                max_groups_as_driver: 10,
                max_groups_as_member: 10,
                relation_env: "dev".to_string(),
            },
            session_management.clone(),
            system_message,
        )
        .with_bot_authority(self.authority.clone())
        .with_bot_runtime(Arc::new(FakeBotRuntimeConnectionService {
            provider_downlink_bots: self.provider_downlink_bots.clone(),
        }))
        .with_session_authorization(session_management)
        .with_bot_policy(self.policy.clone())
    }

    pub(super) fn with_bot(
        self,
        bot_uuid: &str,
        name: &str,
        visibility: &str,
        created_by: Option<&str>,
    ) -> Self {
        self.registry
            .insert(bot(bot_uuid, name, visibility, created_by));
        // Seed the policy once from the registration visibility; tests may
        // override it afterwards with `with_policy`.
        self.policy.seed(bot_uuid, visibility);
        // Rows 14/15/16: the CURRENT owner edge
        // replaces the historical `created_by`.
        if let Some(owner) = created_by {
            self.authority.seed_owner(bot_uuid, owner);
        }
        self
    }

    pub(super) fn with_policy(self, bot_uuid: &str, granted: bool) -> Self {
        self.policy.set(bot_uuid, granted);
        self
    }

    pub(super) fn with_hidden_bot(self, bot_uuid: &str, visibility: &str) -> Self {
        let mut hidden = bot(bot_uuid, bot_uuid, visibility, None);
        hidden.status = bcs_service_api::ActorStatus::Hidden;
        self.registry.insert(hidden);
        self.policy.seed(bot_uuid, visibility);
        self
    }

    pub(super) fn with_human(self, actor_id: &str, name: &str) -> Self {
        self.registry.insert(human(actor_id, name));
        self
    }

    pub(super) fn with_provider_downlink_bot(
        self,
        bot_uuid: &str,
        name: &str,
        visibility: &str,
        created_by: Option<&str>,
    ) -> Self {
        self.registry
            .insert(bot(bot_uuid, name, visibility, created_by));
        self.policy.seed(bot_uuid, visibility);
        if let Some(owner) = created_by {
            self.authority.seed_owner(bot_uuid, owner);
        }
        self.provider_downlink_bots
            .write()
            .unwrap()
            .insert(bot_uuid.to_string());
        self
    }

    pub(super) async fn with_friendship(self, a: &str, b: &str) -> Self {
        bcs_test_support::friend_edges::seed_friendship(
            self.profiles.as_ref(), self.grants.as_ref(), a, b, "dev",
        ).await;
        self
    }
}
