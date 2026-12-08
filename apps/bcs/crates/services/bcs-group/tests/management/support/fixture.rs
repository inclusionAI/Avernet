use super::*;

use bcs_edge_permission_store::memory::{MemoryEdgeGrantStore, MemoryPermissionProfileStore};
use bcs_service_api::port::repo::{EdgeGrantRepoPort, PermissionProfileRepoPort};

pub(super) struct Fixture {
    pub(super) group: Arc<GroupStore>,
    registry: Arc<FakeRegistry>,
    profiles: Arc<dyn PermissionProfileRepoPort>,
    grants: Arc<dyn EdgeGrantRepoPort>,
    pub(super) relation: Arc<FakeRelationCoreService>,
    provider_downlink_bots: Arc<RwLock<HashSet<String>>>,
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
        // Rows 14/15/16: the CURRENT owner edge
        // replaces the historical `created_by`.
        if let Some(owner) = created_by {
            self.authority.seed_owner(bot_uuid, owner);
        }
        self
    }

    pub(super) fn with_hidden_bot(self, bot_uuid: &str, visibility: &str) -> Self {
        let mut hidden = bot(bot_uuid, bot_uuid, visibility, None);
        hidden.status = bcs_service_api::ActorStatus::Hidden;
        self.registry.insert(hidden);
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
        if let Some(owner) = created_by {
            self.authority.seed_owner(bot_uuid, owner);
        }
        self.provider_downlink_bots
            .write()
            .unwrap()
            .insert(bot_uuid.to_string());
        self
    }

    /// A bot→bot friendship is exactly one approved PermissionProfile edge on
    /// the peer's ACTIVE default profile (`dev` env): the same shape Connect
    /// writes, seeded straight into the shared stores (no legacy mirror).
    pub(super) async fn with_friendship(self, a: &str, b: &str) -> Self {
        let profile = self
            .profiles
            .ensure_default_profile(b, "dev")
            .await
            .expect("fixture default profile");
        self.grants
            .insert_grant(bcs_domain::edge_permission::EdgeGrant {
                edge_id: 0,
                env: "dev".into(),
                from_id: a.into(),
                to_id: b.into(),
                grant_kind: bcs_domain::edge_permission::GrantKind::PermissionProfile,
                grant_ref_id: profile,
                rules: None,
                status: bcs_domain::edge_permission::EdgeStatus::Approved,
                originator_policy_type: Default::default(),
                originator_policy_data: None,
            })
            .await
            .expect("fixture friend edge");
        self
    }
}
