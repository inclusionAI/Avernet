//! Admission gates reuse the contract fixture; store edge matrices live below this layer.
use super::*;
use bcs_domain::edge_permission::EdgeGrant;
use bcs_service_api::port::repo::{
    EdgeGrantRepoPort,
    edge_grant::{FriendIdsPage, FriendListQuery},
};
use std::sync::atomic::{AtomicUsize, Ordering};

#[derive(Default)]
struct FailingFriendRead(AtomicUsize);

#[async_trait::async_trait]
impl EdgeGrantRepoPort for FailingFriendRead {
    async fn find_friend_peers(
        &self,
        actor: &str,
        env: &str,
        peers: &[String],
    ) -> ServiceResult<HashSet<String>> {
        self.0.fetch_add(1, Ordering::SeqCst);
        assert_eq!(actor, "bot-source");
        assert_eq!(env, "dev");
        assert_eq!(peers, ["bot-target"]);
        Err(ServiceError::InternalError(
            "injected friend-read failure".into(),
        ))
    }

    async fn list_active_grants(&self, _: &str, _: &str, _: &str) -> Vec<EdgeGrant> {
        panic!("admission must use the friend predicate")
    }

    async fn is_authorized(&self, _: &str, _: &str, _: &str) -> bool {
        panic!("any-edge authorization is not friendship")
    }

    async fn list_friends(&self, _: &str, _: &str) -> ServiceResult<Vec<String>> {
        panic!("admission must not scan the friend list")
    }

    async fn list_friends_paginated(
        &self,
        _: &str,
        _: &str,
        _: FriendListQuery,
    ) -> ServiceResult<FriendIdsPage> {
        panic!("admission must not scan friend pages")
    }

    async fn insert_grant(&self, _: EdgeGrant) -> ServiceResult<u64> {
        panic!("admission must not mutate grants")
    }

    async fn revoke_grant(&self, _: u64, _: &str) -> ServiceResult<()> {
        panic!("admission must not mutate grants")
    }

    async fn get_default_profile_id(&self, _: &str, _: &str) -> Option<u64> {
        panic!("the store owns profile discrimination")
    }
}

fn scoped_service(service: A2aChat, target: &str, organization: bool) -> (A2aChat, A2aChatCommand) {
    if organization {
        let service =
            service.with_organization(Arc::new(StaticOrganizationCoreService::new(vec![
                "bot-source",
                "bot-target",
            ])));
        (service, scoped_chat_command(target))
    } else {
        (service, chat_command(target))
    }
}

#[tokio::test]
async fn public_self_and_organization_protected_bypass_friend_reads() {
    for (visibility, target, organization) in [
        ("public", "bot-target", false),
        ("protected", "bot-source", false),
        ("protected", "bot-target", true),
    ] {
        let friend_reads = Arc::new(FailingFriendRead::default());
        let (service, delivery, _) = build_service_with_edges(
            vec![
                ("bot-source", "protected", Some("owner-1")),
                ("bot-target", visibility, None),
            ],
            friend_reads.clone(),
        )
        .await;
        let (service, command) = scoped_service(service, target, organization);
        service
            .chat(command)
            .await
            .expect("this gate must not read friendship");
        assert_eq!(delivery.frames().await.len(), 1);
        assert_eq!(friend_reads.0.load(Ordering::SeqCst), 0);
    }
}

#[tokio::test]
async fn friend_read_failure_propagates_before_direct_or_organization_delivery() {
    // Protected direct and private organization targets are the two friend-gated branches.
    for (visibility, organization) in [("protected", false), ("private", true)] {
        let friend_reads = Arc::new(FailingFriendRead::default());
        let (service, delivery, _) = build_service_with_edges(
            vec![
                ("bot-source", "public", Some("owner-1")),
                ("bot-target", visibility, None),
            ],
            friend_reads.clone(),
        )
        .await;
        let (service, command) = scoped_service(service, "bot-target", organization);
        let error = service
            .chat(command)
            .await
            .expect_err("read failure must not become NotFriends/404");
        assert!(
            matches!(error, ServiceError::InternalError(ref message) if message.contains("injected friend-read failure")),
            "got {error:?}"
        );
        assert!(delivery.frames().await.is_empty());
        assert_eq!(friend_reads.0.load(Ordering::SeqCst), 1);
    }
}
