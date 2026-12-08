use super::*;

    #[tokio::test]
    async fn emit_skips_with_warn_when_recipients_empty() {
        let (eg, pp, rq, bc, db) = assemble().await;
        // No owner (`created_by = NULL`) → no resolvable notification recipients.
        seed_bot(&db, "x:ownerless", "protected", "protected", "APPROVAL", "online", None).await;
        let recorder = RecordingFriendConnectNotificationPort::default();
        let events = recorder.events.clone();
        let svc = service_with_notification(&eg, &pp, &rq, &bc, Arc::new(recorder));
        let res = svc
            .create_connect("human_1", "x:ownerless", Some("hi".into()), None)
            .await
            .expect("a pending connect without owner recipients still succeeds");
        assert_eq!(res.status, ConnectStatus::Pending);
        // The notification port must not be called when nobody owns the target.
        // `emit_friend_connect_notification` logs a `warn!` (request ids +
        // target bot id) instead of returning silently; that warning is for
        // human log observation and is not asserted here.
        assert!(
            events.lock().await.is_empty(),
            "no recipients → no notification is sent"
        );
    }

    #[tokio::test]
    async fn pending_friend_request_emits_notification_to_target_owner() {

        let (eg, pp, rq, bc, db) = assemble().await;
        seed_bot(&db, "x:pending_notify", "protected", "protected", "APPROVAL", "online", Some("85020")).await;
        let recorder = RecordingFriendConnectNotificationPort::default();
        let events = recorder.events.clone();
        let svc = service_with_notification(&eg, &pp, &rq, &bc, Arc::new(recorder));
        let request_auth = RequestAuthHeaders { authorization: Some("Bearer user-token".to_string()), cookie: Some("session=abc".to_string()), forwarded_headers: Vec::new() };
        let res = svc
            .create_connect("human_1", "x:pending_notify", Some("hi".into()), Some(request_auth.clone()))
            .await
            .expect("manual pending");
        assert_eq!(res.status, ConnectStatus::Pending);
        let events = events.lock().await;
        assert_eq!(events.len(), 1);
        let event = &events[0];
        assert_eq!(event.kind, FriendConnectNotificationKind::ApprovalRequested);
        assert_eq!(event.env, "dev");
        assert_eq!(event.request_ids, res.request_ids);
        assert_eq!(event.applicant_actor_id, "human_1");
        assert_eq!(event.target_bot_id, "x:pending_notify");
        assert_eq!(event.recipient_user_ids, vec!["85020".to_string()]);
        assert_eq!(event.message.as_deref(), Some("hi"));
        assert_eq!(event.request_auth, Some(request_auth));
    }
    #[tokio::test]
    async fn friend_connect_notification_resolves_applicant_and_target_names() {
        let (eg, pp, rq, bc, db) = assemble().await;
        // Target bot: seed (default name = bot_uuid) then set a human-friendly name.
        seed_bot(&db, "x:expert", "protected", "public", "APPROVAL", "online", Some("85020")).await;
        db.execute(DbStatement::with_params(
            "UPDATE bcs_bots SET name = ? WHERE bot_uuid = ?",
            vec![DbValue::from("本地代码专家"), DbValue::from("x:expert")],
        ))
        .await
        .expect("set target bot name");
        let recorder = RecordingFriendConnectNotificationPort::default();
        let events = recorder.events.clone();
        let user_directory: Arc<dyn UserDirectoryPlugin> =
            Arc::new(FixedNickUserDirectoryPlugin { nick: "李四".to_string() });
        let svc = DbConnectService::new(
            eg.clone(),
            pp.clone(),
            rq.clone(),
            bc.clone(),
            Some(user_directory),
            Arc::new(recorder),
            Arc::new(bcs_service_api::NoopFriendAuthSyncPort),
            "dev".to_string(),
        );
        // Human applicant (nick 李四) → bot "本地代码专家" (owner 85020); APPROVAL → pending.
        svc.create_connect("human_12345", "x:expert", None, None)
            .await
            .expect("manual pending connect");
        let events = events.lock().await;
        assert_eq!(events.len(), 1);
        assert_eq!(events[0].kind, FriendConnectNotificationKind::ApprovalRequested);
        // applicant nick resolved via the user directory; target name via bot config.
        assert_eq!(events[0].applicant_name.as_deref(), Some("李四"));
        assert_eq!(events[0].target_bot_name.as_deref(), Some("本地代码专家"));
        assert_eq!(events[0].recipient_user_ids, vec!["85020".to_string()]);
    }
    #[tokio::test]
    async fn friend_connect_notification_falls_back_when_user_directory_absent() {
        let (eg, pp, rq, bc, db) = assemble().await;
        // No UPDATE → name stays the seed default (= bot_uuid).
        seed_bot(&db, "x:noexp", "protected", "public", "APPROVAL", "online", Some("85020")).await;
        let recorder = RecordingFriendConnectNotificationPort::default();
        let events = recorder.events.clone();
        // service_with_notification wires user_directory = None.
        let svc = service_with_notification(&eg, &pp, &rq, &bc, Arc::new(recorder));
        svc.create_connect("human_12345", "x:noexp", None, None)
            .await
            .expect("manual pending connect");
        let events = events.lock().await;
        assert_eq!(events.len(), 1);
        assert_eq!(
            events[0].applicant_name,
            None,
            "no user directory → applicant name unresolved (falls back to id)"
        );
        // Target name still resolves from the bot's config (seed default = bot_uuid).
        assert_eq!(events[0].target_bot_name.as_deref(), Some("x:noexp"));
    }
    #[tokio::test]
    async fn friend_connect_notification_carries_no_human_applicant_for_a_bot() {
        let (eg, pp, rq, bc, db) = assemble().await;
        // The applicant bot HAS a historical creator (152819) — which
        // is not necessarily the user performing this request — and the
        // target bot is owned by 85020.
        seed_bot(&db, "x:applicant", "protected", "public", "APPROVAL", "online", Some("152819")).await;
        seed_bot(&db, "x:target", "protected", "public", "APPROVAL", "online", Some("85020")).await;
        let recorder = RecordingFriendConnectNotificationPort::default();
        let events = recorder.events.clone();
        let svc = service_with_notification(&eg, &pp, &rq, &bc, Arc::new(recorder));
        // Bot→Bot pending connect (APPROVAL strategy → needs approval → ApprovalRequested).
        svc.create_connect("x:applicant", "x:target", None, None)
            .await
            .expect("bot→bot manual pending connect");
        let events = events.lock().await;
        assert_eq!(events.len(), 1);
        assert_eq!(events[0].kind, FriendConnectNotificationKind::ApprovalRequested);
        // A Bot applicant carries NO Human applicant id: the work-order
        // intake derives the acting Human (owner/manager performing the
        // request) from the verified principal — the Bot's historical
        // `created_by` (152819 here) must never leak into it.
        assert_eq!(events[0].applicant_user_id, None);
        assert_eq!(events[0].applicant_actor_id, "x:applicant");
        assert_eq!(events[0].target_bot_id, "x:target");
        // Approver/recipient = the target bot's owner.
        assert_eq!(events[0].recipient_user_ids, vec!["85020".to_string()]);
    }
    /// Notification transport that always fails, standing in for a backend
    /// work-order API rejection (for example a 401 from the intake endpoint).
    struct FailingFriendConnectNotificationPort;

    #[async_trait]
    impl FriendConnectNotificationPort for FailingFriendConnectNotificationPort {
        async fn notify(&self, _command: FriendConnectNotificationCommand) -> ServiceResult<()> {
            Err(ServiceError::InternalError(
                "work-order notification rejected".to_string(),
            ))
        }
    }

    /// Spec §12.3: the adapter may degrade to a no-op on backend rejection —
    /// the friend request itself must stay runnable. A notification failure
    /// after the pending rows are written must not turn the create into a 500.
    #[tokio::test]
    async fn notification_port_failure_does_not_fail_create_connect() {
        let (eg, pp, rq, bc, db) = assemble().await;
        seed_bot(&db, "x:notify_fail", "protected", "protected", "APPROVAL", "online", Some("85020")).await;
        let svc = service_with_notification(
            &eg,
            &pp,
            &rq,
            &bc,
            Arc::new(FailingFriendConnectNotificationPort),
        );
        let res = svc
            .create_connect("human_1", "x:notify_fail", Some("hi".into()), None)
            .await
            .expect("a notification failure must not fail the pending connect");
        assert_eq!(res.status, ConnectStatus::Pending);
        assert!(
            !res.request_ids.is_empty(),
            "the pending request ids are still returned"
        );
        // The pending rows were written before the notification attempt and
        // must survive its failure.
        let pending = rq
            .list_inbox("x:notify_fail", "dev", Some(RequestStatus::Pending))
            .await.expect("request listing");
        assert!(
            pending
                .iter()
                .any(|request| request.request_id == res.request_ids[0]),
            "pending row must survive the notification failure: {pending:?}"
        );
    }

    /// AC-6: a repeated create that hits the existing pending row must retry
    /// the owner notification instead of silently returning. Without the retry
    /// a single transient notification failure (empty recipients or a backend
    /// intake rejection) is frozen forever and the pending request deadlocks.
    #[tokio::test]
    async fn pending_request_retries_notification_on_idempotent_create() {
        let (eg, pp, rq, bc, db) = assemble().await;
        seed_bot(&db, "x:pending_idem", "protected", "protected", "APPROVAL", "online", Some("85020")).await;
        let recorder = RecordingFriendConnectNotificationPort::default();
        let events = recorder.events.clone();
        let svc = service_with_notification(&eg, &pp, &rq, &bc, Arc::new(recorder));
        let first = svc
            .create_connect("human_1", "x:pending_idem", Some("hi".into()), None)
            .await
            .expect("first pending");
        let second = svc
            .create_connect("human_1", "x:pending_idem", None, None)
            .await
            .expect("idempotent pending");
        // No new row is inserted; the existing request id is returned.
        assert_eq!(first.request_ids, second.request_ids);
        let events = events.lock().await;
        assert_eq!(
            events.len(),
            2,
            "re-applying retries the owner approval notification"
        );
        assert_eq!(events[0].kind, FriendConnectNotificationKind::ApprovalRequested);
        assert_eq!(events[1].kind, FriendConnectNotificationKind::ApprovalRequested);
        assert_eq!(events[1].request_ids, first.request_ids);
        assert_eq!(events[1].applicant_actor_id, "human_1");
        assert_eq!(events[1].target_bot_id, "x:pending_idem");
        assert_eq!(events[1].recipient_user_ids, vec!["85020".to_string()]);
        // The retry reproduces the stored request's message, not this call's
        // (absent) one, so the owner still sees the original reason.
        assert_eq!(events[1].message.as_deref(), Some("hi"));
    }

    #[tokio::test]
    async fn pending_retry_respects_current_target_policy() {
        for (status, visibility, friend_ext) in [
            ("hidden", "protected", "{}"),
            ("online", "private", "{}"),
            ("online", "protected", r#"{"view_scope_user_friend_deps":["another-department"]}"#),
        ] {
            let (eg, pp, rq, bc, db) = assemble().await;
            let target = "x:policy_retry";
            seed_bot(&db, target, "public", "protected", "APPROVAL", "online", Some("85020")).await;
            let recorder = RecordingFriendConnectNotificationPort::default();
            let events = recorder.events.clone();
            let svc = DbConnectService::new(
                eg, pp, rq, bc,
                Some(Arc::new(StaticUserDirectoryPlugin {
                    departments: Arc::new(std::collections::HashMap::from([(
                        "1".to_owned(), "applicant-department".to_owned(),
                    )])),
                })),
                Arc::new(recorder),
                Arc::new(bcs_service_api::NoopFriendAuthSyncPort),
                "dev".to_owned(),
            );
            let first = svc.create_connect("human_1", target, None, None).await.unwrap();
            assert_eq!(first.status, ConnectStatus::Pending);
            assert_eq!(events.lock().await.len(), 1);

            db.execute(DbStatement::with_params(
                "UPDATE bcs_bots SET status = ?, user_visibility = ?, friend_ext = ? WHERE bot_uuid = ?",
                vec![status.into(), visibility.into(), friend_ext.into(), target.into()],
            )).await.unwrap();
            let retry = svc.create_connect("human_1", target, None, None).await.unwrap();
            assert_eq!(retry.status, ConnectStatus::Pending);
            assert_eq!(retry.request_ids, first.request_ids);
            assert_eq!(events.lock().await.len(), 1, "{status}, {visibility}, {friend_ext}");

            db.execute(DbStatement::with_params(
                "UPDATE bcs_bots SET status = 'online', user_visibility = 'protected', friend_ext = '{}' WHERE bot_uuid = ?",
                vec![target.into()],
            )).await.unwrap();
            let retry = svc.create_connect("human_1", target, None, None).await.unwrap();
            assert_eq!(retry.request_ids, first.request_ids);
            assert_eq!(events.lock().await.len(), 2, "allowing the applicant again restores retries");
        }
    }

    #[tokio::test]
    async fn pending_bot_retry_uses_bot_visibility_and_does_not_notify_for_mirror() {
        let (eg, pp, rq, bc, db) = assemble().await;
        let (applicant, target) = ("x:retry_from", "x:retry_to");
        seed_bot(&db, applicant, "public", "public", "APPROVAL", "online", Some("85021")).await;
        seed_bot(&db, target, "public", "public", "APPROVAL", "online", Some("85020")).await;
        let recorder = RecordingFriendConnectNotificationPort::default();
        let events = recorder.events.clone();
        let svc = service_with_notification(&eg, &pp, &rq, &bc, Arc::new(recorder));
        let first = svc.create_connect(applicant, target, None, None).await.unwrap();
        assert_eq!(first.status, ConnectStatus::Pending);
        let reverse = svc.create_connect(target, applicant, None, None).await.unwrap();
        assert_eq!(reverse.status, ConnectStatus::Pending);
        assert_eq!(reverse.request_ids, vec![first.request_ids[0].clone()]);
        assert_eq!(events.lock().await.len(), 1);

        db.execute(DbStatement::with_params(
            "UPDATE bcs_bots SET visibility = 'private' WHERE bot_uuid = ?",
            vec![target.into()],
        )).await.unwrap();
        let retry = svc.create_connect(applicant, target, None, None).await.unwrap();
        assert_eq!(retry.status, ConnectStatus::Pending);
        assert_eq!(retry.request_ids, reverse.request_ids);
        assert_eq!(events.lock().await.len(), 1);
    }

    /// Records every attempt and rejects it, so a best-effort retry is
    /// observable as an attempt that left the returned status unchanged.
    #[derive(Clone, Default)]
    struct RecordingFailingNotificationPort {
        attempts: Arc<tokio::sync::Mutex<usize>>,
    }

    #[async_trait]
    impl FriendConnectNotificationPort for RecordingFailingNotificationPort {
        async fn notify(&self, _command: FriendConnectNotificationCommand) -> ServiceResult<()> {
            *self.attempts.lock().await += 1;
            Err(ServiceError::InternalError(
                "work-order notification rejected".to_string(),
            ))
        }
    }

    #[tokio::test]
    async fn pending_request_retry_failure_keeps_pending_status() {
        // The retry is best-effort: a failing notification transport must not
        // turn the idempotent re-create into an error (Spec §12.3), but the
        // retry must still be attempted.
        let (eg, pp, rq, bc, db) = assemble().await;
        seed_bot(&db, "x:pending_retry_fail", "protected", "protected", "APPROVAL", "online", Some("85020")).await;
        let recorder = RecordingFailingNotificationPort::default();
        let attempts = recorder.attempts.clone();
        let svc = service_with_notification(&eg, &pp, &rq, &bc, Arc::new(recorder));
        let first = svc
            .create_connect("human_1", "x:pending_retry_fail", None, None)
            .await
            .expect("first pending");
        let second = svc
            .create_connect("human_1", "x:pending_retry_fail", None, None)
            .await
            .expect("retry failure must not fail the re-create");
        assert_eq!(first.request_ids, second.request_ids);
        assert_eq!(second.status, ConnectStatus::Pending);
        assert_eq!(
            *attempts.lock().await,
            2,
            "initial create plus the idempotent re-create each attempt a notification"
        );
    }

    /// AC-5: unfriend clears residual pending Connect rows for the pair so a
    /// later re-apply starts clean (`direction=sent&status=pending` is empty).
    #[tokio::test]
    async fn revoke_friend_clears_pending_human_to_bot_request() {
        let (eg, pp, rq, bc, db) = assemble().await;
        seed_bot(&db, "x:revoke_pending", "protected", "protected", "APPROVAL", "online", Some("85020")).await;
        let svc = service_with_notification(
            &eg,
            &pp,
            &rq,
            &bc,
            Arc::new(RecordingFriendConnectNotificationPort::default()),
        );
        let pending = svc
            .create_connect("human_1", "x:revoke_pending", None, None)
            .await
            .expect("pending connect");
        assert_eq!(pending.status, ConnectStatus::Pending);
        assert!(
            !rq.list_inbox("x:revoke_pending", "dev", Some(RequestStatus::Pending))
                .await
                .expect("inbox before revoke")
                .is_empty(),
            "a pending row exists before revoke"
        );

        svc.revoke_friend("human_1", "x:revoke_pending", None)
            .await
            .expect("revoke clears pending");

        let after = rq
            .list_inbox("x:revoke_pending", "dev", Some(RequestStatus::Pending))
            .await
            .expect("inbox after revoke");
        assert!(
            after.is_empty(),
            "no residual pending request after unfriend: {after:?}"
        );
    }

    /// AC-5 (bot↔bot): both the forward and the generated reverse pending rows
    /// are cleared, leaving neither bot's inbox with a pending Connect request.
    #[tokio::test]
    async fn revoke_friend_clears_bot_pair_pending_requests() {
        let (eg, pp, rq, bc, db) = assemble().await;
        seed_bot(&db, "x:bot_a", "protected", "protected", "APPROVAL", "online", Some("85020")).await;
        seed_bot(&db, "x:bot_b", "protected", "protected", "APPROVAL", "online", Some("85020")).await;
        let svc = service_with_notification(
            &eg,
            &pp,
            &rq,
            &bc,
            Arc::new(RecordingFriendConnectNotificationPort::default()),
        );
        let pending = svc
            .create_connect("x:bot_a", "x:bot_b", None, None)
            .await
            .expect("bot→bot pending connect");
        assert_eq!(pending.status, ConnectStatus::Pending);
        assert_eq!(pending.request_ids.len(), 2, "forward + reverse pending rows");

        svc.revoke_friend("x:bot_a", "x:bot_b", None)
            .await
            .expect("revoke clears both directions");

        for bot in ["x:bot_a", "x:bot_b"] {
            let after = rq
                .list_inbox(bot, "dev", Some(RequestStatus::Pending))
                .await
                .expect("inbox after revoke");
            assert!(
                after.is_empty(),
                "no residual pending request for {bot}: {after:?}"
            );
        }
    }

    #[tokio::test]
    async fn pending_friend_request_notifies_current_authority_owner_after_transfer() {
        // The approval notification must reach the CURRENT authority owner —
        // not the historical `created_by` fact. Here the legacy creator is
        // 85020 while the post-transfer authority state (ownership_version 2
        // + the approved owner edge) names bob.
        let (eg, pp, rq, bc, db) = assemble().await;
        seed_bot(&db, "x:moved", "protected", "protected", "APPROVAL", "online", Some("85020")).await;
        db.execute(DbStatement::with_params(
            "UPDATE bcs_bots SET ownership_version = 2 WHERE bot_uuid = ?",
            vec![DbValue::from("x:moved")],
        ))
        .await
        .expect("bump ownership_version");
        eg.insert_grant(EdgeGrant {
            edge_id: 0,
            env: "dev".to_string(),
            from_id: "human_bob".to_string(),
            to_id: "x:moved".to_string(),
            grant_kind: GrantKind::Owner,
            grant_ref_id: 0,
            rules: None,
            status: EdgeStatus::Approved,
            originator_policy_type: OriginatorPolicyType::SameAsFrom,
            originator_policy_data: None,
        })
        .await
        .expect("seed current owner edge");
        let authority: Arc<dyn BotAuthorityRepoPort> =
            Arc::new(bcs_edge_permission_store::DbBotAuthorityStore::sqlite(
                db.clone(),
                "dev".to_string(),
            ));
        let recorder = RecordingFriendConnectNotificationPort::default();
        let events = recorder.events.clone();
        let svc = service_with_notification(&eg, &pp, &rq, &bc, Arc::new(recorder))
            .with_bot_authority_port(Some(authority));
        let res = svc
            .create_connect("human_1", "x:moved", Some("hi".into()), None)
            .await
            .expect("manual pending");
        assert_eq!(res.status, ConnectStatus::Pending);
        let events = events.lock().await;
        assert_eq!(events.len(), 1);
        assert_eq!(
            events[0].recipient_user_ids,
            vec!["bob".to_string()],
            "the current authority owner receives the notification, \
             not the historical creator 85020"
        );
    }

    // ── RemovedByOwner (owner-initiated friend removal) ────────────────────
    //
    // `ConnectService::revoke_friend_as_owner` transitions every friend edge
    // through the atomic conditional revoke and emits exactly one
    // `RemovedByOwner` notice for a non-empty transition set. The notice's
    // `applicant_actor_id` is the REMOVED party (human → the bootstrap
    // adapter emits HUMAN2BOT_FRIEND_REMOVED, bot → BOT2BOT_FRIEND_REMOVED;
    // that adapter mapping is pinned by the bcs crate's payload tests, so
    // these tests assert the port command that drives it end to end).

    #[tokio::test]
    async fn removed_by_owner_human_friend_notifies_the_removed_human() {
        let (eg, pp, rq, bc, db) = assemble().await;
        seed_bot(&db, "x:managed", "protected", "protected", "OPEN", "online", Some("85020")).await;
        let recorder = RecordingFriendConnectNotificationPort::default();
        let events = recorder.events.clone();
        let svc = service_with_notification(&eg, &pp, &rq, &bc, Arc::new(recorder));
        let created = svc
            .create_connect("human_1001", "x:managed", None, None)
            .await
            .expect("auto-approved friendship");
        assert_eq!(created.edge_ids.len(), 1);

        let revoked = svc
            .revoke_friend_as_owner("human_1001", "x:managed", None)
            .await
            .expect("owner removal succeeds");
        assert_eq!(revoked, created.edge_ids, "the friend edge transitioned");
        assert!(!eg.has_friend_edge("human_1001", "x:managed", "dev").await);

        let events = events.lock().await;
        assert_eq!(events.len(), 1, "exactly one RemovedByOwner notice");
        let event = &events[0];
        assert_eq!(event.kind, FriendConnectNotificationKind::RemovedByOwner);
        assert_eq!(event.env, "dev");
        assert_eq!(event.applicant_actor_id, "human_1001");
        assert_eq!(event.target_bot_id, "x:managed");
        assert_eq!(
            event.recipient_user_ids,
            vec!["1001".to_string()],
            "a removed human is notified at their staff_no"
        );
        assert_eq!(
            event.request_ids,
            created.edge_ids.iter().map(u64::to_string).collect::<Vec<_>>(),
            "request_ids carry the transitioned edge ids"
        );
    }

    #[tokio::test]
    async fn removed_by_owner_bot_friend_notifies_the_friend_bot_owner() {
        let (eg, pp, rq, bc, db) = assemble().await;
        seed_bot(&db, "x:managed", "protected", "protected", "OPEN", "online", Some("85020")).await;
        seed_bot(&db, "x:friend", "protected", "protected", "OPEN", "online", Some("86300")).await;
        let recorder = RecordingFriendConnectNotificationPort::default();
        let events = recorder.events.clone();
        let svc = service_with_notification(&eg, &pp, &rq, &bc, Arc::new(recorder));
        let created = svc
            .create_connect("x:managed", "x:friend", None, None)
            .await
            .expect("bot↔bot friendship");
        assert_eq!(created.edge_ids.len(), 2);

        let revoked = svc
            .revoke_friend_as_owner("x:managed", "x:friend", None)
            .await
            .expect("owner removal succeeds");
        assert_eq!(revoked.len(), 2, "both friend edges transitioned");
        assert!(!eg.has_friend_edge("x:managed", "x:friend", "dev").await);

        let events = events.lock().await;
        assert_eq!(events.len(), 1, "exactly one RemovedByOwner notice");
        let event = &events[0];
        assert_eq!(event.kind, FriendConnectNotificationKind::RemovedByOwner);
        assert_eq!(event.applicant_actor_id, "x:friend");
        assert_eq!(event.target_bot_id, "x:managed");
        assert_eq!(
            event.recipient_user_ids,
            vec!["86300".to_string()],
            "a removed Bot's notice goes to that Bot's owner, not the remover"
        );
    }

    #[tokio::test]
    async fn removed_by_owner_without_friend_bot_config_skips_the_notice() {
        // Review Focus #6: the friend Bot's config cannot be loaded (bot
        // deleted/unregistered) → WARN and skip the notice; the removal
        // itself still succeeds.
        let (eg, pp, rq, bc, db) = assemble().await;
        seed_bot(&db, "x:managed", "protected", "protected", "OPEN", "online", Some("85020")).await;
        seed_bot(&db, "x:ghost", "protected", "protected", "OPEN", "online", Some("86300")).await;
        let recorder = RecordingFriendConnectNotificationPort::default();
        let events = recorder.events.clone();
        let svc = service_with_notification(&eg, &pp, &rq, &bc, Arc::new(recorder));
        svc.create_connect("x:managed", "x:ghost", None, None)
            .await
            .expect("bot↔bot friendship");
        db.execute(DbStatement::with_params(
            "DELETE FROM bcs_bots WHERE bot_uuid = ?",
            vec![DbValue::from("x:ghost")],
        ))
        .await
        .expect("drop the friend Bot config row");

        let revoked = svc
            .revoke_friend_as_owner("x:managed", "x:ghost", None)
            .await
            .expect("removal succeeds even when the notice cannot be addressed");
        assert_eq!(revoked.len(), 2, "both friend edges still transition");
        assert!(!eg.has_friend_edge("x:managed", "x:ghost", "dev").await);
        assert!(
            events.lock().await.is_empty(),
            "no resolvable friend-Bot config → the notice is skipped (WARN)"
        );
    }

    #[tokio::test]
    async fn removed_by_owner_notification_failure_keeps_the_removal() {
        // Review Focus #4: the work-order intake down → WARN + the removal
        // still returns the transitioned edges.
        let (eg, pp, rq, bc, db) = assemble().await;
        seed_bot(&db, "x:managed", "protected", "protected", "OPEN", "online", Some("85020")).await;
        let svc = service_with_notification(
            &eg,
            &pp,
            &rq,
            &bc,
            Arc::new(FailingFriendConnectNotificationPort),
        );
        let created = svc
            .create_connect("human_1001", "x:managed", None, None)
            .await
            .expect("auto-approved friendship");

        let revoked = svc
            .revoke_friend_as_owner("human_1001", "x:managed", None)
            .await
            .expect("a notification failure must not fail the removal");
        assert_eq!(revoked, created.edge_ids);
        assert!(!eg.has_friend_edge("human_1001", "x:managed", "dev").await);
    }

    #[tokio::test]
    async fn pending_friend_request_falls_back_to_created_by_when_ownership_uninitialized() {
        // Legacy bots (ownership_version = 0) have no authority owner edge:
        // the strict ownership read errors and the recipients degrade to the
        // historical `created_by` so unmigrated bots keep their existing
        // notification behavior.
        let (eg, pp, rq, bc, db) = assemble().await;
        seed_bot(&db, "x:legacy", "protected", "protected", "APPROVAL", "online", Some("85020")).await;
        let authority: Arc<dyn BotAuthorityRepoPort> =
            Arc::new(bcs_edge_permission_store::DbBotAuthorityStore::sqlite(
                db.clone(),
                "dev".to_string(),
            ));
        let recorder = RecordingFriendConnectNotificationPort::default();
        let events = recorder.events.clone();
        let svc = service_with_notification(&eg, &pp, &rq, &bc, Arc::new(recorder))
            .with_bot_authority_port(Some(authority));
        let res = svc
            .create_connect("human_1", "x:legacy", None, None)
            .await
            .expect("manual pending");
        assert_eq!(res.status, ConnectStatus::Pending);
        let events = events.lock().await;
        assert_eq!(events.len(), 1);
        assert_eq!(events[0].recipient_user_ids, vec!["85020".to_string()]);
    }

    /// Owner-initiated removal is a second unfriend entry point. It must clear
    /// pending Connect rows exactly like caller-side self-removal, otherwise a
    /// leftover pending row blocks a fresh re-apply.
    #[tokio::test]
    async fn revoke_friend_as_owner_clears_pending_human_to_bot_request() {
        let (eg, pp, rq, bc, db) = assemble().await;
        seed_bot(
            &db,
            "x:owner_pending",
            "protected",
            "protected",
            "APPROVAL",
            "online",
            Some("85020"),
        )
        .await;
        let svc = service_with_notification(
            &eg,
            &pp,
            &rq,
            &bc,
            Arc::new(RecordingFriendConnectNotificationPort::default()),
        );
        let pending = svc
            .create_connect("human_1", "x:owner_pending", None, None)
            .await
            .expect("pending connect");
        assert_eq!(pending.status, ConnectStatus::Pending);

        svc.revoke_friend_as_owner("human_1", "x:owner_pending", None)
            .await
            .expect("owner revoke clears pending");

        let after = rq
            .list_inbox("x:owner_pending", "dev", Some(RequestStatus::Pending))
            .await
            .expect("inbox after owner revoke");
        assert!(
            after.is_empty(),
            "no residual pending request after owner removal: {after:?}"
        );
    }
