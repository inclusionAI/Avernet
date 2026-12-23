use super::*;

use bcs_service_api::application::v1::AddGroupParticipant;
use bcs_service_api::core::bot_policy::BotPolicyCoreService;
use bcs_service_api::types::bot_policy::{BotPolicyFact, PolicyChange, PolicyWrite};

#[tokio::test]
async fn public_transition_uses_policy_not_direct_access() {
    let dir = tempfile::tempdir().unwrap();
    let repo = Arc::new(MemoryBotRepo::with_base_dir(dir.path().into()));
    let mut f = Fixture::new_with_bots(Arc::new(BotCore::with_repo(repo.clone()))).await;
    f.add_public_bot("driver").await;
    f.add_protected_bot("b").await;
    f.groups.upsert(normal_group("g","driver",vec![
        Participant::bot("driver",ParticipantRole::Driver),
        Participant::bot("b",ParticipantRole::Consultant),
    ],GroupStrategy::Chat,1)).await.unwrap();
    // 使用注册实体的真实 MemoryBotRepo，而非独立的控制边仓储。
    let policy = Arc::new(bcs_edge_permission::BotPolicyCore::new(repo));
    use bcs_service_api::{core::bot_policy::BotPolicyCoreService,types::bot_policy::{PolicyChange,PolicyWrite}};
    let mut change = PolicyChange {id:"b".into(),actor:"b".into(),value:true};
    assert_eq!(policy.save(&change).await.unwrap(),PolicyWrite::Saved(true));
    f.service = f.service.with_bot_policy(policy.clone());
    let publish = || UpdateGroup { caller:bot_principal("driver"),group_id:"g".into(),
        patch:GroupPatch { visibility:Some(GroupVisibility::Public),..Default::default() } };
    f.service.update(publish()).await.unwrap();
    change.value = false;
    assert_eq!(policy.save(&change).await.unwrap(),PolicyWrite::Saved(false));
    f.service.update(publish()).await.unwrap();
    assert_eq!(f.groups.get("g").await.unwrap().visibility,"public");
}

/// Wraps the real policy Core and counts `blocking` reads.
struct CountingPolicy {
    inner: Arc<dyn BotPolicyCoreService>,
    blocking_calls: Arc<AtomicUsize>,
}

#[async_trait]
impl BotPolicyCoreService for CountingPolicy {
    async fn facts(&self, ids: &[String]) -> ServiceResult<Vec<BotPolicyFact>> {
        self.inner.facts(ids).await
    }

    async fn blocking(&self, ids: &[String]) -> ServiceResult<Vec<String>> {
        self.blocking_calls.fetch_add(1, Ordering::SeqCst);
        self.inner.blocking(ids).await
    }

    async fn registration_epoch(&self, id: &str) -> ServiceResult<u64> {
        self.inner.registration_epoch(id).await
    }

    async fn ensure_at(&self, id: &str, epoch: u64) -> ServiceResult<PolicyWrite> {
        self.inner.ensure_at(id, epoch).await
    }

    async fn save_at(&self, change: &PolicyChange, epoch: u64) -> ServiceResult<PolicyWrite> {
        self.inner.save_at(change, epoch).await
    }
}

#[tokio::test]
async fn private_to_public_reads_policy_once_and_already_public_reads_zero() {
    let dir = tempfile::tempdir().unwrap();
    let repo = Arc::new(MemoryBotRepo::with_base_dir(dir.path().into()));
    let f = Fixture::new_with_bot_repo(repo.clone()).await;
    f.add_public_bot("driver").await;
    f.add_public_bot("b").await;
    f.groups
        .upsert(normal_group(
            "g",
            "driver",
            vec![
                Participant::bot("driver", ParticipantRole::Driver),
                Participant::bot("b", ParticipantRole::Consultant),
            ],
            GroupStrategy::Chat,
            1,
        ))
        .await
        .unwrap();
    let calls = Arc::new(AtomicUsize::new(0));
    let counting: Arc<dyn BotPolicyCoreService> = Arc::new(CountingPolicy {
        inner: Arc::new(bcs_edge_permission::BotPolicyCore::new(repo)),
        blocking_calls: calls.clone(),
    });
    let mut service = f.service;
    service = service.with_bot_policy(counting);
    let publish = || UpdateGroup {
        caller: bot_principal("driver"),
        group_id: "g".into(),
        patch: GroupPatch {
            visibility: Some(GroupVisibility::Public),
            ..Default::default()
        },
    };
    service.update(publish()).await.unwrap();
    assert_eq!(calls.load(Ordering::SeqCst), 1);
    // Re-submitting an already-public Group is not a new admission: ZERO
    // further policy reads.
    service.update(publish()).await.unwrap();
    assert_eq!(calls.load(Ordering::SeqCst), 1);
}

#[tokio::test]
async fn member_add_denial_lists_only_the_new_bot_never_an_existing_member() {
    let dir = tempfile::tempdir().unwrap();
    let repo = Arc::new(MemoryBotRepo::with_base_dir(dir.path().into()));
    let f = Fixture::new_with_bot_repo(repo.clone()).await;
    for bot in ["driver", "b", "d"] {
        f.add_public_bot(bot).await;
    }
    // d is registered public but the Owner policy denies public-group use.
    let policy = bcs_edge_permission::BotPolicyCore::new(repo);
    assert_eq!(
        policy
            .save(&PolicyChange {
                id: "d".into(),
                actor: "owner".into(),
                value: false,
            })
            .await
            .unwrap(),
        PolicyWrite::Saved(false)
    );
    bcs_test_support::grant_owner_edge(&f.authority_repo, "driver", "owner").await;
    let mut group = normal_group(
        "g",
        "driver",
        vec![
            Participant::bot("driver", ParticipantRole::Driver),
            Participant::bot("b", ParticipantRole::Consultant),
        ],
        GroupStrategy::Chat,
        1,
    );
    group.visibility = "public".into();
    f.groups.upsert(group).await.unwrap();

    let error = f
        .service
        .add_participant(AddGroupParticipant {
            caller: human_principal_with_profile("owner", "owner", None, None),
            group_id: "g".into(),
            actor_id: "d".into(),
            message_view_scope: None,
        })
        .await
        .expect_err("denied policy must reject the new member");

    match error {
        ApplicationError::NonPublicParticipants { blocking_bot_ids } => {
            assert_eq!(blocking_bot_ids, vec!["d".to_string()]);
            assert!(!blocking_bot_ids.contains(&"b".to_string()));
        }
        other => panic!("expected NonPublicParticipants, got {other:?}"),
    }
}

#[tokio::test]
async fn existing_private_group_transition_allows_granted_private_bot() {
    let dir = tempfile::tempdir().unwrap();
    let repo = Arc::new(MemoryBotRepo::with_base_dir(dir.path().into()));
    let f = Fixture::new_with_bot_repo(repo.clone()).await;
    f.add_public_bot("driver").await;
    f.add_protected_bot("b").await;
    let policy = bcs_edge_permission::BotPolicyCore::new(repo);
    assert_eq!(
        policy
            .save(&PolicyChange {
                id: "b".into(),
                actor: "b".into(),
                value: true,
            })
            .await
            .unwrap(),
        PolicyWrite::Saved(true)
    );
    f.groups
        .upsert(normal_group(
            "g",
            "driver",
            vec![
                Participant::bot("driver", ParticipantRole::Driver),
                Participant::bot("b", ParticipantRole::Consultant),
            ],
            GroupStrategy::Chat,
            1,
        ))
        .await
        .unwrap();

    f.service
        .update(UpdateGroup {
            caller: bot_principal("driver"),
            group_id: "g".into(),
            patch: GroupPatch {
                visibility: Some(GroupVisibility::Public),
                ..Default::default()
            },
        })
        .await
        .unwrap();
    assert_eq!(f.groups.get("g").await.unwrap().visibility, "public");
}

#[tokio::test]
async fn denied_policy_blocks_a_private_to_public_transition() {
    let dir = tempfile::tempdir().unwrap();
    let repo = Arc::new(MemoryBotRepo::with_base_dir(dir.path().into()));
    let f = Fixture::new_with_bot_repo(repo.clone()).await;
    f.add_public_bot("driver").await;
    f.add_public_bot("b").await;
    let policy = bcs_edge_permission::BotPolicyCore::new(repo);
    assert_eq!(
        policy
            .save(&PolicyChange {
                id: "b".into(),
                actor: "b".into(),
                value: false,
            })
            .await
            .unwrap(),
        PolicyWrite::Saved(false)
    );
    f.groups
        .upsert(normal_group(
            "g",
            "driver",
            vec![
                Participant::bot("driver", ParticipantRole::Driver),
                Participant::bot("b", ParticipantRole::Consultant),
            ],
            GroupStrategy::Chat,
            1,
        ))
        .await
        .unwrap();

    let error = f
        .service
        .update(UpdateGroup {
            caller: bot_principal("driver"),
            group_id: "g".into(),
            patch: GroupPatch {
                visibility: Some(GroupVisibility::Public),
                ..Default::default()
            },
        })
        .await
        .expect_err("public+denied must be rejected");
    match error {
        ApplicationError::NonPublicParticipants { blocking_bot_ids } => {
            assert_eq!(blocking_bot_ids, vec!["b".to_string()]);
        }
        other => panic!("expected NonPublicParticipants, got {other:?}"),
    }
}
