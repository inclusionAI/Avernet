use super::*;

#[test]
fn direct_chat_failure_reason_maps_legacy_bot_error_text() {
    assert_eq!(
        direct_chat_failure_reason("Timeout waiting for bot response"),
        DirectChatRunReason::Timeout
    );
    assert_eq!(
        direct_chat_failure_reason("Agent response timed out before completion."),
        DirectChatRunReason::Timeout
    );
    assert_eq!(
        direct_chat_failure_reason("executor safety-net: time out"),
        DirectChatRunReason::Timeout
    );
    assert_eq!(
        direct_chat_failure_reason("target bot is not connected"),
        DirectChatRunReason::BotNotConnected
    );
    assert_eq!(
        direct_chat_failure_reason("blocked:policy"),
        DirectChatRunReason::Blocked
    );
    assert_eq!(
        direct_chat_failure_reason("unexpected model error"),
        DirectChatRunReason::InternalError
    );
    assert_eq!(
        direct_chat_service_error_reason(&ServiceError::InternalError(
            "provider response header timeout after 5000ms".to_string()
        )),
        DirectChatRunReason::Timeout
    );
    assert_eq!(
        direct_chat_service_error_reason(&ServiceError::InternalError(
            "provider request failed: operation timed out".to_string()
        )),
        DirectChatRunReason::Timeout
    );
}


// ── edge_only (Task 2): A2A target reachability friendship reads ─────────
//
// RED (old read chain): the guards still consume the legacy friend
// surface, so default-profile edge seeds fail with NotFriends/BotNotFound,
// a legacy pair wrongly admits a protected target, and injected storage
// failures surface as NotFriends instead of propagating. GREEN switches the
// guards to the live edge store while keeping the direct/organization
// private-vs-protected policy difference intact.
mod edge_only {
    use super::*;
    use std::collections::HashSet;
    use std::sync::atomic::Ordering;
    use std::sync::Arc;

    use async_trait::async_trait;
    use bcs_domain::edge_permission::{EdgeGrant, EdgeStatus, GrantKind};
    use bcs_domain::{Organization, OrganizationMember};
    use bcs_edge_permission_store::memory::{
        MemoryEdgeGrantStore, MemoryPermissionProfileStore,
    };
    use bcs_service_api::port::repo::{EdgeGrantRepoPort, PermissionProfileRepoPort};
    use bcs_service_api::{
        A2aChatCommand, AuthorizedOrganizationPair, BotActor, BotCapabilities,
        BotDeliveryResult, BotDeliveryTarget, ChatResponseMode,
        FrontendDeliveryCommand, FrontendDeliveryResult, FrontendDeliveryPort,
        OrganizationCandidateBot, OrganizationCandidateQuery, OrganizationCoreService,
    };

    const ENV: &str = "dev";

    /// Every friend read fails: admission must surface the failure, never
    /// swallow it as NotFriends.
    struct FailingEdgeGrantRepo;

    #[async_trait]
    impl EdgeGrantRepoPort for FailingEdgeGrantRepo {
        async fn list_active_grants(&self, _: &str, _: &str, _: &str) -> Vec<EdgeGrant> {
            Vec::new()
        }

        async fn is_authorized(&self, _: &str, _: &str, _: &str) -> bool {
            false
        }

        async fn find_friend_peers(
            &self,
            _: &str,
            _: &str,
            _: &[String],
        ) -> ServiceResult<HashSet<String>> {
            Err(ServiceError::InternalError("edge store unavailable".into()))
        }

        async fn list_friends(&self, _: &str, _: &str) -> ServiceResult<Vec<String>> {
            Err(ServiceError::InternalError("edge store unavailable".into()))
        }

        async fn list_friends_paginated(
            &self,
            _: &str,
            _: &str,
            _: bcs_service_api::port::repo::edge_grant::FriendListQuery,
        ) -> ServiceResult<bcs_service_api::port::repo::edge_grant::FriendIdsPage> {
            Err(ServiceError::InternalError("edge store unavailable".into()))
        }

        async fn insert_grant(&self, _: EdgeGrant) -> ServiceResult<u64> {
            Err(ServiceError::InternalError("edge store unavailable".into()))
        }

        async fn revoke_grant(&self, _: u64, _: &str) -> ServiceResult<()> {
            Err(ServiceError::InternalError("edge store unavailable".into()))
        }

        async fn get_default_profile_id(&self, _: &str, _: &str) -> Option<u64> {
            None
        }
    }

    /// Everything is connected — the assertable outcomes are the guards'.
    struct ConnectedDelivery;

    #[async_trait]
    impl BotDeliveryPort for ConnectedDelivery {
        async fn is_available(&self, _target: &BotDeliveryTarget) -> bool {
            true
        }

        async fn deliver(&self, cmd: BotDeliveryCommand) -> ServiceResult<BotDeliveryResult> {
            Ok(BotDeliveryResult {
                target_bot_id: cmd.target_bot_id().to_string(),
                delivered: true,
                error: None,
            })
        }
    }

    struct NoopFrontendDelivery;

    #[async_trait]
    impl FrontendDeliveryPort for NoopFrontendDelivery {
        async fn publish(
            &self,
            cmd: FrontendDeliveryCommand,
        ) -> ServiceResult<FrontendDeliveryResult> {
            Ok(FrontendDeliveryResult {
                target: cmd.target,
                delivered: 0,
            })
        }

        async fn unregister_run(&self, _run_id: &str) -> ServiceResult<()> {
            Ok(())
        }
    }

    /// Membership-only organization service: the pair authorization passes
    /// so the target-reachability policy difference is examinable.
    struct MemberOrganization {
        members: HashSet<String>,
    }

    fn org_member(bot_uuid: &str) -> OrganizationMember {
        OrganizationMember {
            env: ENV.to_string(),
            organization_code: "promo".to_string(),
            bot_uuid: bot_uuid.to_string(),
            role: None,
            disabled: false,
            created_at: 1,
            updated_at: 1,
        }
    }

    fn org_record() -> Organization {
        Organization {
            env: ENV.to_string(),
            code: "promo".to_string(),
            name: "Promo".to_string(),
            description: None,
            managing_provider_id: "provider-a".to_string(),
            disabled: false,
            created_at: 1,
            updated_at: 1,
        }
    }

    #[async_trait]
    impl OrganizationCoreService for MemberOrganization {
        async fn create(&self, _: &str, _: &str, _: &str, _: Option<&str>) -> ServiceResult<Organization> {
            Ok(org_record())
        }

        async fn get_for_manager(&self, _: &str, _: &str) -> ServiceResult<Organization> {
            Ok(org_record())
        }

        async fn list_for_manager(&self, _: &str, _: bool) -> ServiceResult<Vec<Organization>> {
            Ok(vec![org_record()])
        }

        async fn update_for_manager(
            &self,
            _: &str,
            _: &str,
            _: Option<&str>,
            _: Option<Option<&str>>,
            _: Option<bool>,
        ) -> ServiceResult<Organization> {
            Ok(org_record())
        }

        async fn put_member(&self, _: &str, _: &str, bot_uuid: &str, _: Option<&str>) -> ServiceResult<OrganizationMember> {
            Ok(org_member(bot_uuid))
        }

        async fn delete_member(&self, _: &str, _: &str, _: &str) -> ServiceResult<()> {
            Ok(())
        }

        async fn get_member_for_manager(&self, _: &str, _: &str, bot_uuid: &str) -> ServiceResult<Option<OrganizationMember>> {
            Ok(self.members.contains(bot_uuid).then(|| org_member(bot_uuid)))
        }

        async fn list_members_for_manager(&self, _: &str, _: &str, _: bool, _: Option<&str>) -> ServiceResult<Vec<OrganizationMember>> {
            Ok(self.members.iter().map(|member| org_member(member)).collect())
        }

        async fn candidate_bots(&self, _: &str, _: OrganizationCandidateQuery) -> ServiceResult<Vec<OrganizationCandidateBot>> {
            Ok(Vec::new())
        }

        async fn require_effective_member(&self, _: &str, bot_uuid: &str) -> ServiceResult<OrganizationMember> {
            if self.members.contains(bot_uuid) {
                Ok(org_member(bot_uuid))
            } else {
                Err(ServiceError::Forbidden("organization_member_required".into()))
            }
        }

        async fn list_effective_members(&self, _: &str, _: Option<&str>) -> ServiceResult<Vec<OrganizationMember>> {
            Ok(self.members.iter().map(|member| org_member(member)).collect())
        }

        async fn require_runtime_member(&self, _: &str, bot_uuid: &str) -> ServiceResult<OrganizationMember> {
            Ok(org_member(bot_uuid))
        }

        async fn list_runtime_members(&self, _: &str, _: Option<&str>) -> ServiceResult<Vec<OrganizationMember>> {
            Ok(self.members.iter().map(|member| org_member(member)).collect())
        }

        async fn authorize_pair(
            &self,
            organization_code: &str,
            sender_bot_uuid: &str,
            target_bot_uuid: &str,
        ) -> ServiceResult<AuthorizedOrganizationPair> {
            let sender = self.require_effective_member(organization_code, sender_bot_uuid).await?;
            let target = self.require_effective_member(organization_code, target_bot_uuid).await?;
            Ok(AuthorizedOrganizationPair {
                organization: org_record(),
                sender,
                target,
            })
        }
    }

    struct A2aEdgeWorld {
        registry: Arc<bcs_bot::BotCore>,
        profiles: Arc<MemoryPermissionProfileStore>,
        grants: Arc<dyn EdgeGrantRepoPort>,
    }

    impl A2aEdgeWorld {
        async fn new() -> Self {
            let profiles = Arc::new(MemoryPermissionProfileStore::new());
            Self {
                registry: BotsArc::memory_registry(),
                grants: BotsArc::edge_stores(profiles.clone()),
                profiles,
            }
        }

        fn failing(mut self) -> Self {
            self.grants = Arc::new(FailingEdgeGrantRepo);
            self
        }

        async fn with_bot(self, bot_id: &str, visibility: &str) -> Self {
            self.registry
                .register(
                    bot_id.to_string(),
                    BotCapabilities {
                        name: Some(bot_id.to_string()),
                        visibility: visibility.to_string(),
                        ..Default::default()
                    },
                )
                .await
                .expect("register bot");
            self
        }

        fn service(&self) -> A2aChat {
            A2aChat::new(
                Arc::new(ConnectedDelivery),
                Arc::new(ChatRunStore::new()),
                30_000,
                self.registry.clone(),
                self.grants.clone(),
                ENV.to_string(),
            )
        }

        async fn grant_friend(&self, from: &str, to: &str) -> u64 {
            let profile = self
                .profiles
                .ensure_default_profile(to, ENV)
                .await
                .unwrap();
            self.grants
                .insert_grant(edge(from, to, profile, GrantKind::PermissionProfile))
                .await
                .unwrap()
        }

        async fn grant_rules(&self, from: &str, to: &str) {
            self.grants
                .insert_grant(edge(from, to, 999_999, GrantKind::Rules))
                .await
                .unwrap();
        }
    }

    struct BotsArc;

    impl BotsArc {
        fn memory_registry() -> Arc<bcs_bot::BotCore> {
            Arc::new(bcs_bot::BotCore::memory())
        }

        fn edge_stores(
            profiles: Arc<MemoryPermissionProfileStore>,
        ) -> Arc<MemoryEdgeGrantStore> {
            Arc::new(MemoryEdgeGrantStore::new(profiles))
        }
    }

    fn edge(from: &str, to: &str, ref_id: u64, kind: GrantKind) -> EdgeGrant {
        EdgeGrant {
            edge_id: 0,
            env: ENV.into(),
            from_id: from.into(),
            to_id: to.into(),
            grant_kind: kind,
            grant_ref_id: ref_id,
            rules: None,
            status: EdgeStatus::Approved,
            originator_policy_type: Default::default(),
            originator_policy_data: None,
        }
    }

    fn cmd(from: &str, target: &str, run: &str) -> A2aChatCommand {
        A2aChatCommand {
            a2a_test_user: None,
            caller: CallerContext::Bot(BotActor {
                bot_uuid: from.into(),
            }),
            target_bot_id: target.into(),
            message: "hello".into(),
            from_actor_id: Some(from.into()),
            run_id: Some(run.into()),
            async_mode: true,
            session_key: Some(format!("session-{run}")),
            timeout_ms: Some(10_000),
            client: Some("edge-only-test".into()),
            authenticated_staff_id: None,
            tags: Vec::new(),
            response_mode: ChatResponseMode::Full,
            caller_wait_mode: None,
            organization_code: None,
            provider_bypass_headers: Vec::new(),
        }
    }

    fn assert_not_friends(error: &ServiceError) {
        assert!(
            matches!(error, ServiceError::NotFriends(ids) if ids == &["bot-target".to_string()]),
            "expected NotFriends, got {error:?}"
        );
    }

    #[tokio::test]
    async fn edge_only_direct_protected_requires_live_default_edge_despite_legacy_rows() {
        let world = A2aEdgeWorld::new()
            .await
            .with_bot("bot-source", "public")
            .await
            .with_bot("bot-target", "protected")
            .await;
        let service = world.service();

        // 1) No relationship anywhere -> NotFriends.
        let error = service.chat(cmd("bot-source", "bot-target", "run-1")).await.unwrap_err();
        assert_not_friends(&error);

        // 2) Rules edge + legacy friend pair -> still NotFriends.
        world.grant_rules("bot-source", "bot-target").await;
        let error = service.chat(cmd("bot-source", "bot-target", "run-2")).await.unwrap_err();
        assert_not_friends(&error);

        // 3) Live default-profile edge -> admitted.
        let edge_id = world.grant_friend("bot-source", "bot-target").await;
        service
            .chat(cmd("bot-source", "bot-target", "run-3"))
            .await
            .expect("a live default-profile edge admits the protected target");

        // 4) Revoke with the legacy pair left behind -> NotFriends again.
        world.grants.revoke_grant(edge_id, ENV).await.unwrap();
        let error = service.chat(cmd("bot-source", "bot-target", "run-4")).await.unwrap_err();
        assert_not_friends(&error);
    }

    #[tokio::test]
    async fn edge_only_direct_private_hides_strangers_but_reaches_friends() {
        let world = A2aEdgeWorld::new()
            .await
            .with_bot("bot-source", "public")
            .await
            .with_bot("bot-target", "private")
            .await;
        let service = world.service();
        let assert_hidden = |error: &ServiceError| {
            assert!(
                matches!(error, ServiceError::BotNotFound(id) if id == "bot-target"),
                "expected BotNotFound, got {error:?}"
            );
        };

        assert_hidden(&service.chat(cmd("bot-source", "bot-target", "run-1")).await.unwrap_err());
        // A legacy pair never opens a private Bot on the live-edge chain.
        assert_hidden(&service.chat(cmd("bot-source", "bot-target", "run-2")).await.unwrap_err());
        // A live default edge does; revocation puts the 404 back.
        let edge_id = world.grant_friend("bot-source", "bot-target").await;
        service
            .chat(cmd("bot-source", "bot-target", "run-3"))
            .await
            .expect("a live default-profile edge reaches the private bot");
        world.grants.revoke_grant(edge_id, ENV).await.unwrap();
        assert_hidden(&service.chat(cmd("bot-source", "bot-target", "run-4")).await.unwrap_err());
    }

    #[tokio::test]
    async fn edge_only_direct_friend_read_failure_propagates() {
        let world = A2aEdgeWorld::new()
            .await
            .with_bot("bot-source", "public")
            .await
            .with_bot("bot-target", "protected")
            .await
            .failing();
        let service = world.service();

        let error = service.chat(cmd("bot-source", "bot-target", "run-1")).await.unwrap_err();
        assert!(
            matches!(error, ServiceError::InternalError(_)),
            "expected the store failure to propagate, got {error:?}"
        );
    }

    #[tokio::test]
    async fn edge_only_organization_keeps_protected_open_and_private_friend_gated() {
        let world = A2aEdgeWorld::new()
            .await
            .with_bot("bot-source", "public")
            .await
            .with_bot("bot-target", "protected")
            .await
            .with_bot("bot-hidden", "private")
            .await;
        let service = world.service().with_organization(Arc::new(MemberOrganization {
            members: ["bot-source".to_string(), "bot-target".to_string(), "bot-hidden".to_string()]
                .into_iter()
                .collect(),
        }));
        let org_cmd = |target: &str, run: &str| A2aChatCommand {
            organization_code: Some("promo".into()),
            ..cmd("bot-source", target, run)
        };

        // Organization membership keeps protected targets open with no friendship at all.
        service
            .chat(org_cmd("bot-target", "run-1"))
            .await
            .expect("organization members reach protected targets without friendship");
        // ...but private targets stay friend-gated: legacy pairs never open them,
        // a live default edge does, and revocation puts the 404 back.
        let error = service.chat(org_cmd("bot-hidden", "run-2")).await.unwrap_err();
        assert!(matches!(&error, ServiceError::BotNotFound(id) if id == "bot-hidden"), "got {error:?}");
        let error = service.chat(org_cmd("bot-hidden", "run-3")).await.unwrap_err();
        assert!(matches!(&error, ServiceError::BotNotFound(id) if id == "bot-hidden"), "got {error:?}");
        let edge_id = world.grant_friend("bot-source", "bot-hidden").await;
        service
            .chat(org_cmd("bot-hidden", "run-4"))
            .await
            .expect("a live default-profile edge reaches the private organization member");
        world.grants.revoke_grant(edge_id, ENV).await.unwrap();
        let error = service.chat(org_cmd("bot-hidden", "run-5")).await.unwrap_err();
        assert!(matches!(&error, ServiceError::BotNotFound(id) if id == "bot-hidden"), "got {error:?}");
    }

    /// Queue-managed targets are admitted through the SAME
    /// `chat_with_queue_mode` guard chain — no adapter-side re-judgment.
    #[tokio::test]
    async fn edge_only_queued_admission_reuses_the_friend_guard() {
        use crate::delivery_policy::LiveDeliveryPolicy;
        use crate::managed_delivery::ManagedMessageDelivery;
        use bcs_message_store::MemoryMessageRepo;
        use bcs_session_store::MemorySessionRepo;
        use bcs_test_support::NoopRoutingCoreService;

        let world = A2aEdgeWorld::new()
            .await
            .with_bot("bot-source", "public")
            .await
            .with_bot("bot-target", "protected")
            .await;

        let sessions = Arc::new(MemorySessionRepo::new());
        let deliveries: Arc<dyn bcs_service_api::port::repo::message_delivery::MessageDeliveryRepoPort> =
            Arc::new(
                MemoryMessageRepo::new()
                    .with_environment(ENV.into())
                    .with_session_registry(sessions.session_registry()),
            );
        let policy = Arc::new(LiveDeliveryPolicy::new(deliveries.clone(), Default::default()));
        {
            let mut snapshot = policy.snapshot.write().await;
            snapshot.policy.flow_enabled.direct_a2a = true;
            snapshot.policy.defaults.mode = bcs_config_api::message_delivery::BotDeliveryMode::Enforce;
            snapshot.policy.defaults.max_running = 1;
            snapshot.policy.defaults.max_queued = 8;
        }
        policy.scheduler_available.store(true, Ordering::SeqCst);
        let managed = Arc::new(ManagedMessageDelivery::new(deliveries).with_policy(policy.clone()));
        let group_repo = Arc::new(bcs_group_store::MemoryGroupRepo::new());
        let groups: Arc<dyn bcs_service_api::GroupCoreService> =
            Arc::new(bcs_group::GroupCore::with_repo(group_repo.clone()));
        let session_management: Arc<dyn bcs_service_api::SessionManagementService> =
            Arc::new(bcs_session::SessionManagementServiceImpl::new(
                sessions.clone(),
                group_repo,
            ));
        let mut flow = crate::BcsMessageFlow::new(
            groups,
            Arc::new(NoopRoutingCoreService),
            world.registry.clone(),
            Arc::new(ConnectedDelivery),
            Arc::new(NoopFrontendDelivery),
        )
        .with_managed_deliveries(managed);
        flow.delivery_policy = Some(policy);
        let flow = Arc::new(flow);

        let service = world.service().with_session_management(session_management);
        service.bind_queue(&flow);

        // No edge: denied at guard time, before anything reaches the queue.
        let error = service.chat(cmd("bot-source", "bot-target", "run-1")).await.unwrap_err();
        assert_not_friends(&error);

        // A legacy pair still denies — the queued path never re-judges on its own.
        let error = service.chat(cmd("bot-source", "bot-target", "run-2")).await.unwrap_err();
        assert_not_friends(&error);

        // The live default edge admits onto the queue (no direct delivery).
        let edge_id = world.grant_friend("bot-source", "bot-target").await;
        service
            .chat(cmd("bot-source", "bot-target", "run-3"))
            .await
            .expect("a live default-profile edge admits the queued target");

        // Revocation blocks a subsequent (replay-position) admission again.
        world.grants.revoke_grant(edge_id, ENV).await.unwrap();
        let error = service.chat(cmd("bot-source", "bot-target", "run-4")).await.unwrap_err();
        assert_not_friends(&error);
    }
}
