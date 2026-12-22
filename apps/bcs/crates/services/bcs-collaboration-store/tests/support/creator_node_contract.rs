use super::*;
use bcs_service_api::{
    FailStateMachineNodeAttempt, StateMachineDispatchPayload, StateMachineDispatchResult,
    StateMachineDispatchTarget, StateMachineFailureAction, StateMachineFailureGuard,
};

const CREATOR: &str = "Referee";

async fn accept(store: &dyn StateMachineRunRepoPort, run: &StateMachineRun, id: &str, bot: &str) {
    let request = format!("smnode-{}-{id}-0", run.run_id);
    assert!(store.mark_node_running_if_run_active(&run.run_id, id, 0, request.clone(), 100).await.unwrap());
    assert!(store.save_node_dispatch(StateMachineDispatchPayload {
        run_id: run.run_id.clone(), node_id: id.into(), attempt: 0, group_id: run.group_id.clone(),
        session_id: run.session_id.clone(), assignee_bot_id: bot.into(), delivery_request_id: request.clone(),
        target: StateMachineDispatchTarget::WebSocket, request: json!({"id": request}),
        started_at_ms: 100, deadline_ms: 120100,
    }).await.unwrap());
    let claim = store.claim_node_dispatch(&run.run_id, id, 0, "owner".into(), 110, 200).await.unwrap().unwrap();
    assert!(store.begin_node_dispatch_send(&claim, 111).await.unwrap());
    // A request ID and an in-flight send are insufficient evidence of acceptance.
    assert_ne!(store.active_creator_node(&run.run_id, CREATOR).await.unwrap(), Some((id.into(), 0)));
    assert!(store.finish_node_dispatch(&claim, StateMachineDispatchResult::Accepted, 112).await.unwrap());
}

pub(super) async fn contract(store: &dyn StateMachineRunRepoPort) {
    let mut run = test_run();
    run.created_by = Some(CREATOR.into());
    run.run_id = "creator-run".into();
    run.session_id = "creator-session".into();
    let node = |id: &str, bot: &str| StateMachineNodeRun {
        run_id: run.run_id.clone(), node_id: id.into(), assignee_bot_id: Some(bot.into()),
        status: StateMachineNodeStatus::Pending, attempt: 0, ..test_node()
    };
    store.create_run(run.clone(), vec![
        node("other", "referee"), node("collect", CREATOR), node("tally", CREATOR),
    ]).await.unwrap();
    let r = run.run_id.as_str();
    accept(store, &run, "other", "referee").await;
    assert_eq!(store.active_creator_node(r, "referee").await.unwrap(), None);
    assert_eq!(store.active_creator_node(r, CREATOR).await.unwrap(), None);
    accept(store, &run, "collect", CREATOR).await;
    assert_eq!(store.active_creator_node(r, CREATOR).await.unwrap(), Some(("collect".into(), 0)));
    assert_eq!(store.active_creator_node("CREATOR-RUN", CREATOR).await.unwrap(), None);
    accept(store, &run, "tally", CREATOR).await;
    assert_eq!(store.active_creator_node(r, CREATOR).await.unwrap(), None, "ambiguous");
    assert!(store.begin_node_judging(r, "collect", 0, "accepted output".into(), None).await.unwrap());
    assert_eq!(store.active_creator_node(r, CREATOR).await.unwrap(), Some(("tally".into(), 0)));

    // Pause between the two commits. The Run is still active, but the final
    // attempt has already lost the right to persist an output.
    assert!(store.fail_node_attempt_with_action(FailStateMachineNodeAttempt {
        run_id: r.into(), node_id: "tally".into(), attempt: 0, guard: StateMachineFailureGuard::Attempt,
        action: StateMachineFailureAction::FailRun, completed_at_ms: 150, error: "failed".into(),
    }).await.unwrap());
    assert_eq!(store.get_node_run(r, "tally").await.unwrap().unwrap().status, StateMachineNodeStatus::Failed);
    assert_eq!(store.get_run(r).await.unwrap().unwrap().status, StateMachineRunStatus::Running);
    assert_eq!(store.active_creator_node(r, CREATOR).await.unwrap(), None);

    for kind in ["service", "rerun", "cancel"] {
        let mut other = run.clone();
        other.run_id = format!("creator-{kind}");
        other.session_id = format!("creator-{kind}-session");
        other.session_activation_count = (kind == "service").then_some(1);
        other.rerun_of = (kind == "rerun").then(|| run.run_id.clone());
        let mut pending = node("collect", CREATOR);
        pending.run_id = other.run_id.clone();
        store.create_run(other.clone(), vec![pending]).await.unwrap();
        accept(store, &other, "collect", CREATOR).await;
        if kind == "cancel" {
            assert_eq!(store.active_creator_node(&other.run_id, CREATOR).await.unwrap(), Some(("collect".into(), 0)));
            assert!(store.update_run_status(&other.run_id, StateMachineRunStatus::Aborted, None, None, 151, Some(151)).await.unwrap());
        }
        assert_eq!(store.active_creator_node(&other.run_id, CREATOR).await.unwrap(), None, "{kind}");
    }
}

#[tokio::test]
async fn memory_active_creator_node_contract() {
    contract(&MemoryCollaborationStore::new()).await;
}

#[tokio::test]
async fn sqlite_active_creator_node_contract() {
    let db = Arc::new(LocalSqliteDbPlugin::new().unwrap());
    bootstrap_migrations::run_sqlite_migrations(db.as_ref()).await.unwrap();
    contract(&MySqlCollaborationStore::sqlite(db, "test".into())).await;
}

#[tokio::test]
async fn mysql_active_creator_node_uses_one_bounded_lookup_and_propagates_errors() {
    let db = Arc::new(RecordingDb::default());
    let store = MySqlCollaborationStore::new(db.clone(), "test".into());
    assert_eq!(store.active_creator_node("run", CREATOR).await.unwrap(), None);
    let queries = db.queries.lock().await;
    assert_eq!(queries.len(), 1);
    let sql = queries[0].sql();
    assert!(sql.starts_with("SELECT n.node_id, n.attempt ") && sql.ends_with("LIMIT 2"));
    assert!(sql.contains("n.env = BINARY r.env") && sql.contains("r.env = BINARY ?"));
    assert!(sql.contains("r.created_by = BINARY ?") && sql.contains("n.assignee_bot_id = BINARY ?"));
    let broken = MySqlCollaborationStore::new(Arc::new(AlwaysFailDb), "test".into());
    assert!(broken.active_creator_node("run", CREATOR).await.is_err());
}
