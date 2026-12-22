use super::*;
use bcs_event_store::MemoryEventStore;
use bcs_service_api::{
    FailStateMachineStartup, RunResultCommand, StateMachineMissingStartupFact,
};
use bcs_service_api::port::repo::collaboration::{TerminateStateMachineRun, STATE_MACHINE_NODE_BATCH_LIMIT as LIMIT};

fn terminal(run: &StateMachineRun, status: StateMachineRunStatus, ids: Vec<String>) -> TerminateStateMachineRun {
    let kind = if status == StateMachineRunStatus::Failed { "failed" } else { "aborted" };
    let event_type = format!("state_machine.run.{kind}");
    let mut event = public_event(&format!("{}-{kind}", run.run_id), &event_type, None);
    event.event.subject.id = run.run_id.clone();
    event.event.scope.run_id = Some(run.run_id.clone());
    event.event.stream_key = format!("state-machine-run:{}", run.run_id);
    let content = format!("[State Machine Run Result]\n{}", json!({
        "run_id": run.run_id, "status": kind, "completed_nodes": &ids[..ids.len().min(LIMIT)],
        "workflow": "test", "node_id": null, "attempt": null,
        "reason": if kind == "aborted" { "user_aborted" } else { "startup_failed" },
    }));
    TerminateStateMachineRun {
        run_id: run.run_id.clone(), status, explicit_cancel: status == StateMachineRunStatus::Aborted,
        completed_at_ms: 110_000, error: Some("internal".into()),
        event: Some(event), startup: None,
        result: Some((RunResultCommand {
            run_id: run.run_id.clone(), group_id: run.group_id.clone(), session_id: run.session_id.clone(),
            creator_bot_id: "tester".into(), content, created_at_ms: 110_000,
        }, ids)),
    }
}

async fn commit(store: &dyn StateMachineRunRepoPort, cmd: TerminateStateMachineRun) -> bcs_service_api::ServiceResult<bool> {
    store.commit_eventful_transition(StateMachineEventfulTransition::TerminateRun(cmd)).await
}

fn node(run: &StateMachineRun, node_id: &str, status: &str) -> StateMachineNodeRun {
    serde_json::from_value(json!({
        "run_id": run.run_id, "node_id": node_id, "status": status, "attempt": 0,
        "timeout_deadline_ms": 50, "max_attempts": 2,
    })).unwrap()
}

pub(super) async fn contract(store: &dyn StateMachineRunRepoPort, events: &dyn EventRepoPort) {
    use StateMachineRunStatus::{Failed, Aborted, Pending};
    let mut run = test_run();
    run.run_id = "terminal-race".into();
    let id = &run.run_id;
    let nodes = vec![node(&run, "z", "completed"), node(&run, "B", "running"), node(&run, "a", "completed"),
        node(&run, "late", "running"), node(&run, "ignored", "skipped")];
    store.create_run(run.clone(), nodes).await.unwrap();
    let before = store.completed_node_ids(id).await.unwrap();
    assert_eq!(before, ["a", "z"]);
    let stale = terminal(&run, Failed, before);
    assert!(store.complete_node_attempt(id, "B", 0, "done".into(), "private".into(), None, 300).await.unwrap());
    assert!(!commit(store, stale).await.unwrap());
    assert!(events.get_event("terminal-race-failed", "test").await.unwrap().is_none());
    assert_pending(store, &run, false).await;
    let fresh = store.completed_node_ids(id).await.unwrap();
    assert_eq!(fresh, ["B", "a", "z"]);
    let abort = terminal(&run, Aborted, fresh);
    let mut forged = abort.clone();
    forged.result.as_mut().unwrap().0.creator_bot_id = "other".into();
    assert!(!commit(store, forged).await.unwrap());
    let (a, b) = tokio::join!(commit(store, abort.clone()), commit(store, abort.clone()));
    assert_ne!(a.unwrap(), b.unwrap());
    assert!(events.get_event("terminal-race-aborted", "test").await.unwrap().is_some());
    assert_pending(store, &run, true).await;
    assert_eq!(store.get_run(id).await.unwrap().unwrap().status, Aborted);
    assert!(!store.complete_node_attempt(id, "late", 0, "done".into(), "late".into(), None, 300).await.unwrap());
    assert!(!store.record_human_response_if_running(id, "late", 0, "late".into(), "human".into()).await.unwrap());
    assert!(!commit(store, terminal(&run, Failed, store.completed_node_ids(id).await.unwrap())).await.unwrap());
    assert!(events.get_event("terminal-race-failed", "test").await.unwrap().is_none());

    run.run_id = "terminal-gap".into();
    run.status = Pending;
    store.create_run(run.clone(), vec![]).await.unwrap();
    let mut gap = terminal(&run, Failed, vec![]);
    gap.startup = Some(FailStateMachineStartup {
        run_id: run.run_id.clone(), missing: StateMachineMissingStartupFact::Snapshot,
        failed_at_ms: gap.completed_at_ms, preparation_error: None,
    });
    // A downstream event failure must roll back the Run, startup fact and private result.
    let mut invalid = gap.clone();
    invalid.event.as_mut().unwrap().event.causation_event_id = Some("missing-event".into());
    assert!(commit(store, invalid).await.is_err());
    assert_eq!(store.get_run(&run.run_id).await.unwrap().unwrap().status, Pending);
    assert!(store.get_startup_failure(&run.run_id).await.unwrap().is_none());
    assert_pending(store, &run, false).await;
    assert!(commit(store, gap).await.unwrap());
    assert!(events.get_event("terminal-gap-failed", "test").await.unwrap().is_some());
    assert_pending(store, &run, true).await;
    let fact = store.get_startup_failure(&run.run_id).await.unwrap().unwrap();
    assert_eq!(store.get_run(&run.run_id).await.unwrap().unwrap().error, Some(fact.error));

    run.run_id = "terminal-bound".into();
    let mut nodes: Vec<_> = (0..(LIMIT + 50)).map(|n| node(&run, &format!("node-{n:04}"), "completed")).collect();
    nodes.push(node(&run, "first", "running"));
    run.status = StateMachineRunStatus::Running;
    store.create_run(run.clone(), nodes).await.unwrap();
    let page = store.completed_node_ids(&run.run_id).await.unwrap();
    assert_eq!(page.len(), LIMIT + 1);
    assert!(store.complete_node_attempt(&run.run_id, "first", 0, "done".into(), "hidden".into(), None, 100).await.unwrap());
    assert!(!commit(store, terminal(&run, Aborted, page)).await.unwrap());
    let updated = store.completed_node_ids(&run.run_id).await.unwrap();
    assert_eq!(updated[0], "first");
    assert!(commit(store, terminal(&run, Aborted, updated)).await.unwrap());
    callback_vs_abort(store, events).await;
    answer_timeout_and_abort(store, events).await;
    publication_vs_abort(store, events).await;
}

// The same race runs in Memory, SQLite and both MySQL statement protocols.
// Rotate the first future so even a store with immediately ready futures
// exercises each winner. Cancellation is based on the pre-answer snapshot.
async fn answer_timeout_and_abort(store: &dyn StateMachineRunRepoPort, events: &dyn EventRepoPort) {
    use bcs_service_api::{FailStateMachineNodeAttempt, StateMachineFailureAction, StateMachineFailureGuard};
    use StateMachineRunStatus::{Completed, Failed, Aborted};
    for first in ["answer", "timeout", "cancel"] {
        let mut run = test_run();
        run.run_id = format!("terminal-three-way-{first}");
        let id = &run.run_id;
        let mut human = node(&run, "human", "running");
        human.max_attempts = 1;
        store.create_run(run.clone(), vec![human]).await.unwrap();
        let answer = async {
            if !store.complete_node_attempt(id, "human", 0, "done".into(), "input-sentinel".into(),
                Some("human_1".into()), 50).await.unwrap() { return false; }
            let mut event = public_event(&format!("{id}-completed"), "state_machine.run.completed", None);
            event.event.subject.id = id.clone();
            event.event.scope.run_id = Some(id.clone());
            event.event.stream_key = format!("state-machine-run:{id}");
            store.commit_eventful_transition(StateMachineEventfulTransition::CompleteRun {
                run_id: id.clone(), output: Some("done".into()), completed_at_ms: 51, event,
            }).await.unwrap()
        };
        let expire = async {
            if !store.fail_node_attempt_with_action(FailStateMachineNodeAttempt {
                run_id: id.clone(), node_id: "human".into(), attempt: 0, completed_at_ms: 50,
                error: "timeout-sentinel".into(), guard: StateMachineFailureGuard::HumanTimeout,
                action: StateMachineFailureAction::FailRun,
            }).await.unwrap() { return false; }
            let mut timeout = terminal(&run, Failed, vec![]);
            timeout.event.as_mut().unwrap().event.data.insert("reason".into(), json!("human_timeout"));
            timeout.result.as_mut().unwrap().0.content = format!("[State Machine Run Result]\n{}", json!({
                "run_id": id, "workflow": "test", "reason": "human_timeout", "status": "failed",
                "node_id": "human", "attempt": 0, "completed_nodes": [],
            }));
            commit(store, timeout).await.unwrap()
        };
        let cancel = async { commit(store, terminal(&run, Aborted, vec![])).await.unwrap() };
        let (completed, failed, aborted) = match first {
            "answer" => tokio::join!(biased; answer, expire, cancel),
            "timeout" => {
                let (f, a, c) = tokio::join!(biased; expire, cancel, answer);
                (c, f, a)
            }
            _ => {
                let (a, c, f) = tokio::join!(biased; cancel, answer, expire);
                (c, f, a)
            }
        };
        assert_eq!([completed, failed, aborted].into_iter().filter(|won| *won).count(), 1);
        let saved = store.get_run(id).await.unwrap().unwrap();
        for (suffix, status, won) in [("completed", Completed, completed), ("failed", Failed, failed),
            ("aborted", Aborted, aborted)] {
            assert_eq!(saved.status == status, won);
            assert_eq!(events.get_event(&format!("{id}-{suffix}"), "test").await.unwrap().is_some(), won);
        }
        assert_pending(store, &run, !completed).await;
        if let Some(result) = store.run_results().unwrap().get_result(id).await.unwrap() {
            let json: serde_json::Value = serde_json::from_str(result.command.content.lines().nth(1).unwrap()).unwrap();
            assert_eq!(json["reason"], if failed { "human_timeout" } else { "user_aborted" });
        }
        let ids = store.completed_node_ids(id).await.unwrap();
        assert!(!commit(store, terminal(&run, Aborted, ids)).await.unwrap());
    }
}

#[tokio::test]
async fn memory_run_result_terminal_contract() {
    let events = Arc::new(MemoryEventStore::new());
    let store = MemoryCollaborationStore::new().with_event_store(events.clone());
    contract(&store, events.as_ref()).await;
}

#[tokio::test]
async fn sqlite_run_result_terminal_contract() {
    let db = Arc::new(LocalSqliteDbPlugin::new().unwrap());
    bootstrap_migrations::run_sqlite_migrations(db.as_ref()).await.unwrap();
    let store = MySqlCollaborationStore::sqlite(db.clone(), "test".into());
    let events = DbEventStore::sqlite(db.clone());
    contract(&store, &events).await;
    let restarted = MySqlCollaborationStore::sqlite(db.clone(), "test".into());
    for order in ["unknown", "reported"] {
        let id = format!("terminal-publication-{order}");
        assert!(restarted.get_chat_result(&id).await.unwrap().unwrap().delivery_unknown);
    }
    assert!(MySqlCollaborationStore::sqlite(db.clone(), "other".into())
        .completed_node_ids("terminal-race").await.unwrap().is_empty());
    let run = test_run();
    store.create_run(run.clone(), vec![]).await.unwrap();
    db.execute(DbStatement::new("CREATE TRIGGER fail_result BEFORE INSERT ON bcs_collaboration_delivery_checkpoints \
      WHEN NEW.operation_kind = 'run_result' BEGIN SELECT RAISE(ABORT, 'result failure'); END")).await.unwrap();
    assert!(commit(&store, terminal(&run, StateMachineRunStatus::Aborted, vec![])).await.is_err());
    assert_eq!(store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Running);
    assert!(events.get_event("sm-run-1-aborted", "test").await.unwrap().is_none());
    assert_pending(&store, &run, false).await;
}

async fn assert_pending(store: &dyn StateMachineRunRepoPort, run: &StateMachineRun, expected: bool) {
    let saved = store.run_results().unwrap().get_result(&run.run_id).await.unwrap();
    assert_eq!(saved.is_some(), expected);
    if let Some(saved) = saved {
        assert_eq!(saved.status, bcs_service_api::port::repo::RunResultStatus::Pending);
        assert_eq!(saved.command.creator_bot_id, "tester");
        assert_eq!(saved.command.run_id, run.run_id);
        assert_eq!(saved.progress.path, None);
    }
}

async fn publication_vs_abort(store: &dyn StateMachineRunRepoPort, events: &dyn EventRepoPort) {
    use bcs_service_api::{
        StateMachineChatResultOutcome::{DeliveryUnknown, Published}, StateMachineChatResultPayload, StateMachineResultPublishCommand,
    };
    for order in ["cancel", "send", "race", "unknown", "reported"] {
        let mut run = test_run();
        run.run_id = format!("terminal-publication-{order}");
        let id = &run.run_id;
        store.create_run(run.clone(), vec![]).await.unwrap();
        let payload = StateMachineChatResultPayload {
            command: StateMachineResultPublishCommand {
                run_id: id.clone(), group_id: run.group_id.clone(), session_id: run.session_id.clone(),
                sender_bot_id: "tester".into(), content: "success".into(), created_at_ms: 100_000,
            },
            deadline_ms: 120_000,
        };
        assert!(store.save_chat_result(payload).await.unwrap());
        let claim = store.claim_chat_result(id, "owner".into(), 100_001, 119_000).await.unwrap().unwrap();
        let abort = terminal(&run, StateMachineRunStatus::Aborted, vec![]);
        let (sent, cancelled) = match order {
            "cancel" => {
                let cancelled = commit(store, abort.clone()).await.unwrap();
                assert!(cancelled);
                (store.begin_chat_result_send(&claim, 110_000).await.unwrap(), cancelled)
            }
            "send" | "unknown" | "reported" => {
                let sent = store.begin_chat_result_send(&claim, 110_000).await.unwrap();
                assert!(sent);
                (sent, commit(store, abort.clone()).await.unwrap())
            }
            _ => {
                let (sending, cancelling) = tokio::join!(
                    store.begin_chat_result_send(&claim, 110_000),
                    commit(store, abort.clone()),
                );
                (sending.unwrap(), cancelling.unwrap())
            }
        };
        assert_ne!(sent, cancelled, "only one send barrier may win");
        assert_pending(store, &run, cancelled).await;
        assert_eq!(events.get_event(&format!("{id}-aborted"), "test").await.unwrap().is_some(), cancelled);
        if sent {
            if matches!(order, "unknown" | "reported") {
                if order == "reported" {
                    let outcome = DeliveryUnknown { error: "partial delivery".into() };
                    assert!(store.finish_chat_result(&claim, outcome, 110_001).await.unwrap());
                } else {
                    assert!(store.expire_chat_result(id, 120_000).await.unwrap());
                }
                let saved = store.get_chat_result(id).await.unwrap().unwrap();
                assert!(saved.delivery_unknown);
                assert_eq!(saved.status, bcs_service_api::StateMachineChatResultStatus::Failed);
                // Explicit cancellation stays fenced even when the creator
                // is no longer eligible and the private command is absent.
                let mut cancel = abort.clone();
                cancel.result = None;
                assert!(!commit(store, cancel).await.unwrap());
                let failed = terminal(&run, StateMachineRunStatus::Failed, vec![]);
                assert!(!commit(store, failed.clone()).await.unwrap());
                assert!(!commit(store, abort).await.unwrap());
                let mut public_only = failed;
                public_only.result = None;
                assert!(commit(store, public_only).await.unwrap());
                assert_pending(store, &run, false).await;
                assert!(events.get_event(&format!("{id}-failed"), "test").await.unwrap().is_some());
                assert!(events.get_event(&format!("{id}-aborted"), "test").await.unwrap().is_none());
                continue;
            }
            assert!(store.finish_chat_result(&claim, Published, 110_001).await.unwrap());
            assert!(!commit(store, abort.clone()).await.unwrap());
            assert_eq!(store.get_run(id).await.unwrap().unwrap().status, StateMachineRunStatus::Running);
            assert_pending(store, &run, false).await;
            // System Session closure is still allowed and sends no private result.
            let mut closed = abort;
            closed.explicit_cancel = false;
            closed.result = None;
            assert!(commit(store, closed).await.unwrap());
            assert_pending(store, &run, false).await;
        } else {
            assert!(!store.begin_chat_result_send(&claim, 110_001).await.unwrap());
            assert!(!store.finish_chat_result(&claim, Published, 110_001).await.unwrap());
        }
        assert_eq!(store.get_run(id).await.unwrap().unwrap().status, StateMachineRunStatus::Aborted);
    }
}

async fn callback_vs_abort(store: &dyn StateMachineRunRepoPort, events: &dyn EventRepoPort) {
    let mut run = test_run();
    run.run_id = "terminal-callback".into();
    let id = &run.run_id;
    store.create_run(run.clone(), vec![node(&run, "answer", "running")]).await.unwrap();
    let abort = terminal(&run, StateMachineRunStatus::Aborted, vec![]);
    let (callback, aborted) = tokio::join!(
        store.complete_node_attempt(id, "answer", 0, "done".into(), "private".into(), None, 300),
        commit(store, abort),
    );
    let completed = callback.unwrap();
    assert_ne!(completed, aborted.unwrap(), "only one stale writer may win");
    let ids = store.completed_node_ids(id).await.unwrap();
    if completed {
        assert_eq!(ids, ["answer"]);
        assert_pending(store, &run, false).await;
        assert!(commit(store, terminal(&run, StateMachineRunStatus::Aborted, ids.clone())).await.unwrap());
    } else {
        assert!(ids.is_empty());
    }
    assert!(events.get_event("terminal-callback-aborted", "test").await.unwrap().is_some());
    let saved = store.run_results().unwrap().get_result(id).await.unwrap().unwrap();
    let content = saved.command.content.strip_prefix("[State Machine Run Result]\n").unwrap();
    assert_eq!(serde_json::from_str::<serde_json::Value>(content).unwrap()["completed_nodes"], json!(ids));
}

#[tokio::test]
async fn sqlite_run_result_statement_budget_for_page_and_repeated_deferral() {
    use bcs_service_api::RunResultPath::Managed;
    use bcs_service_api::port::repo::RunResultUpdate as Update;
    let inner = Arc::new(LocalSqliteDbPlugin::new().unwrap());
    bootstrap_migrations::run_sqlite_migrations(inner.as_ref()).await.unwrap();
    let db = Arc::new(SqlCostDb { inner, calls: Mutex::new(Vec::new()) });
    let store = MySqlCollaborationStore::sqlite(db.clone(), "test".into());
    let repo = store.run_results().unwrap();
    assert!(repo.pending_results(None, 32).await.unwrap().is_empty());
    assert_eq!(&*db.calls.lock().await, &[("query", 0)]);
    for i in 0..33 {
        let mut run = test_run();
        run.run_id = format!("deferred-{i:02}");
        store.create_run(run.clone(), vec![]).await.unwrap();
        db.calls.lock().await.clear();
        let ids = store.completed_node_ids(&run.run_id).await.unwrap();
        let mut cmd = terminal(&run, StateMachineRunStatus::Aborted, ids);
        if i != 0 { cmd.event = None; }
        assert!(commit(&store, cmd).await.unwrap());
        let statements = if i == 0 { 11 } else { 2 };
        assert_eq!(&*db.calls.lock().await, &[("query", 0), ("transaction", statements)]);
    }
    assert_eq!(repo.pending_results(Some("deferred-31"), 99).await.unwrap(), [("deferred-32".into(), 0)]);
    let mut now = 111_000;
    for delay in [1000, 2000, 4000, 8000, 8000] {
        db.calls.lock().await.clear();
        let page = repo.pending_results(None, 99).await.unwrap();
        assert_eq!(page.len(), 32);
        for (id, due) in page {
            assert!(due <= now);
            let claim = repo.claim_result(&id, "worker".into(), now, now + 10_000).await.unwrap().unwrap();
            let begin = repo.advance_result(&claim, Update::Begin(Managed), now).await.unwrap().unwrap();
            let retry = repo.advance_result(&begin, Update::Retry { at_ms: now + delay }, now).await.unwrap().unwrap();
            assert!(retry.lease_owner.is_none());
        }
        {
            let calls = db.calls.lock().await;
            assert_eq!(calls[0], ("query", 32));
            assert_eq!(calls.len(), 1 + 4 * 32);
            for item in calls[1..].chunks_exact(4) {
                assert_eq!(item, [("execute", 1), ("query", 1), ("execute", 1), ("execute", 1)]);
            }
        }
        db.calls.lock().await.clear();
        let sleeping = repo.pending_results(None, 32).await.unwrap();
        assert!(sleeping.iter().all(|(_, t)| *t == now + delay));
        assert_eq!(&*db.calls.lock().await, &[("query", 32)]);
        now += delay;
    }
}
