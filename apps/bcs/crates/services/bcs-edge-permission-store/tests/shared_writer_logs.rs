#![allow(clippy::unwrap_used, clippy::expect_used)]
use std::sync::{Arc, Mutex};
use bcs_db_api::{DbPlugin, DbStatement};
use bcs_domain::edge_permission::{EdgeGrant, EdgeStatus, GrantKind, OriginatorPolicyType};
use bcs_edge_permission_store::{DbEdgeGrantStore, EdgeGrantRepoPort};
use bcs_edge_log_context::*;
use tracing::instrument::WithSubscriber;
#[allow(dead_code)]
mod directed_support;

#[derive(Clone, Default)]
struct Log(Arc<Mutex<Vec<u8>>>);
impl std::io::Write for Log {
    fn write(&mut self, bytes: &[u8]) -> std::io::Result<usize> { self.0.lock().unwrap().extend_from_slice(bytes); Ok(bytes.len()) }
    fn flush(&mut self) -> std::io::Result<()> { Ok(()) }
}
impl Log { fn text(&self) -> String { String::from_utf8(self.0.lock().unwrap().clone()).unwrap() } }
fn grant(from: &str) -> EdgeGrant {
    EdgeGrant { edge_id: 0, env: "test".into(), from_id: from.into(), to_id: "target".into(),
        grant_kind: GrantKind::PermissionProfile, grant_ref_id: 1, rules: None,
        status: EdgeStatus::Approved, originator_policy_type: OriginatorPolicyType::Any, originator_policy_data: None }
}
fn context(request_id: &str, subject: EdgeLogSubject) -> EdgeLogContext {
    EdgeLogContext { request_id: Some(request_id.into()), trace_id: Some(format!("trace-{request_id}")), subject: Some(subject) }
}

#[tokio::test]
async fn shared_upsert_and_revoke_record_only_real_transitions() {
    let (db, _) = directed_support::fixture().await;
    let store = DbEdgeGrantStore::sqlite(db.clone());
    let log = Log::default(); let writer = log.clone();
    let subscriber = tracing_subscriber::fmt().with_ansi(false).with_writer(move || writer.clone()).finish();
    async {
        with_edge_log_context(context("http-create", EdgeLogSubject::User("alice".into())), async {
            let a = store.insert_grant(grant("A")).await.unwrap();
            store.insert_grant(grant("A")).await.unwrap(); // no relationship change.
            store.revoke_grant(a, "test").await.unwrap();
            assert_eq!(store.insert_grant(grant("A")).await.unwrap(), a); // reactivation.
        }).await;
        store.insert_grant(grant("background")).await.unwrap();
        // Failed writes still must not emit committed attribution.
        db.execute(DbStatement::new("CREATE TRIGGER fail_edge BEFORE INSERT ON edge_grants BEGIN SELECT RAISE(ABORT, 'test-failure'); END")).await.unwrap();
        let before = log.text().lines().filter(|l| l.contains("change committed")).count();
        assert!(store.insert_grant(grant("failed")).await.is_err());
        assert_eq!(before, log.text().lines().filter(|l| l.contains("change committed")).count());
    }.with_subscriber(subscriber).await;
    let text = log.text();
    let lines: Vec<_> = text.lines().filter(|l| l.contains("bcs_edge_grants:")).collect();
    assert_eq!(lines.len(), 4, "{text}");
    for line in &lines {
        let trace = if line.contains("http-create") { "trace-http-create" } else { "missing" };
        assert!(line.contains(&format!("traceId={trace}")), "{line}");
        assert!(line.contains("providerId=\"missing\""), "{line}");
        if line.contains("http-create") { assert!(line.contains("actor_id=human_alice") && line.contains("caller_type=\"user\"")); }
        else { assert!(line.contains("request_id=\"missing\"") && line.contains("actor_id=missing") && line.contains("caller_type=\"missing\"")); }
    }
    assert_eq!(lines.iter().filter(|line| line.contains("change=\"created\"")).count(), 2);
    assert_eq!(lines.iter().filter(|line| line.contains("change=\"revoked\"")).count(), 1);
    assert_eq!(lines.iter().filter(|line| line.contains("change=\"reactivated\"")).count(), 1);
    assert!(lines.iter().all(|line| line.contains("from_id=") && line.contains("to_id=target")));
    for forbidden in ["Authorization", "Bearer", "staff_no", "provider_id="] { assert!(!text.contains(forbidden)); }
}

#[tokio::test]
async fn concurrent_dal_logs_keep_each_callers_context() {
    let (db, _) = directed_support::fixture().await;
    let store = Arc::new(DbEdgeGrantStore::sqlite(db));
    let log = Log::default(); let writer = log.clone();
    let subscriber = tracing_subscriber::fmt().with_ansi(false).with_writer(move || writer.clone()).finish();
    let dispatch = tracing::Dispatch::new(subscriber);
    let barrier = Arc::new(tokio::sync::Barrier::new(8));
    let mut tasks = Vec::new();
    for n in 0..8 {
        let store = store.clone(); let barrier = barrier.clone();
        tasks.push(tokio::spawn(with_edge_log_context(context(&format!("req-{n}"), EdgeLogSubject::Bot(format!("bot-{n}"))), async move {
            barrier.wait().await;
            store.insert_grant(grant(&format!("bot-{n}"))).await.unwrap();
        }).with_subscriber(dispatch.clone())));
    }
    for task in tasks { task.await.unwrap(); }
    let text = log.text();
    assert_eq!(text.lines().count(), 8);
    for n in 0..8 {
        let line = text.lines().find(|l| l.contains(&format!("request_id=\"req-{n}\""))).unwrap();
        assert!(line.contains(&format!("traceId=trace-req-{n}")));
        assert!(line.contains(&format!("from_id=bot-{n}")) && line.contains(&format!("actor_id=bot-{n}")));
    }
}

#[tokio::test]
async fn ingress_trace_wins_and_ambient_remains_a_fallback() {
    use bcs_tracing_api::{Carrier, Context, LogCorrelation, NetworkTracer, ParentContext, RequestInfo, StartedTrace};
    struct Ambient;
    impl NetworkTracer for Ambient {
        fn start(&self, _: &RequestInfo<'_>, _: &Carrier, _: ParentContext<'_>) -> StartedTrace {
            panic!("log lookup must not start a network trace")
        }
        fn log_correlation(&self, _: &Context) -> Option<LogCorrelation> {
            LogCorrelation::new("traceId", "ambient-trace", "spanId", "ambient-span")
        }
    }
    let (db, _) = directed_support::fixture().await;
    let store = DbEdgeGrantStore::sqlite(db);
    let log = Log::default(); let writer = log.clone();
    let subscriber = tracing_subscriber::fmt().with_ansi(false).with_writer(move || writer.clone()).finish();
    bcs_tracing_api::with_provider(Some(Arc::new(Ambient)), bcs_tracing_api::with_context(Some(Arc::new(())), async {
        with_edge_log_context(context("ingress", EdgeLogSubject::Bot("A".into())), store.insert_grant(grant("A"))).await.unwrap();
        with_edge_log_context(EdgeLogContext::default(), store.insert_grant(grant("B"))).await.unwrap();
        with_edge_log_context(EdgeLogContext { trace_id: Some(String::new()), ..Default::default() }, store.insert_grant(grant("C"))).await.unwrap();
    })).with_subscriber(subscriber).await;
    let text = log.text();
    assert!(text.lines().find(|l| l.contains("from_id=A ")).unwrap().contains("traceId=trace-ingress"));
    for actor in ["B", "C"] {
        assert!(text.lines().find(|l| l.contains(&format!("from_id={actor} "))).unwrap().contains("traceId=ambient-trace"));
    }
}

#[tokio::test]
async fn owner_and_manager_edges_do_not_enter_relationship_audit() {
    let (db, _) = directed_support::fixture().await;
    let store = DbEdgeGrantStore::sqlite(db);
    let log = Log::default(); let writer = log.clone();
    let subscriber = tracing_subscriber::fmt().with_ansi(false).with_writer(move || writer.clone()).finish();
    async {
        for kind in [GrantKind::Owner, GrantKind::Manager] {
            let mut edge = grant("A"); edge.grant_kind = kind; edge.grant_ref_id = 0;
            let id = store.insert_grant(edge).await.unwrap();
            store.revoke_grant(id, "test").await.unwrap();
        }
    }.with_subscriber(subscriber).await;
    assert!(!log.text().contains("bcs_edge_grants:"));
}
