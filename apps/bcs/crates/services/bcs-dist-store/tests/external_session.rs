#![allow(clippy::unwrap_used, reason = "test assertions")]

mod common;

use bcs_dist_model::{
    AgentId, GroupId, PrincipalId, SessionTarget, Sid, TaskScope, TenantId, TimestampMillis,
};
use bcs_dist_store::external_session::{ExternalSessionStats, StoreExternalSessionDirectory};
use bcs_service_api::port::{
    ExternalSession, ExternalSessionDirectoryPort, repo::distributed::common::StoreError,
};
use bcs_store_api::{StoreCapability, Version, document::DocumentStorePlugin};
use bcs_test_support::store_model::Model;
use common::Recorder;
use serde_json::json;
use std::{sync::Arc, time::Duration};

// Length-prefixed SHA-256 of "direct_agent", "agent-a", "customer:{same}/你好".
const KEY: &str = "bcn:v1:directory:shared:external-session:ce44136795875713d97eb90d5e5b5c4bdcb863d5ccfe206d11434ab33f0009ec";

fn proposal(sid: &str) -> ExternalSession {
    ExternalSession {
        scope: TaskScope {
            tenant: TenantId("tenant-a".into()),
            principal: PrincipalId("human:alice".into()),
        },
        target: SessionTarget::DirectAgent { agent: AgentId("agent-a".into()) },
        external_context_id: "customer:{same}/你好".into(),
        sid: Sid(sid.into()),
        created_at: TimestampMillis(10_000),
        expires_at_ms: TimestampMillis(0),
    }
}

fn directory(store: Arc<dyn DocumentStorePlugin>) -> StoreExternalSessionDirectory {
    StoreExternalSessionDirectory::new("shared", store).unwrap()
}

async fn lookup(
    directory: &dyn ExternalSessionDirectoryPort,
    entry: &ExternalSession,
) -> Result<Option<ExternalSession>, StoreError> {
    directory.lookup(&entry.scope, &entry.target, &entry.external_context_id).await
}

#[tokio::test]
async fn racing_gateways_route_to_the_same_winner_after_restart() {
    let store = Arc::new(Recorder::default());
    let first = directory(store.clone());
    let second = directory(store.clone());
    let delayed = proposal("s0001.first");
    let mut winner = proposal("s0034.second");
    winner.created_at = TimestampMillis(10_100);
    let pause = store.pause_after("before.document.create", KEY, 1);
    let (one, two) = tokio::join!(first.claim(&delayed), async {
        pause.reached().await;
        let result = second.claim(&winner).await;
        pause.resume();
        result
    });
    assert_eq!(one.unwrap(), winner);
    assert_eq!(two.unwrap(), winner);
    assert_eq!(store.calls(), [
        format!("document.create {KEY}"),
        format!("document.create {KEY}"),
        format!("document.read {KEY}"),
    ]);
    assert_eq!(store.model.read_document(KEY).await.unwrap().unwrap().version, Version(1));

    store.clear();
    assert_eq!(lookup(&directory(store.clone()), &delayed).await.unwrap(), Some(winner));
    assert_eq!(store.calls(), [format!("document.read {KEY}")]);
}

#[tokio::test]
async fn scope_mismatch_cannot_read_or_fork_a_binding() {
    let store = Arc::new(Recorder::default());
    let directory = directory(store.clone());
    let first = proposal("s0001.first");
    assert_eq!(lookup(&directory, &first).await.unwrap(), None);
    directory.claim(&first).await.unwrap();
    let mut other_tenant = proposal("s0002.second");
    other_tenant.scope.tenant = TenantId("tenant-b".into());
    let mut other_user = proposal("s0003.third");
    other_user.scope.principal = PrincipalId("human:bob".into());
    for other in [other_tenant, other_user] {
        let conflict = StoreError::Invalid { code: "external_session_scope_conflict".into() };
        assert_eq!(lookup(&directory, &other).await, Err(conflict.clone()));
        assert_eq!(directory.claim(&other).await, Err(conflict));
    }
    assert_eq!(lookup(&directory.clone(), &first).await.unwrap(), Some(first));
    assert_eq!(directory.stats(), ExternalSessionStats { lookup_hits: 1, claim_conflicts: 2 });
    assert_eq!(store.model.key_deadlines().len(), 1);
}

#[tokio::test]
async fn namespace_target_kind_target_id_and_opaque_context_isolate_bindings() {
    let store = Arc::new(Model::default());
    let shared = directory(store.clone());
    let first = proposal("s0001.first");
    shared.claim(&first).await.unwrap();
    let mut other_agent = proposal("s0002.second");
    other_agent.target = SessionTarget::DirectAgent { agent: AgentId("agent-b".into()) };
    let mut group = proposal("s0003.third");
    group.target = SessionTarget::Group { group: GroupId("agent-a".into()) };
    let mut other_context = proposal("s0004.fourth");
    other_context.external_context_id.push(' ');
    for other in [other_agent, group, other_context] {
        assert_eq!(lookup(&shared, &other).await.unwrap(), None);
        assert_eq!(shared.claim(&other).await.unwrap(), other);
    }
    let other = StoreExternalSessionDirectory::new("other", store.clone()).unwrap();
    assert_eq!(lookup(&other, &first).await.unwrap(), None);
    other.claim(&proposal("s0005.fifth")).await.unwrap();
    assert_eq!(lookup(&shared, &first).await.unwrap(), Some(first));
    assert_eq!(store.key_deadlines().len(), 5);
}

#[tokio::test]
async fn fixed_expiry_survives_lost_ack_and_retries_then_permits_a_new_binding() {
    let store = Arc::new(Model::default());
    store.advance(Duration::from_secs(10));
    let directory = directory(store.clone());
    let mut first = proposal("s0001.first");
    first.expires_at_ms = TimestampMillis(11_000);
    store.lose_next_response();
    assert_eq!(directory.claim(&first).await.unwrap(), first);
    store.advance(Duration::from_millis(999));
    let mut retry = proposal("s0002.second");
    retry.expires_at_ms = TimestampMillis(90_000);
    assert_eq!(directory.claim(&retry).await.unwrap(), first);
    assert_eq!(store.key_deadlines()[KEY], Some(11_000));

    store.advance(Duration::from_millis(1));
    assert_eq!(lookup(&directory, &first).await.unwrap(), None);
    assert!(directory.claim(&first).await.is_err());
    let mut next = proposal("s0003.permanent");
    next.created_at = TimestampMillis(11_000);
    assert_eq!(directory.claim(&next).await.unwrap(), next);
    assert_eq!(directory.claim(&retry).await.unwrap(), next);
    assert_eq!(store.key_deadlines()[KEY], None);
    store.advance(Duration::from_secs(1_000_000));
    assert_eq!(lookup(&directory, &next).await.unwrap(), Some(next));
}

#[tokio::test(start_paused = true)]
async fn timed_out_writes_are_resolved_by_one_read_even_after_ack_loss() {
    let store = Arc::new(Recorder::default());
    let directory = directory(store.clone());
    let entry = proposal("s0001.first");
    store.pause_after("before.document.create", KEY, 1);
    assert!(matches!(directory.claim(&entry).await, Err(StoreError::OutcomeUnknown { .. })));
    assert_eq!(store.calls(), [format!("document.read {KEY}")]);
    store.clear();
    store.pause_after("document.create", KEY, 1);
    assert_eq!(directory.claim(&entry).await.unwrap(), entry);
    assert_eq!(store.calls(), [format!("document.create {KEY}"), format!("document.read {KEY}")]);
    store.pause_after("document.read", KEY, 1);
    assert!(matches!(lookup(&directory, &entry).await, Err(StoreError::NotApplied { .. })));
}

#[tokio::test]
async fn store_failures_never_turn_into_misses_or_speculative_success() {
    let store = Arc::new(Recorder::default());
    let directory = directory(store.clone());
    let entry = proposal("s0001.first");
    store.fail_document_read(KEY);
    assert!(matches!(lookup(&directory, &entry).await, Err(StoreError::NotApplied { .. })));
    store.clear();
    store.fail_write(1);
    assert!(matches!(directory.claim(&entry).await, Err(StoreError::NotApplied { .. })));
    assert_eq!(store.calls(), [format!("document.create {KEY}")]);
    store.clear();
    store.lose_write(1);
    store.fail_document_read(KEY);
    assert_eq!(directory.claim(&entry).await, Err(StoreError::OutcomeUnknown { operation_id: KEY.into() }));
    assert_eq!(store.calls(), [format!("document.create {KEY}"), format!("document.read {KEY}")]);
    let retry = proposal("s0002.second");
    store.fail_document_read(KEY);
    assert!(matches!(directory.claim(&retry).await, Err(StoreError::NotApplied { .. })));
    assert_eq!(directory.claim(&retry).await.unwrap(), entry);
}

#[tokio::test]
async fn malformed_or_misdirected_records_are_never_used_or_overwritten() {
    let entry = proposal("s0001.first");
    let mut wrong_context = json!(entry);
    wrong_context["external_context_id"] = json!("other");
    let mut wrong_target = json!(entry);
    wrong_target["target"]["agent"] = json!("other");
    let mut invalid_expiry = json!(entry);
    invalid_expiry["expires_at_ms"] = json!(9_999);
    for corrupt in [
        json!({}), json!(proposal("invalid")), json!(proposal("s0001.")),
        wrong_context, wrong_target, invalid_expiry,
    ] {
        let store = Arc::new(Model::default());
        store.create_document(KEY, &corrupt).await.unwrap();
        let directory = directory(store.clone());
        assert!(matches!(lookup(&directory, &entry).await, Err(StoreError::Invalid { .. })));
        assert!(matches!(directory.claim(&entry).await, Err(StoreError::Invalid { .. })));
        assert_eq!(store.read_document(KEY).await.unwrap().unwrap().value, corrupt);
    }
}

#[tokio::test]
async fn invalid_requests_and_missing_capabilities_fail_before_io() {
    let disabled = Arc::new(Recorder::without_capability(StoreCapability::DocumentCas));
    assert!(StoreExternalSessionDirectory::new("shared", disabled).is_err());
    let store = Arc::new(Recorder::default());
    assert!(StoreExternalSessionDirectory::new("not:valid", store.clone()).is_err());
    let directory = directory(store.clone());
    let mut entry = proposal("s0001.first");
    entry.expires_at_ms = TimestampMillis(11_000);
    assert!(directory.claim(&entry).await.is_err());
    entry.expires_at_ms = TimestampMillis(0);
    for id in ["", " ", "line\nbreak", &"x".repeat(255)] {
        entry.external_context_id = id.into();
        assert!(directory.claim(&entry).await.is_err());
        assert!(lookup(&directory, &entry).await.is_err());
    }
    assert!(store.calls().is_empty());
}
