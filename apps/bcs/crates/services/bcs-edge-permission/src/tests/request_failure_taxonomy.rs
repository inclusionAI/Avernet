use super::*;

#[tokio::test]
async fn initial_decision_and_get_reads_do_not_map_db_failures_to_not_found() {
    for operation in ["approve", "reject", "cancel", "get"] {
        let (eg, pp, rq, bc, db) = assemble().await;
        seed_bot(&db, "strict:target", "protected", "protected", "APPROVAL", "online", Some("owner")).await;
        let service = service(&eg, &pp, &rq, &bc);
        let pending = service.create_connect("human_strict", "strict:target", None, None).await.unwrap();
        let request_id = pending.request_ids[0].clone();
        db.execute(DbStatement::new("DROP TABLE permission_requests")).await.unwrap();

        let result = match operation {
            "approve" => service.approve(&request_id, "owner", None).await.map(|_| ()),
            "reject" => service.reject(&request_id, "owner", None).await,
            "cancel" => service.cancel(&request_id).await,
            "get" => service.get_request(&request_id).await.map(|_| ()),
            _ => unreachable!(),
        };
        assert!(matches!(result, Err(ServiceError::InternalError(_))),
            "{operation}: query failure must propagate, got {result:?}");
    }
}

#[tokio::test]
async fn initial_decode_failures_do_not_become_missing_requests() {
    let (eg, pp, rq, bc, db) = assemble().await;
    seed_bot(&db, "strict:decode", "protected", "protected", "APPROVAL", "online", Some("owner")).await;
    let service = service(&eg, &pp, &rq, &bc);
    let pending = service.create_connect("human_strict", "strict:decode", None, None).await.unwrap();
    db.execute(DbStatement::new("UPDATE permission_requests SET gmt_modified = 'invalid-persisted-time'")).await.unwrap();

    let request_id = &pending.request_ids[0];
    assert!(matches!(service.approve(request_id, "owner", None).await,
        Err(ServiceError::InternalError(_))));
    assert!(matches!(service.get_request(request_id).await,
        Err(ServiceError::InternalError(_))));
    assert!(matches!(service.find_pending_self_connect("human_strict", "strict:decode").await,
        Err(ServiceError::InternalError(_))));
}

#[tokio::test]
async fn initial_duplicate_lookup_db_failure_is_not_a_missing_request() {
    let (eg, pp, rq, bc, db) = assemble().await;
    seed_bot(&db, "strict:duplicate", "protected", "protected", "APPROVAL", "online", Some("owner")).await;
    let service = service(&eg, &pp, &rq, &bc);
    service.create_connect("human_strict", "strict:duplicate", None, None).await.unwrap();
    db.execute(DbStatement::new("DROP TABLE permission_requests")).await.unwrap();

    let result = service.find_pending_self_connect("human_strict", "strict:duplicate").await;
    assert!(matches!(result, Err(ServiceError::InternalError(_))),
        "duplicate query failure must not become Ok(None), got {result:?}");
}
