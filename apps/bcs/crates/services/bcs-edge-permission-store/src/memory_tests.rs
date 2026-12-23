use std::sync::Arc;

use bcs_domain::edge_permission::{
    BotActorConfig, EdgeGrant, EdgeStatus, GrantKind, OriginatorPolicyType, PermissionRequest,
    RequestKind, RequestStatus,
};
use bcs_service_api::port::repo::edge_grant::{FriendIdsPage, FriendListQuery};
use bcs_service_api::port::repo::{
    BotActorConfigRepoPort, EdgeGrantRepoPort, PermissionProfileRepoPort,
    PermissionRequestRepoPort,
};

use super::*;

const ENV: &str = "dev";

fn request(id: &str, from: &str, to: &str) -> PermissionRequest {
    PermissionRequest {
        request_id: id.to_string(),
        edge_id: None,
        env: ENV.to_string(),
        from_id: from.to_string(),
        to_id: to.to_string(),
        request_kind: RequestKind::Connect,
        requested_ref_id: None,
        requested_rules: None,
        message: Some("hello".to_string()),
        status: RequestStatus::Pending,
        decision_reason: None,
        created_by: from.to_string(),
        decided_by: None,
        decided_at: None,
        created_at: 0,
        updated_at: 0,
    }
}

fn grant(
    from: &str,
    to: &str,
    grant_kind: GrantKind,
    grant_ref_id: u64,
) -> EdgeGrant {
    EdgeGrant {
        edge_id: 0,
        env: ENV.to_string(),
        from_id: from.to_string(),
        to_id: to.to_string(),
        grant_kind,
        grant_ref_id,
        rules: None,
        status: EdgeStatus::Approved,
        originator_policy_type: OriginatorPolicyType::Any,
        originator_policy_data: None,
    }
}

// ---- PermissionRequestRepoPort -------------------------------------

#[tokio::test]
async fn memory_permission_request_store_insert_get_decide() {
    let store = MemoryPermissionRequestStore::new();

    store.insert(request("r1", "a", "b")).await.unwrap();
    store.insert(request("r2", "c", "b")).await.unwrap();

    let got = store.get("r1", ENV).await.expect("inserted request");
    assert_eq!(got.status, RequestStatus::Pending);
    assert_eq!(got.request_kind, RequestKind::Connect);
    assert!(got.created_at > 0, "insert stamps gmt_create");
    assert_eq!(got.created_at, got.updated_at, "insert stamps both gmt_*");
    assert!(got.decided_at.is_none());
    assert!(store.get("r1", "other-env").await.is_none(), "env scoped");
    assert!(store.get("missing", ENV).await.is_none());

    // Inbox is recipient-scoped, newest first.
    let inbox = store.list_inbox("b", ENV, None).await.expect("request listing");
    assert_eq!(
        inbox.iter().map(|r| r.request_id.as_str()).collect::<Vec<_>>(),
        vec!["r2", "r1"],
        "inbox returns both rows, most recently updated first"
    );
    assert!(
        store.list_inbox("a", ENV, None).await.expect("request listing").is_empty(),
        "inbox is keyed on to_id"
    );

    // Sent is sender-scoped and status-filterable.
    let sent = store.list_sent("a", ENV, Some(RequestStatus::Pending)).await.expect("request listing");
    assert_eq!(sent.len(), 1);
    assert_eq!(sent[0].request_id, "r1");
    assert!(
        store
            .list_sent("a", ENV, Some(RequestStatus::Approved))
            .await.expect("request listing")
            .is_empty(),
        "status filter applies"
    );

    let before = store.get("r1", ENV).await.unwrap().updated_at;
    store
        .decide(
            "r1",
            ENV,
            RequestStatus::Approved,
            "owner",
            Some("ok"),
        )
        .await
        .unwrap();
    let decided = store.get("r1", ENV).await.unwrap();
    assert_eq!(decided.status, RequestStatus::Approved);
    assert_eq!(decided.decided_by.as_deref(), Some("owner"));
    assert_eq!(decided.decision_reason.as_deref(), Some("ok"));
    assert!(decided.decided_at.is_some(), "decide stamps decided_at");
    assert!(
        decided.updated_at > before,
        "decide advances gmt_modified ({} > {})",
        decided.updated_at,
        before
    );
    assert_eq!(decided.created_at, got.created_at, "gmt_create is stable");

    assert!(
        store
            .list_inbox("b", ENV, Some(RequestStatus::Pending))
            .await.expect("request listing")
            .iter()
            .all(|r| r.request_id == "r2"),
        "decided rows leave the pending inbox filter"
    );
    assert_eq!(
        store.list_inbox("b", ENV, None).await.expect("request listing")[0].request_id,
        "r1",
        "the just-decided row moved to the front"
    );

    store.backfill_edge_id("r1", ENV, 42).await.unwrap();
    let backfilled = store.get("r1", ENV).await.unwrap();
    assert_eq!(backfilled.edge_id, Some(42));
    assert!(backfilled.updated_at >= decided.updated_at);
}

#[tokio::test]
async fn memory_atomic_approved_creation_links_requests_to_edges() {
    let profiles = Arc::new(MemoryPermissionProfileStore::new());
    let edges = Arc::new(MemoryEdgeGrantStore::new(profiles.clone()));
    let requests = MemoryPermissionRequestStore::for_connect(edges.clone());
    let target_default = profiles.ensure_default_profile("target", ENV).await.unwrap();
    let caller_default = profiles.ensure_default_profile("caller", ENV).await.unwrap();
    let mut forward = request("approved-forward", "caller", "target");
    forward.status = RequestStatus::Approved;
    forward.decided_by = Some("auto".into());
    forward.requested_ref_id = Some(target_default);
    let mut reverse = request("approved-reverse", "target", "caller");
    reverse.status = RequestStatus::Approved;
    reverse.created_by = "caller".into();
    reverse.decided_by = Some("auto".into());
    reverse.requested_ref_id = Some(caller_default);

    let edge_ids = requests.create_connect_requests(
        vec![forward, reverse],
        vec![
            grant("caller", "target", GrantKind::PermissionProfile, target_default),
            grant("target", "caller", GrantKind::PermissionProfile, caller_default),
        ],
    ).await.unwrap();
    let ConnectCreationOutcome::Created(edge_ids) = edge_ids else { panic!("expected creation") };
    assert_eq!(edge_ids.len(), 2);
    assert_eq!(requests.get_strict("approved-forward", ENV).await.unwrap().unwrap().edge_id, Some(edge_ids[0]));
    assert_eq!(requests.get_strict("approved-reverse", ENV).await.unwrap().unwrap().edge_id, Some(edge_ids[1]));
    assert!(edges.has_friend_edge("caller", "target", ENV).await.unwrap());
}

#[tokio::test]
async fn memory_permission_request_find_request_matches_all_predicates() {
    let store = MemoryPermissionRequestStore::new();
    store.insert(request("r1", "a", "b")).await.unwrap();
    // Same pair authored by someone else (Bot↔Bot reverse-row shape)
    // must not match.
    let mut foreign = request("r2", "a", "b");
    foreign.created_by = "b".to_string();
    store.insert(foreign).await.unwrap();
    store.insert(request("r3", "a", "c")).await.unwrap();

    let found = store
        .find_request("a", "b", ENV, RequestKind::Connect, RequestStatus::Pending, "a")
        .await
        .expect("exact lookup hits");
    assert_eq!(found.request_id, "r1");
    // Positive control: the foreign-authored row is findable by ITS
    // author only (the reverse-row shape never satisfies the caller's
    // own duplicate guard).
    let foreign_found = store
        .find_request("a", "b", ENV, RequestKind::Connect, RequestStatus::Pending, "b")
        .await
        .expect("the foreign-authored row hits its own author");
    assert_eq!(foreign_found.request_id, "r2");
    assert!(
        store
            .find_request("a", "b", ENV, RequestKind::Connect, RequestStatus::Approved, "a")
            .await
            .is_none(),
        "status predicate applies"
    );
    assert!(
        store
            .find_request("a", "c", ENV, RequestKind::Connect, RequestStatus::Pending, "a")
            .await
            .is_some(),
        "other pairs stay findable"
    );
    assert!(
        store
            .find_request("a", "b", ENV, RequestKind::Connect, RequestStatus::Pending, "nobody")
            .await
            .is_none(),
        "author predicate keeps non-authors out"
    );
}

// ---- EdgeGrantRepoPort ---------------------------------------------

#[tokio::test]
async fn memory_edge_grant_store_friend_edges() {
    let profiles = Arc::new(MemoryPermissionProfileStore::new());
    let store = MemoryEdgeGrantStore::new(profiles.clone());

    let target_default = profiles.ensure_default_profile("target", ENV).await.unwrap();
    let caller_default = profiles.ensure_default_profile("caller", ENV).await.unwrap();

    // D12: a friend edge is a PermissionProfile edge whose ref is the
    // peer's active default profile id.
    let forward = grant("caller", "target", GrantKind::PermissionProfile, target_default);
    let forward_id = store.insert_grant(forward.clone()).await.unwrap();
    let reverse = grant("target", "caller", GrantKind::PermissionProfile, caller_default);
    let reverse_id = store.insert_grant(reverse.clone()).await.unwrap();

    assert!(store.has_friend_edge("caller", "target", ENV).await.unwrap());
    assert!(store.has_friend_edge("target", "caller", ENV).await.unwrap());
    assert_eq!(store.list_friends("caller", ENV).await.unwrap(), vec!["target".to_string()]);
    assert_eq!(store.list_friends("target", ENV).await.unwrap(), vec!["caller".to_string()]);
    assert_eq!(store.list_active_grants("caller", "target", ENV).await.len(), 1);
    assert!(store.is_authorized("caller", "target", ENV).await);

    // Idempotent insert on the unique key.
    let duplicate = store.insert_grant(forward.clone()).await.unwrap();
    assert_eq!(duplicate, forward_id, "duplicate insert returns the existing id");
    assert_eq!(store.list_active_grants("caller", "target", ENV).await.len(), 1);
    assert_eq!(
        store.list_friends("caller", ENV).await.unwrap(),
        vec!["target".to_string()],
        "duplicate edges do not duplicate friends"
    );

    // A same-pair, wrong-ref edge is authorized but is not a friend edge.
    store
        .insert_grant(grant(
            "caller",
            "target",
            GrantKind::PermissionProfile,
            target_default + 100,
        ))
        .await
        .unwrap();
    assert_eq!(
        store.list_active_grants("caller", "target", ENV).await.len(),
        2
    );
    assert_eq!(
        store.list_friends("caller", ENV).await.unwrap(),
        vec!["target".to_string()],
        "wrong-ref edge is not a friend edge"
    );

    // A Rules edge authorizes without being a friendship.
    store
        .insert_grant(grant("caller", "rules-bot", GrantKind::Rules, 3))
        .await
        .unwrap();
    assert!(store.is_authorized("caller", "rules-bot", ENV).await);
    assert!(!store.has_friend_edge("caller", "rules-bot", ENV).await.unwrap());

    // Paginated friend list: dedupe, actor-kind filter, byte-order sort,
    // and total across the whole filtered set.
    store
        .insert_grant(grant(
            "human_1",
            "caller",
            GrantKind::PermissionProfile,
            caller_default,
        ))
        .await
        .unwrap();

    let all = store
        .list_friends_paginated("caller", ENV, FriendListQuery { target_type: None, offset: 0, limit: 100 })
        .await
        .unwrap();
    assert_eq!(
        all,
        FriendIdsPage {
            items: vec!["human_1".to_string(), "target".to_string()],
            total: 2,
        }
    );
    let humans = store
        .list_friends_paginated(
            "caller",
            ENV,
            FriendListQuery { target_type: Some(ActorKind::Human), offset: 0, limit: 100 },
        )
        .await
        .unwrap();
    assert_eq!(humans.items, vec!["human_1".to_string()]);
    assert_eq!(humans.total, 1);
    let bots = store
        .list_friends_paginated(
            "caller",
            ENV,
            FriendListQuery { target_type: Some(ActorKind::Bot), offset: 0, limit: 100 },
        )
        .await
        .unwrap();
    assert_eq!(bots.items, vec!["target".to_string()]);
    assert_eq!(bots.total, 1);
    let second_page = store
        .list_friends_paginated(
            "caller",
            ENV,
            FriendListQuery { target_type: None, offset: 1, limit: 1 },
        )
        .await
        .unwrap();
    assert_eq!(
        second_page,
        FriendIdsPage { items: vec!["target".to_string()], total: 2 },
        "total counts before pagination"
    );
    assert!(store
        .list_friends_paginated(
            "caller",
            ENV,
            FriendListQuery { target_type: None, offset: 0, limit: 0 },
        )
        .await
        .is_err());

    // The remaining reverse grant still authorizes in its own direction, but is not a friendship.
    store.revoke_grant(forward_id, ENV).await.unwrap();
    assert!(!store.has_friend_edge("caller", "target", ENV).await.unwrap());
    assert!(store.is_authorized("target", "caller", ENV).await);
    assert_eq!(store.list_friends("caller", ENV).await.unwrap(), vec!["human_1".to_string()]);
    store.revoke_grant(reverse_id, ENV).await.unwrap();
    assert!(!store.has_friend_edge("caller", "target", ENV).await.unwrap());
    assert_eq!(
        store.list_friends("caller", ENV).await.unwrap(),
        vec!["human_1".to_string()]
    );
    assert_eq!(
        store.list_active_grants("caller", "target", ENV).await.len(),
        1,
        "wrong-ref edge stays active"
    );
    assert!(store.is_authorized("caller", "target", ENV).await);
}

#[tokio::test]
async fn memory_edge_grant_reinsert_after_revoke_reactivates_the_same_edge() {
    // Parity with the SQL upsert: re-adding after a revoke revives the
    // revoked row in place (same edge id, approved again).
    let profiles = Arc::new(MemoryPermissionProfileStore::new());
    let store = MemoryEdgeGrantStore::new(profiles.clone());

    let target_default = profiles.ensure_default_profile("target", ENV).await.unwrap();
    let caller_default = profiles.ensure_default_profile("caller", ENV).await.unwrap();
    store.insert_grant(grant("target", "caller", GrantKind::PermissionProfile, caller_default)).await.unwrap();
    let edge_id = store
        .insert_grant(grant("caller", "target", GrantKind::PermissionProfile, target_default))
        .await
        .unwrap();
    store.revoke_grant(edge_id, ENV).await.unwrap();
    assert!(!store.has_friend_edge("caller", "target", ENV).await.unwrap());

    let again = store
        .insert_grant(grant("caller", "target", GrantKind::PermissionProfile, target_default))
        .await
        .unwrap();
    assert_eq!(again, edge_id, "the conflicting insert reuses the same in-memory row");
    assert!(store.has_friend_edge("caller", "target", ENV).await.unwrap());
    let active = store.list_active_grants("caller", "target", ENV).await;
    assert_eq!(active.len(), 1);
    assert_eq!(active[0].edge_id, edge_id);
    assert_eq!(active[0].status, EdgeStatus::Approved);
}

// ---- BotActorConfigRepoPort ----------------------------------------

#[tokio::test]
async fn memory_bot_actor_config_projects_registry_bot() {
    let registry = bcs_bot::BotCore::memory();
    registry
        .register(
            "bot-private".to_string(),
            bcs_service_api::BotCapabilities {
                name: Some("Private Bot".to_string()),
                visibility: "private".to_string(),
                ..Default::default()
            },
        )
        .await
        .expect("register bot");
    let registry: Arc<dyn BotRegistryCoreService> = Arc::new(registry);

    let store = MemoryBotActorConfigStore::new(registry);
    let config = store
        .get("bot-private", ENV)
        .await
        .expect("registry bot projects to an actor config");

    assert_eq!(
        config,
        BotActorConfig {
            bot_id: "bot-private".to_string(),
            env: ENV.to_string(),
            name: "Private Bot".to_string(),
            visibility: "private".to_string(),
            status: "online".to_string(),
            created_by: None,
            user_visibility: "protected".to_string(),
            friend_check_in_strategy: "APPROVAL".to_string(),
            friend_ext: serde_json::Map::new(),
        }
    );
    assert!(store.get("missing-bot", ENV).await.is_none());
}

#[tokio::test]
async fn memory_create_claim_reuses_the_user_authored_request_in_either_direction() {
    let profiles = Arc::new(MemoryPermissionProfileStore::new());
    let edges = Arc::new(MemoryEdgeGrantStore::new(profiles));
    let store = MemoryPermissionRequestStore::for_connect(edges);
    let pair = |f, r, from, to| {
        let mut mirror = request(r, to, from);
        mirror.created_by = String::from(from);
        vec![request(f, from, to), mirror]
    };
    let (first, second) = tokio::join!(
        store.create_connect_requests(pair("first", "r1", "a", "b"), vec![]),
        store.create_connect_requests(pair("second", "r2", "b", "a"), vec![]),
    );
    match (first.unwrap(), second.unwrap()) {
        (ConnectCreationOutcome::Created(_), ConnectCreationOutcome::ExistingPending(id)) => assert_eq!(id, "first"),
        (ConnectCreationOutcome::ExistingPending(id), ConnectCreationOutcome::Created(_)) => assert_eq!(id, "second"),
        other => panic!("expected one pending creation, got {other:?}"),
    }
}

#[tokio::test]
async fn reject_pending_forward_preserves_already_cancelled_mirror() {
    let store = MemoryPermissionRequestStore::new();
    store.insert(request("f", "a", "b")).await.unwrap();
    let mut mirror = request("r", "b", "a");
    mirror.created_by = "a".into();
    mirror.status = RequestStatus::Cancelled;
    mirror.decided_by = Some("original".into());
    store.insert(mirror).await.unwrap();
    let before = store.get("r", ENV).await.unwrap();
    let outcome = store.decide_connect(ConnectDecisionCommand {
        request_id: "f".into(), env: ENV.into(), decided_by: "owner-b".into(), decision_reason: None,
        status: RequestStatus::Rejected, reverse_request_id: Some("r".into()), approval_edges: vec![],
    }).await.unwrap();
    assert_eq!(outcome, ConnectDecisionOutcome::Applied { edge_ids: vec![] });
    assert_eq!(store.get("f", ENV).await.unwrap().status, RequestStatus::Rejected);
    assert_eq!(store.get("r", ENV).await.unwrap(), before);
}

#[tokio::test]
async fn two_approval_edges_require_a_second_request() {
    let profiles = Arc::new(MemoryPermissionProfileStore::new());
    let edges = Arc::new(MemoryEdgeGrantStore::new(profiles.clone()));
    let store = MemoryPermissionRequestStore::for_connect(edges.clone());
    store.insert(request("f", "a", "b")).await.unwrap();
    let a = profiles.ensure_default_profile("a", ENV).await.unwrap();
    let b = profiles.ensure_default_profile("b", ENV).await.unwrap();
    let result = store.decide_connect(ConnectDecisionCommand {
        request_id: "f".into(), env: ENV.into(), decided_by: "owner".into(), decision_reason: None,
        status: RequestStatus::Approved, reverse_request_id: None,
        approval_edges: vec![grant("a", "b", GrantKind::PermissionProfile, b), grant("b", "a", GrantKind::PermissionProfile, a)],
    }).await;
    assert!(result.is_err());
    assert_eq!(store.get("f", ENV).await.unwrap().status, RequestStatus::Pending);
    assert!(!edges.has_friend_edge("a", "b", ENV).await.unwrap());
}

// ---- bot_policy is not a runtime template (Task 3) --------------------

fn policy_profile(bot: &str, id: u64) -> PermissionProfile {
    PermissionProfile {
        permission_profile_id: id,
        bot_id: bot.to_string(),
        env: ENV.to_string(),
        name: "bot_policy".to_string(),
        description: None,
        rules_template: serde_json::json!({}),
        revision: 1,
        digest: "policy-digest".to_string(),
        is_default: false,
        status: ProfileStatus::Active,
        created_by: "alice".to_string(),
        updated_by: None,
    }
}

#[tokio::test]
async fn memory_grants_never_surface_the_reserved_policy() {
    let profiles = Arc::new(MemoryPermissionProfileStore::new());
    let default = profiles.ensure_default_profile("bot", ENV).await.unwrap();
    let policy = profiles
        .insert_profile_for_test(policy_profile("bot", 0))
        .await;
    let store = MemoryEdgeGrantStore::new(profiles.clone());

    // The write path rejects a policy reference outright.
    assert!(store
        .insert_grant(grant("h", "bot", GrantKind::PermissionProfile, policy))
        .await
        .is_err());
    assert!(store
        .list_active_grants("h", "bot", ENV)
        .await
        .is_empty());

    // The read path filters a pre-existing/corrupt row even when it shares a
    // batch with a legitimate default edge and a Rules edge using the same
    // numeric reference.
    {
        let mut grants = store.grants.write().await;
        grants.push(EdgeGrant {
            edge_id: 1,
            ..grant("h", "bot", GrantKind::PermissionProfile, policy)
        });
        grants.push(EdgeGrant {
            edge_id: 2,
            ..grant("h", "bot", GrantKind::PermissionProfile, default)
        });
        grants.push(EdgeGrant {
            edge_id: 3,
            ..grant("h", "bot", GrantKind::Rules, policy)
        });
    }
    let listed = store.list_active_grants("h", "bot", ENV).await;
    assert_eq!(listed.len(), 2, "legitimate profile + rules survive");
    assert!(listed.iter().all(|g| g.edge_id != 1));
    assert!(store.is_authorized("h", "bot", ENV).await);
}

struct UnclassifiableProfiles;

#[async_trait::async_trait]
impl PermissionProfileRepoPort for UnclassifiableProfiles {
    async fn ensure_default_profile(&self, _bot_id: &str, _env: &str) -> ServiceResult<u64> {
        Err(ServiceError::InternalError("unavailable".into()))
    }

    async fn get_active_default(
        &self,
        _bot_id: &str,
        _env: &str,
    ) -> Option<PermissionProfile> {
        None
    }

    async fn upsert_revision(&self, _profile: PermissionProfile) -> ServiceResult<()> {
        Err(ServiceError::InternalError("unavailable".into()))
    }

    async fn policy_profile_ids(
        &self,
        _ids: &[u64],
    ) -> ServiceResult<HashSet<u64>> {
        Err(ServiceError::InternalError(
            "classification unavailable".into(),
        ))
    }
}

#[tokio::test]
async fn memory_classification_failure_hides_profile_refs_but_keeps_rules() {
    let store = MemoryEdgeGrantStore::new(Arc::new(UnclassifiableProfiles));
    {
        let mut grants = store.grants.write().await;
        grants.push(EdgeGrant {
            edge_id: 1,
            ..grant("h", "bot", GrantKind::PermissionProfile, 7)
        });
        grants.push(EdgeGrant {
            edge_id: 2,
            ..grant("h", "bot", GrantKind::Rules, 8)
        });
    }
    let listed = store.list_active_grants("h", "bot", ENV).await;
    assert_eq!(listed.len(), 1, "undecidable profile refs fail closed");
    assert_eq!(listed[0].grant_kind, GrantKind::Rules);
    assert!(store.is_authorized("h", "bot", ENV).await);

    // A write that cannot be classified is rejected, not assumed ordinary.
    assert!(store
        .insert_grant(grant("h", "bot", GrantKind::PermissionProfile, 7))
        .await
        .is_err());
    assert!(store
        .insert_grant(grant("h", "bot", GrantKind::Rules, 7))
        .await
        .is_ok());
}

#[tokio::test]
async fn memory_profile_request_targeting_the_policy_is_rejected() {
    let profiles = Arc::new(MemoryPermissionProfileStore::new());
    let policy = profiles
        .insert_profile_for_test(policy_profile("bot", 0))
        .await;
    let default = profiles.ensure_default_profile("bot", ENV).await.unwrap();
    let edges = Arc::new(MemoryEdgeGrantStore::new(profiles.clone()));
    let store = MemoryPermissionRequestStore::for_connect(edges.clone());

    let profile_request = |id: &str, ref_id: u64| {
        let mut req = request(id, "h", "bot");
        req.request_kind = RequestKind::PermissionProfile;
        req.requested_ref_id = Some(ref_id);
        req
    };
    assert!(store.insert(profile_request("policy", policy)).await.is_err());
    assert!(store.get("policy", ENV).await.is_none(), "no request row is written");
    store.insert(profile_request("ordinary", default)).await.unwrap();

    // A store without a profile handle cannot discriminate and must refuse.
    let unbound = MemoryPermissionRequestStore::new();
    assert!(unbound.insert(profile_request("unbound", policy)).await.is_err());
    // Pure Connect requests need no lookup.
    unbound.insert(request("connect", "h", "bot")).await.unwrap();

    // Both atomic Connect paths reject the whole batch before the first edge.
    let mut create_edges = vec![
        grant("h", "bot", GrantKind::PermissionProfile, default),
        grant("h", "bot", GrantKind::PermissionProfile, policy),
    ];
    create_edges[1].from_id = "h2".into();
    let created = store
        .create_connect_requests(
            vec![request("c1", "h", "bot"), request("c2", "h2", "bot")],
            create_edges,
        )
        .await;
    assert!(created.is_err());
    assert!(store.get("c1", ENV).await.is_none());
    assert!(!edges
        .is_authorized("h", "bot", ENV)
        .await,
        "the first edge must not be written");

    store.insert(request("f", "h", "bot")).await.unwrap();
    let mut mirror = request("r", "bot", "h");
    mirror.created_by = "h".into();
    store.insert(mirror).await.unwrap();
    let decided = store
        .decide_connect(ConnectDecisionCommand {
            request_id: "f".into(),
            env: ENV.into(),
            decided_by: "owner".into(),
            decision_reason: None,
            status: RequestStatus::Approved,
            reverse_request_id: Some("r".into()),
            approval_edges: vec![
                grant("h", "bot", GrantKind::PermissionProfile, default),
                grant("bot", "h", GrantKind::PermissionProfile, policy),
            ],
        })
        .await;
    assert!(decided.is_err());
    assert_eq!(
        store.get("f", ENV).await.unwrap().status,
        RequestStatus::Pending,
        "a rejected approval leaves the request pending"
    );
    assert!(!edges.is_authorized("h", "bot", ENV).await);
}
