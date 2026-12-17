use std::sync::Arc;

use bcs_collaboration_store::{MemoryCollaborationStore, MySqlCollaborationStore};
use bcs_db_local::LocalSqliteDbPlugin;
#[path = "../../../bootstrap/bcs/src/migrations.rs"]
#[allow(dead_code)]
mod bootstrap_migrations;
use bcs_domain::{
    StateMachineNodeRun, StateMachineNodeStatus, StateMachineRun, StateMachineRunStatus,
};
use bcs_service_api::port::repo::StateMachineEventfulTransition;
use bcs_service_api::{
    StateMachineRunRepoPort, StateMachineRunResultCheckpointStatus as Status,
    StateMachineRunResultOutcome as Outcome, StateMachineRunResultPayload as Payload,
    StateMachineRunResultReason as Reason, StateMachineRunResultStatus as ResultStatus,
    STATE_MACHINE_PREPARATION_GRACE_MS,
};
use serde_json::json;

fn test_run(run_id: &str, status: StateMachineRunStatus, created_at: u64) -> StateMachineRun {
    StateMachineRun {
        run_id: run_id.to_string(),
        root_run_id: Some(run_id.to_string()),
        rerun_of: None,
        definition_id: "run-result-definition".to_string(),
        definition_version: 1,
        group_id: "group-1".to_string(),
        group_version: 1,
        session_id: format!("session-{run_id}"),
        session_activation_count: None,
        created_by: Some("bot-driver".to_string()),
        status,
        input: json!({}),
        opening_message_override: None,
        output: None,
        error: None,
        created_at,
        updated_at: created_at,
        completed_at: None,
    }
}

fn test_node(run_id: &str, status: StateMachineNodeStatus) -> StateMachineNodeRun {
    StateMachineNodeRun {
        run_id: run_id.to_string(),
        node_id: "answer".to_string(),
        status,
        attempt: 0,
        node_timeout_ms: Some(60_000),
        timeout_deadline_ms: None,
        max_attempts: 1,
        assignee_bot_id: Some("bot-driver".to_string()),
        outcome: if status == StateMachineNodeStatus::Completed {
            Some("complete".into())
        } else {
            None
        },
        responded_by: None,
        delivery_request_id: None,
        bot_delivery_run_id: None,
        artifact_text: if status == StateMachineNodeStatus::Completed {
            Some("secret artifact".into())
        } else {
            None
        },
        error: None,
        started_at: Some(10),
        completed_at: if status == StateMachineNodeStatus::Completed {
            Some(20)
        } else {
            None
        },
    }
}

fn payload(run_id: &str, created_at: u64, deadline: u64) -> Payload {
    Payload {
        run_id: run_id.to_string(),
        group_id: "group-1".to_string(),
        session_id: format!("session-{run_id}"),
        recipient_bot_id: "bot-driver".to_string(),
        workflow_name: "Workflow".to_string(),
        status: ResultStatus::Failed,
        reason: Reason::NodeFailed,
        failed_node_id: Some("answer".to_string()),
        failed_attempt: Some(0),
        completed_node_ids: vec!["first".to_string()],
        created_at_ms: created_at,
        deadline_ms: deadline,
    }
}

async fn run_result_contract(store: &dyn StateMachineRunRepoPort) {
    store
        .create_run(
            test_run("run-result", StateMachineRunStatus::Running, 100),
            vec![test_node("run-result", StateMachineNodeStatus::Completed)],
        )
        .await
        .unwrap();
    let transition = StateMachineEventfulTransition::FailRun {
        run_id: "run-result".into(),
        status: StateMachineRunStatus::Failed,
        error: Some("raw secret error".into()),
        completed_at_ms: 1000,
        event: None,
        result: Some(payload("run-result", 1000, 2000)),
        startup_failure: None,
        startup_grace_required: false,
    };
    assert!(store.commit_eventful_transition(transition.clone()).await.unwrap());
    let run = store.get_run("run-result").await.unwrap().unwrap();
    assert_eq!(run.status, StateMachineRunStatus::Failed);
    assert_eq!(run.error.as_deref(), Some("raw secret error"));
    assert_eq!(run.completed_at, Some(1000));
    let checkpoint = store.get_run_result("run-result").await.unwrap().unwrap();
    assert_eq!(checkpoint.status, Status::Pending);
    assert_eq!(checkpoint.payload, payload("run-result", 1000, 2000));
    assert_eq!(
        store.list_run_results_pending(None, 10).await.unwrap(),
        vec!["run-result".to_string()]
    );
    // A second terminal transition does not rewrite the run or add a second
    // result checkpoint.
    assert!(!store.commit_eventful_transition(transition).await.unwrap());

    let first = store
        .claim_run_result("run-result", "owner-a".into(), 1200, 1500)
        .await
        .unwrap()
        .unwrap();
    assert_eq!(first.token, 1);
    assert_eq!(first.lease_until_ms, 1500);
    assert!(store
        .claim_run_result("run-result", "owner-b".into(), 1200, 1500)
        .await
        .unwrap()
        .is_none());
    let wrong = bcs_service_api::StateMachineRunResultClaim {
        payload: first.payload.clone(),
        owner: "other-owner".into(),
        token: first.token,
        lease_until_ms: first.lease_until_ms,
    };
    assert!(!store
        .finish_run_result(&wrong, Outcome::Delivered, 1201)
        .await
        .unwrap());
    assert!(!store.release_run_result(&wrong).await.unwrap());
    assert!(store.release_run_result(&first).await.unwrap());
    let second = store
        .claim_run_result("run-result", "owner-b".into(), 1202, 1800)
        .await
        .unwrap()
        .unwrap();
    assert_eq!(second.token, 2);
    assert!(store
        .finish_run_result(&second, Outcome::Delivered, 1203)
        .await
        .unwrap());
    let delivered = store.get_run_result("run-result").await.unwrap().unwrap();
    assert_eq!(delivered.status, Status::Delivered);
    assert_eq!(delivered.delivered_at_ms, Some(1203));
    assert!(store.list_run_results_pending(None, 10).await.unwrap().is_empty());

    // Deadline expiry is terminal and never hands out a lease.
    store
        .create_run(
            test_run("run-expired", StateMachineRunStatus::Running, 100),
            vec![test_node("run-expired", StateMachineNodeStatus::Running)],
        )
        .await
        .unwrap();
    assert!(store
        .commit_eventful_transition(StateMachineEventfulTransition::FailRun {
            run_id: "run-expired".into(),
            status: StateMachineRunStatus::Failed,
            error: Some("expired".into()),
            completed_at_ms: 1000,
            event: None,
            result: Some(payload("run-expired", 1000, 1100)),
            startup_failure: None,
            startup_grace_required: false,
        })
        .await
        .unwrap());
    assert!(store
        .claim_run_result("run-expired", "owner-a".into(), 1150, 1200)
        .await
        .unwrap()
        .is_none());
    assert_eq!(
        store.get_run_result("run-expired").await.unwrap().unwrap().status,
        Status::Failed
    );

    // Startup failure fact and run result commit atomically, only after the
    // original preparation grace (unless a foreground error bypasses it).
    store
        .create_run(
            test_run("run-startup", StateMachineRunStatus::Running, 5000),
            vec![test_node("run-startup", StateMachineNodeStatus::Running)],
        )
        .await
        .unwrap();
    let early = bcs_service_api::state_machine_startup_failure(
        &test_run("run-startup", StateMachineRunStatus::Running, 5000),
        bcs_service_api::StateMachineMissingStartupFact::Snapshot,
        5100,
        None,
    )
    .unwrap();
    assert!(!store
        .commit_eventful_transition(StateMachineEventfulTransition::FailRun {
            run_id: "run-startup".into(),
            status: StateMachineRunStatus::Failed,
            error: Some(early.error.clone()),
            completed_at_ms: 5100,
            event: None,
            result: Some(payload("run-startup", 5100, 6000)),
            startup_failure: Some(early),
            startup_grace_required: true,
        })
        .await
        .unwrap());
    let ready = bcs_service_api::state_machine_startup_failure(
        &test_run("run-startup", StateMachineRunStatus::Running, 5000),
        bcs_service_api::StateMachineMissingStartupFact::Snapshot,
        5100,
        Some("foreground startup failed".into()),
    )
    .unwrap();
    assert!(store
        .commit_eventful_transition(StateMachineEventfulTransition::FailRun {
            run_id: "run-startup".into(),
            status: StateMachineRunStatus::Failed,
            error: Some(ready.error.clone()),
            completed_at_ms: 5100,
            event: None,
            result: Some(payload("run-startup", 5100, 6000)),
            startup_failure: Some(ready.clone()),
            startup_grace_required: false,
        })
        .await
        .unwrap());
    let fact = store.get_startup_failure("run-startup").await.unwrap().unwrap();
    assert_eq!(fact, ready);
    assert_eq!(
        store.get_run_result("run-startup").await.unwrap().unwrap().status,
        Status::Pending
    );
    let _ = STATE_MACHINE_PREPARATION_GRACE_MS;
}

#[tokio::test]
async fn memory_run_result_contract() {
    run_result_contract(&MemoryCollaborationStore::new()).await;
}

#[tokio::test]
async fn sqlite_run_result_contract() {
    let db = Arc::new(LocalSqliteDbPlugin::new().unwrap());
    bootstrap_migrations::run_sqlite_migrations(db.as_ref()).await.unwrap();
    let store = MySqlCollaborationStore::sqlite(db, "test".into());
    run_result_contract(&store).await;
}
