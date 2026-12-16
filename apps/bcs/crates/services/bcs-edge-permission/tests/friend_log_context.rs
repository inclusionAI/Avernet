//! Real Connect + SQLite writers retain the ingress log context through approval and revocation.
use std::sync::Arc;
use bcs_edge_permission::DbConnectService;
use bcs_service_api::application::connect::{ConnectService, ConnectStatus};
use bcs_service_api::port::{NoopFriendAuthSyncPort, NoopFriendConnectNotificationPort};
use bcs_edge_log_context::*;
use bcs_service_api::RequestAuthHeaders;
#[path = "support/friend_auth.rs"]
mod support;

fn context(request_id: &str, subject: EdgeLogSubject) -> EdgeLogContext {
    EdgeLogContext { request_id: Some(request_id.into()), trace_id: Some(format!("trace-{request_id}")), subject: Some(subject) }
}
fn secret_auth() -> Option<RequestAuthHeaders> {
    Some(RequestAuthHeaders { authorization: Some("Bearer do-not-log-token".into()), cookie: Some("do-not-log-cookie".into()),
        forwarded_headers: vec![("x-avernet-principal".into(), "do-not-log-principal".into())] })
}

#[tokio::test]
async fn connect_approval_auto_grant_and_both_revoke_paths_retain_current_request_subject() {
    let (edges, profiles, requests, bots, db) = support::assemble().await;
    support::seed_bot(&db, "A", "OPEN").await;
    support::seed_bot(&db, "B", "APPROVAL").await;
    support::seed_bot(&db, "C", "OPEN").await;
    let service = DbConnectService::new(edges, profiles, requests, bots, None,
        Arc::new(NoopFriendConnectNotificationPort), Arc::new(NoopFriendAuthSyncPort), "dev".into());
    let (_, events) = bcs_test_support::capture_request_logs("outer-capture", async {
        let pending = with_edge_log_context(context("http-create", EdgeLogSubject::Bot("A".into())),
            service.create_connect("A", "B", None, secret_auth())).await.expect("pending");
        assert_eq!(pending.status, ConnectStatus::Pending);
        with_edge_log_context(context("http-accept", EdgeLogSubject::User("approver".into())),
            service.approve(&pending.request_ids[0], "B", secret_auth())).await.expect("approve");
        with_edge_log_context(context("http-revoke", EdgeLogSubject::Bot("A".into())),
            service.revoke_friend("A", "B", secret_auth())).await.expect("revoke");
        let auto = with_edge_log_context(context("http-auto", EdgeLogSubject::Bot("A".into())),
            service.create_connect("A", "C", None, secret_auth())).await.expect("auto");
        assert_eq!(auto.status, ConnectStatus::Approved);
        with_edge_log_context(context("http-owner", EdgeLogSubject::User("owner".into())),
            service.revoke_friend_as_owner("A", "C", secret_auth())).await.expect("owner revoke");
    }).await;
    let logs: Vec<_> = events.iter().filter(|e| e["target"] == "bcs_edge_grants").collect();
    assert_eq!(logs.len(), 8);
    for (request, operation, subject_type, actor) in [
        ("http-accept", "decide_connect", "user", "human_approver"),
        ("http-revoke", "revoke_friend_relation", "bot", "A"),
        ("http-auto", "create_connect_requests", "bot", "A"),
        ("http-owner", "revoke_friend_relation", "user", "human_owner"),
    ] {
        let matching: Vec<_> = logs.iter().filter(|e| e["fields"]["request_id"] == request).collect();
        assert_eq!(matching.len(), 2, "{request}: {logs:?}");
        for event in matching {
            let f = &event["fields"];
            assert_eq!(f["operation"], operation);
            assert_eq!(f["caller_type"], subject_type);
            assert_eq!(f["actor_id"], actor);
            assert_eq!(f["providerId"], "missing");
            assert_eq!(f["traceId"], format!("trace-{request}"));
            assert_eq!(f["change"], if operation == "revoke_friend_relation" { "revoked" } else { "created" });
            assert!(!event.to_string().contains("do-not-log"));
        }
    }
    let business: Vec<_> = events.iter().filter(|e| e["target"] == "bcs_friend_relationships").collect();
    assert_eq!(business.len(), 4);
    for event in business {
        let f = &event["fields"];
        assert_eq!(f["changed_edges"], 2);
        let matching: Vec<_> = logs.iter().filter(|e| e["fields"]["request_id"] == f["request_id"]).collect();
        assert_eq!(matching.len(), 2);
        for dal in matching {
            for key in ["actor_id", "caller_type", "traceId", "env", "change"] {
                assert_eq!(dal["fields"][key], f[key]);
            }
            assert!(dal["fields"]["from_id"].is_string());
            assert!(dal["fields"]["to_id"].is_string());
        }
    }
    assert_eq!(current_edge_log_context(), EdgeLogContext::default());
}

#[tokio::test]
async fn failed_and_replayed_connect_transactions_do_not_fabricate_grant_logs() {
    use bcs_db_api::{DbPlugin, DbStatement};
    let (edges, profiles, requests, bots, db) = support::assemble().await;
    support::seed_bot(&db, "A", "OPEN").await;
    support::seed_bot(&db, "C", "OPEN").await;
    let service = DbConnectService::new(edges, profiles, requests, bots, None,
        Arc::new(NoopFriendConnectNotificationPort), Arc::new(NoopFriendAuthSyncPort), "dev".into());
    db.execute(DbStatement::new("CREATE TRIGGER fail_connect_edge BEFORE INSERT ON edge_grants BEGIN SELECT RAISE(ABORT, 'injected-failure'); END")).await.unwrap();
    let (_, failed) = bcs_test_support::capture_request_logs("failed", async {
        assert!(service.create_connect("A", "C", None, None).await.is_err());
    }).await;
    assert!(!failed.iter().any(|event| event["target"] == "bcs_edge_grants" || event["target"] == "bcs_friend_relationships"));
    db.execute(DbStatement::new("DROP TRIGGER fail_connect_edge")).await.unwrap();
    let (_, granted) = bcs_test_support::capture_request_logs("grant", async {
        assert_eq!(service.create_connect("A", "C", None, None).await.unwrap().status, ConnectStatus::Approved);
    }).await;
    assert_eq!(granted.iter().filter(|event| event["target"] == "bcs_edge_grants").count(), 2);
    let (_, replay) = bcs_test_support::capture_request_logs("replay", async {
        assert_eq!(service.create_connect("A", "C", None, None).await.unwrap().status, ConnectStatus::Approved);
    }).await;
    assert!(!replay.iter().any(|event| event["target"] == "bcs_edge_grants" || event["target"] == "bcs_friend_relationships"));
}

#[tokio::test]
async fn partial_relation_revoke_logs_only_the_changed_direction() {
    let (edges, profiles, requests, bots, db) = support::assemble().await;
    support::seed_bot(&db, "A", "OPEN").await;
    support::seed_bot(&db, "B", "OPEN").await;
    let service = DbConnectService::new(edges.clone(), profiles, requests, bots, None,
        Arc::new(NoopFriendConnectNotificationPort), Arc::new(NoopFriendAuthSyncPort), "dev".into());
    let created = service.create_connect("A", "B", None, None).await.expect("create pair");
    assert_eq!(created.edge_ids.len(), 2);
    edges.revoke_grant(created.edge_ids[1], "dev").await.expect("leave one direction");

    let (_, events) = bcs_test_support::capture_request_logs("half", async {
        with_edge_log_context(context("http-half", EdgeLogSubject::Bot("A".into())),
            service.revoke_friend("A", "B", None)).await.expect("revoke one direction");
        with_edge_log_context(context("http-half-replay", EdgeLogSubject::Bot("A".into())),
            service.revoke_friend("A", "B", None)).await.expect("replay changes nothing");
    }).await;
    let data: Vec<_> = events.iter().filter(|e| e["target"] == "bcs_edge_grants").collect();
    assert_eq!(data.len(), 1);
    assert_eq!(data[0]["fields"]["request_id"], "http-half");
    assert_eq!(data[0]["fields"]["change"], "revoked");
    let business: Vec<_> = events.iter().filter(|e| e["target"] == "bcs_friend_relationships").collect();
    assert_eq!(business.len(), 1);
    assert_eq!(business[0]["fields"]["request_id"], "http-half");
    assert_eq!(business[0]["fields"]["changed_edges"], 1);
    let directions = business[0]["fields"]["directions"].as_str().expect("direction JSON");
    assert!(directions.contains(data[0]["fields"]["from_id"].as_str().expect("from id")));
    assert!(directions.contains(data[0]["fields"]["to_id"].as_str().expect("to id")));
}
