use super::*;
#[tokio::test]
async fn db_failure_must_not_be_an_empty_success() {
    let (eg, pp, rq, bc, db) = assemble().await;
    let connect = Arc::new(service(&eg, &pp, &rq, &bc));
    let facade = EdgeConnectFriendService::new(
        connect,
        Arc::new(BotCore::memory()),
    );
    db.execute(DbStatement::new("DROP TABLE permission_requests"))
        .await.unwrap();
    for direction in [FriendRequestDirection::Received, FriendRequestDirection::Sent, FriendRequestDirection::All] {
        let result = facade.list_friend_requests(ListFriendRequestsCommand {
            caller_actor_id: "botB".into(), direction, status_filter: None,
        }).await;
        assert!(result.is_err(), "storage failure returned: {result:?}");
    }
}

#[tokio::test]
async fn non_connect_request_cannot_be_rejected_as_friend_request() {
    let fx = fixture(&[TestBot::bot("botA"), TestBot::owned("botB", "owner1")]).await;
    let pending = fx.facade.create_friend_request(create("botA", "botB")).await.unwrap();
    let mut rules = fx.requests.get(&pending.id, "dev").await.unwrap();
    rules.request_id = "rules-only-request".into();
    rules.request_kind = RequestKind::Rules;
    fx.requests.insert(rules).await.unwrap();
    let result = fx.facade.reject_friend_request(decision("botB", "rules-only-request")).await;
    let row = fx.requests.get("rules-only-request", "dev").await.unwrap();
    assert!(result.is_err(), "friend endpoint returned {result:?} and changed Rules request to {:?}", row.status);
}

#[tokio::test]
async fn accepted_human_friend_uses_only_edges_and_approved_replay_cannot_revive_it() {
    for strategy in ["APPROVAL", "OPEN"] {
        let (eg, pp, rq, bc, db) = assemble().await;
        let registry = Arc::new(BotCore::memory());
        registry.register("botB".into(), BotCapabilities { visibility: "protected".into(), ..Default::default() }).await.unwrap();
        seed_bot(&db, "botB", "protected", "protected", strategy, "online", Some("owner1")).await;
        let connect = Arc::new(service(&eg, &pp, &rq, &bc));
        let facade = EdgeConnectFriendService::new(connect.clone(), registry);
        let pending = facade.create_friend_request(create("human_alice", "botB")).await.unwrap();
        facade.accept_friend_request(decision("botB", &pending.id)).await.unwrap();
        assert_eq!(connect.list_friends("human_alice").await.unwrap().len(), 1, "new store has friendship");
        let legacy = facade.list_friends(ListFriendsCommand {
            caller_actor_id: "human_alice".into(), target_actor_id: "human_alice".into(),
        }).await.unwrap();
        assert_eq!(legacy.len(), 1, "accepted friendship disappeared from edge list: {legacy:?}");
        connect.revoke_friend("human_alice", "botB", None).await.unwrap();
        facade.accept_friend_request(decision("botB", &pending.id)).await.unwrap();
        assert!(!eg.has_friend_edge("human_alice", "botB", "dev").await.unwrap());
        assert!(facade.list_friends(ListFriendsCommand {
            caller_actor_id: "human_alice".into(), target_actor_id: "human_alice".into(),
        }).await.unwrap().is_empty());
    }
}

#[tokio::test]
async fn all_non_connect_kinds_are_rejected_before_any_decision() {
    let fx = fixture(&[TestBot::bot("botA"), TestBot::owned("botB", "owner1")]).await;
    let pending = fx.facade.create_friend_request(create("botA", "botB")).await.unwrap();
    for kind in [RequestKind::Rules, RequestKind::PermissionProfile, RequestKind::Revoke] {
        for status in [RequestStatus::Pending, RequestStatus::Approved] {
            let mut row = fx.requests.get(&pending.id, "dev").await.unwrap();
            row.request_id = format!("non-connect-{kind:?}-{status:?}");
            row.request_kind = kind;
            row.status = status;
            let id = row.request_id.clone();
            fx.requests.insert(row).await.unwrap();
            for hint in [None, Some("botB".to_string())] {
                let mut command = decision("botB", &id);
                command.request_to_bot = hint;
                assert!(matches!(fx.facade.accept_friend_request(command.clone()).await,
                    Err(FriendUseCaseError::Service(ServiceError::FriendRequestNotFound(_)))));
                assert!(matches!(fx.facade.reject_friend_request(command).await,
                    Err(FriendUseCaseError::Service(ServiceError::FriendRequestNotFound(_)))));
                assert_eq!(fx.requests.get(&id, "dev").await.unwrap().status, status);
                assert!(!fx.facade.list_friends(ListFriendsCommand {
                    caller_actor_id: "botA".into(), target_actor_id: "botA".into(),
                }).await.unwrap().iter().any(|friend| friend.bot_uuid == "botB"));
            }
        }
    }
}

#[tokio::test]
async fn receiver_hint_cannot_override_actual_receiver() {
    let fx = fixture(&[TestBot::bot("botA"), TestBot::owned("botB", "owner1")]).await;
    let pending = fx.facade.create_friend_request(create("botA", "botB")).await.unwrap();
    let mut forged = decision("botA", &pending.id);
    forged.request_to_bot = Some("botA".into());
    assert!(matches!(fx.facade.accept_friend_request(forged.clone()).await, Err(FriendUseCaseError::Forbidden(_))));
    assert!(matches!(fx.facade.reject_friend_request(forged).await, Err(FriendUseCaseError::Forbidden(_))));
    assert_eq!(fx.requests.get(&pending.id, "dev").await.unwrap().status, RequestStatus::Pending);
}

#[tokio::test]
async fn unknown_request_ids_are_invalid_and_do_not_block_new_requests() {
    let (eg, pp, rq, bc, db) = assemble().await;
    let registry = Arc::new(BotCore::memory());
    for id in ["botA", "botB"] {
        registry.register(id.into(), BotCapabilities { visibility: "protected".into(), ..Default::default() }).await.unwrap();
        seed_bot(&db, id, "protected", "protected", "APPROVAL", "online", None).await;
    }
    let facade = EdgeConnectFriendService::new(Arc::new(service(&eg, &pp, &rq, &bc)), registry);
    assert!(matches!(facade.friend_request_receiver("external-unknown-id").await,
        Err(FriendUseCaseError::Service(ServiceError::FriendRequestNotFound(_)))));
    for hint in [None, Some("botB".to_string())] {
        let mut command = decision("botB", "external-unknown-id");
        command.request_to_bot = hint;
        assert!(matches!(facade.accept_friend_request(command.clone()).await,
            Err(FriendUseCaseError::Service(ServiceError::FriendRequestNotFound(_)))));
        assert!(matches!(facade.reject_friend_request(command).await,
            Err(FriendUseCaseError::Service(ServiceError::FriendRequestNotFound(_)))));
    }
    for direction in [FriendRequestDirection::Received, FriendRequestDirection::Sent, FriendRequestDirection::All] {
        assert!(list(&facade, "botB", direction, None).await.is_empty());
    }
    let fresh = facade.create_friend_request(create("botA", "botB")).await.unwrap();
    assert_ne!(fresh.id, "external-unknown-id");
    facade.accept_friend_request(decision("botB", &fresh.id)).await.unwrap();
    assert_eq!(rq.get(&fresh.id, "dev").await.unwrap().status, RequestStatus::Approved);
    assert!(rq.get("external-unknown-id", "dev").await.is_none());
    assert!(eg.has_friend_edge("botA", "botB", "dev").await.unwrap());
}
