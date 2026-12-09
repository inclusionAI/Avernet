use super::*;

#[tokio::test]
async fn partial_bot_pair_needs_a_fresh_approval() {
    for (from, to) in [("atomic:a", "atomic:b"), ("atomic:b", "atomic:a")] {
        let (db, sync, notices) = bot_friend_fixture().await;
        let service = service_on_db(db.clone(), sync, notices);
        let edges = DbEdgeGrantStore::sqlite(db.clone());
        let original = service.create_connect("atomic:a", "atomic:b", None, None).await.unwrap();
        edges.revoke_grant(original.edge_ids[1], "dev").await.unwrap();
        assert!(service.approve(&original.request_ids[0], "atomic:b", None).await.unwrap().is_empty());
        db.execute(DbStatement::new("UPDATE bcs_bots SET friend_check_in_strategy='APPROVAL'")).await.unwrap();
        let pending = service.create_connect(from, to, None, None).await.unwrap();
        assert_eq!(pending.status, ConnectStatus::Pending);
        assert!(!edges.has_friend_edge(from, to, "dev").await.unwrap());
        let replay = service.create_connect(to, from, None, None).await.unwrap();
        assert_eq!(replay.request_ids, vec![pending.request_ids[0].clone()]);
        assert_eq!(service.approve(&pending.request_ids[0], to, None).await.unwrap().len(), 2);
        assert!(edges.has_friend_edge(from, to, "dev").await.unwrap());
        assert!(service.create_connect(from, to, None, None).await.unwrap().request_ids.is_empty());
    }
}

#[tokio::test]
async fn an_orphan_connect_can_be_closed_but_never_approved() {
    for (terminal, from, to) in [
        (RequestStatus::Cancelled, "atomic:a", "atomic:b"),
        (RequestStatus::Rejected, "atomic:b", "atomic:a"),
    ] {
        let (db, sync, notices) = bot_friend_fixture().await;
        let service = service_on_db(db.clone(), sync, notices);
        db.execute(DbStatement::new("UPDATE bcs_bots SET friend_check_in_strategy='APPROVAL'")).await.unwrap();
        // A pre-atomic Connect writer committed only its forward v4 request.
        let id = "00000000000040008000000000000001";
        db.execute(DbStatement::with_params(
            "INSERT INTO permission_requests (request_id,env,from_id,to_id,request_kind,status,created_by) \
             VALUES (?,'dev','atomic:a','atomic:b','connect','pending','atomic:a')", vec![id.into()],
        )).await.unwrap();
        assert!(service.approve(id, "owner-b", None).await.is_err());
        assert_eq!(service.get_request(id).await.unwrap().status, RequestStatus::Pending);
        assert!(raw_grant_statuses(&db).await.is_empty());

        if terminal == RequestStatus::Cancelled {
            service.cancel(id).await.unwrap();
        } else {
            service.reject(id, "owner-b", None).await.unwrap();
        }
        assert_eq!(service.get_request(id).await.unwrap().status, terminal);
        assert!(raw_grant_statuses(&db).await.is_empty());
        let fresh = service.create_connect(from, to, None, None).await.unwrap();
        assert_eq!(fresh.request_ids.len(), 2, "a fresh pair, not the stale pending ID");
        assert!(!fresh.request_ids.iter().any(|new_id| new_id == id));
    }
}

#[tokio::test]
async fn a_decision_never_uses_a_newer_requests_reverse() {
    let (db, sync, notices) = bot_friend_fixture().await;
    let service = service_on_db(db.clone(), sync, notices);
    db.execute(DbStatement::new(
        "UPDATE bcs_bots SET friend_check_in_strategy='APPROVAL'",
    ))
    .await
    .unwrap();
    let older = service
        .create_connect("atomic:a", "atomic:b", None, None)
        .await
        .unwrap();
    service
        .reject(&older.request_ids[0], "owner-b", None)
        .await
        .unwrap();
    let newer = service
        .create_connect("atomic:a", "atomic:b", None, None)
        .await
        .unwrap();
    // Reconstruct two outstanding pairs, as from concurrent pre-cutover writers.
    db.execute(DbStatement::new(
        "UPDATE permission_requests SET status='pending'",
    ))
    .await
    .unwrap();
    service.cancel(&older.request_ids[0]).await.unwrap();
    assert_eq!(
        service
            .get_request(&older.request_ids[1])
            .await
            .unwrap()
            .status,
        RequestStatus::Cancelled
    );
    assert_eq!(
        service
            .get_request(&newer.request_ids[1])
            .await
            .unwrap()
            .status,
        RequestStatus::Pending
    );
    assert_eq!(
        service
            .approve(&newer.request_ids[0], "owner-b", None)
            .await
            .unwrap()
            .len(),
        2
    );
}

/// Force two independently composed services past their advisory reads before either writes.
struct CreateBarrierDb {
    inner: Arc<LocalSqliteDbPlugin>,
    gate: Barrier,
}
#[async_trait]
impl DbPlugin for CreateBarrierDb {
    async fn query(&self, s: DbStatement) -> bcs_db_api::DbResult<Vec<bcs_db_api::DbRow>> {
        self.inner.query(s).await
    }
    async fn execute(&self, s: DbStatement) -> bcs_db_api::DbResult<bcs_db_api::DbExecuteResult> {
        self.inner.execute(s).await
    }
    async fn health_check(&self) -> bcs_db_api::DbResult<bcs_db_api::DbHealth> {
        self.inner.health_check().await
    }
    async fn transaction(
        &self,
        s: Vec<bcs_db_api::DbTransactionStep>,
    ) -> bcs_db_api::DbResult<Vec<bcs_db_api::DbTransactionStepResult>> {
        self.gate.wait().await;
        self.inner.transaction(s).await
    }
}

#[tokio::test]
async fn concurrent_creators_share_one_request_and_one_notification() {
    for (auto, opposite) in [(false, false), (false, true), (true, false)] {
        let (db, sync, notices) = bot_friend_fixture().await;
        if !auto {
            db.execute(DbStatement::new(
                "UPDATE bcs_bots SET friend_check_in_strategy='APPROVAL'",
            ))
            .await
            .unwrap();
        }
        let gated = Arc::new(CreateBarrierDb {
            inner: db.clone(),
            gate: Barrier::new(2),
        });
        let a = service_on_db(gated.clone(), sync.clone(), notices.clone());
        let b = service_on_db(gated, sync, notices.clone());
        let (from, to) = if opposite {
            ("atomic:b", "atomic:a")
        } else {
            ("atomic:a", "atomic:b")
        };
        let (first, second) = tokio::join!(
            a.create_connect("atomic:a", "atomic:b", None, None),
            b.create_connect(from, to, None, None)
        );
        let (first, second) = (first.unwrap(), second.unwrap());
        let rows = db
            .query(DbStatement::new(
                "SELECT request_id FROM permission_requests",
            ))
            .await
            .unwrap();
        assert_eq!(rows.len(), 2, "one logical Bot↔Bot request, not two");
        if auto {
            assert_ne!(first.auto_accepted, second.auto_accepted);
        } else {
            assert_eq!(first.request_ids[0], second.request_ids[0]);
            assert_eq!(notices.events.lock().await.len(), 1);
        }
    }
}

#[tokio::test]
async fn historical_unlinked_pairs_are_never_matched_by_recency() {
    let (db, sync, notices) = bot_friend_fixture().await;
    let svc = service_on_db(db.clone(), sync, notices);
    db.execute(DbStatement::new("INSERT INTO permission_requests (request_id,env,from_id,to_id,request_kind,status,created_by) VALUES \
        ('old-forward','dev','atomic:a','atomic:b','connect','pending','atomic:a'), \
        ('old-reverse','dev','atomic:b','atomic:a','connect','pending','atomic:a'), \
        ('other-forward','dev','atomic:a','atomic:b','connect','pending','atomic:a')")).await.unwrap();
    assert!(svc.approve("old-forward", "owner-b", None).await.is_err());
    assert_eq!(
        svc.get_request("old-reverse").await.unwrap().status,
        RequestStatus::Pending
    );
    assert!(raw_grant_statuses(&db).await.is_empty());
    // Once there is only one possible user-authored pending request, preserve
    // the historical two-row protocol without associating an older terminal row.
    db.execute(DbStatement::new(
        "UPDATE permission_requests SET status='rejected' WHERE request_id='other-forward'",
    ))
    .await
    .unwrap();
    svc.reject("old-forward", "owner-b", None).await.unwrap();
    assert_eq!(
        svc.get_request("old-reverse").await.unwrap().status,
        RequestStatus::Rejected
    );
    db.execute(DbStatement::new(
        "UPDATE permission_requests SET status='pending' WHERE request_id='other-forward'",
    ))
    .await
    .unwrap();
    assert!(svc.approve("other-forward", "owner-b", None).await.is_err());
    assert!(raw_grant_statuses(&db).await.is_empty());
    assert_eq!(
        svc.get_request("old-reverse").await.unwrap().status,
        RequestStatus::Rejected
    );
}

#[tokio::test]
async fn reject_pending_forward_preserves_already_cancelled_mirror() {
    let (db, sync, notices) = bot_friend_fixture().await;
    let svc = service_on_db(db.clone(), sync, notices);
    db.execute(DbStatement::new("UPDATE bcs_bots SET friend_check_in_strategy='APPROVAL'")).await.unwrap();
    let ids = svc.create_connect("atomic:a", "atomic:b", None, None).await.unwrap().request_ids;
    // Simulate a partial historical decision on the linked mirror. Its audit
    // fields belong to that decision and must not be overwritten by a reject.
    db.execute(DbStatement::with_params("UPDATE permission_requests SET status='cancelled', decided_by='original', decision_reason='withdrawn', decided_at=CURRENT_TIMESTAMP WHERE request_id=?", vec![ids[1].as_str().into()])).await.unwrap();
    let mirror = svc.get_request(&ids[1]).await.unwrap();
    assert_eq!(svc.get_request(&ids[0]).await.unwrap().status, RequestStatus::Pending);
    assert!(svc.approve(&ids[0], "owner-b", None).await.is_err());
    assert_eq!(svc.get_request(&ids[0]).await.unwrap().status, RequestStatus::Pending);
    svc.reject(&ids[0], "owner-b", Some("declined".into())).await.unwrap();
    svc.reject(&ids[0], "owner-b", None).await.unwrap();
    assert_eq!(svc.get_request(&ids[0]).await.unwrap().status, RequestStatus::Rejected);
    assert_eq!(svc.get_request(&ids[1]).await.unwrap(), mirror);
    assert!(raw_grant_statuses(&db).await.is_empty());
}

#[tokio::test]
async fn a_generated_mirror_cannot_be_cancelled_directly() {
    let (db, sync, notices) = bot_friend_fixture().await;
    let svc = service_on_db(db.clone(), sync, notices);
    db.execute(DbStatement::new("UPDATE bcs_bots SET friend_check_in_strategy='APPROVAL'")).await.unwrap();
    let pair = svc.create_connect("atomic:a", "atomic:b", None, None).await.unwrap().request_ids;
    assert!(matches!(svc.cancel(&pair[1]).await, Err(ServiceError::Forbidden(_))));
    for id in &pair {
        assert_eq!(svc.get_request(id).await.unwrap().status, RequestStatus::Pending);
    }
    svc.cancel(&pair[0]).await.unwrap();
    assert!(matches!(svc.cancel(&pair[1]).await, Err(ServiceError::Forbidden(_))));
}
