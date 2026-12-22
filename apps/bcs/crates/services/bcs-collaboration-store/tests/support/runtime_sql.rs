use super::*;

#[tokio::test]
async fn mysql_runtime_create_run_writes_run_and_node_rows() {
    let db = Arc::new(RecordingDb::default());
    let store = MySqlCollaborationStore::new(db.clone(), "dev".to_string());
    let mut run = test_run();
    run.opening_message_override = Some(OpeningMessage::Text(
        "Run {{bcs.run_id}}".to_string(),
    ));
    let node = test_node();

    store
        .create_run(run.clone(), vec![node.clone()])
        .await
        .expect("create run");

    let transactions = db.transactions.lock().await;
    assert_eq!(transactions.len(), 1);
    let steps = &transactions[0];
    assert_eq!(steps.len(), 2);
    match &steps[0] {
        DbTransactionStep::Execute(stmt) => {
            assert!(stmt.sql().contains("bcs_state_machine_runs"));
            assert!(!stmt.sql().contains("ON DUPLICATE KEY UPDATE"));
            assert_eq!(stmt.params()[1], DbValue::from("sm-run-1"));
            assert_eq!(stmt.params()[2], DbValue::from("sm-run-1"));
            assert_eq!(stmt.params()[7], DbValue::from(7));
            assert_eq!(stmt.params()[10], DbValue::from("tester"));
            assert_eq!(stmt.params()[11], DbValue::from("running"));
            assert!(stmt.sql().contains("opening_message_override_json"));
            assert_eq!(
                stmt.params()[13],
                DbValue::from(
                    serde_json::to_string(run.opening_message_override.as_ref().unwrap())
                        .unwrap()
                        .as_str()
                )
            );
        }
        _ => panic!("expected run execute step"),
    }
    match &steps[1] {
        DbTransactionStep::Execute(stmt) => {
            assert!(stmt.sql().contains("bcs_state_machine_node_runs"));
            assert!(!stmt.sql().contains("ON DUPLICATE KEY UPDATE"));
            assert_eq!(stmt.params()[2], DbValue::from("answer"));
            assert_eq!(stmt.params()[5], DbValue::from(120_000_u64));
            assert_eq!(stmt.params()[7], DbValue::from(2));
            assert_eq!(stmt.params()[8], DbValue::from("bot_sm_e2e_driver"));
        }
        _ => panic!("expected node execute step"),
    }
}

#[tokio::test]
async fn mysql_session_idle_create_locks_session_and_guards_run_and_nodes() {
    let db = Arc::new(RecordingDb::default());
    let store = MySqlCollaborationStore::new(db.clone(), "dev".to_string());

    assert!(
        store
            .create_run_if_session_idle(test_run(), vec![test_node()])
            .await
            .expect("create session-scoped run")
    );

    let transactions = db.transactions.lock().await;
    let steps = &transactions[0];
    assert_eq!(steps.len(), 3);
    let DbTransactionStep::Query(lock) = &steps[0] else {
        panic!("expected session lock query");
    };
    assert!(lock.sql().contains("bcs_group_sessions"));
    assert!(lock.sql().contains("FOR UPDATE"));
    let DbTransactionStep::Execute(run_insert) = &steps[1] else {
        panic!("expected guarded run insert");
    };
    assert!(run_insert.sql().contains("NOT EXISTS"));
    assert!(run_insert.sql().contains("status IN ('pending', 'running')"));
    let DbTransactionStep::Execute(node_insert) = &steps[2] else {
        panic!("expected guarded node insert");
    };
    assert!(node_insert.sql().contains("WHERE EXISTS"));
    assert!(node_insert.sql().contains("bcs_state_machine_runs"));
}

#[tokio::test]
async fn mysql_runtime_reads_run_and_node_rows() {
    let mut run = test_run();
    run.opening_message_override = Some(
        serde_json::from_value(json!({
            "type": "panel",
            "component": "partnerPanel.OneShotRunView",
            "params": {"runId": "{{bcs.run_id}}"}
        }))
        .expect("valid opening panel"),
    );
    let node = test_node();
    let db = Arc::new(RecordingDb {
        runtime_run_row: Mutex::new(Some(run_row(&run))),
        runtime_node_rows: Mutex::new(vec![node_row(&node)]),
        ..RecordingDb::default()
    });
    let store = MySqlCollaborationStore::new(db.clone(), "dev".to_string());

    let loaded_run = store
        .get_run("sm-run-1")
        .await
        .expect("get run")
        .expect("run row");
    assert_eq!(loaded_run.group_version, 7);
    assert_eq!(loaded_run.created_by.as_deref(), Some("tester"));
    assert_eq!(loaded_run.input["question"], "hello");
    assert_eq!(
        loaded_run.opening_message_override,
        run.opening_message_override
    );

    let loaded_by_session = store
        .get_run_by_session_id("group-1:abcdef12")
        .await
        .expect("get run by session")
        .expect("run row");
    assert_eq!(loaded_by_session.run_id, "sm-run-1");

    let session_runs = store
        .list_runs_by_session_id("group-1:abcdef12")
        .await
        .expect("list runs by session");
    assert_eq!(session_runs.len(), 1);

    let nodes = store.list_node_runs("sm-run-1").await.expect("list nodes");
    assert_eq!(nodes.len(), 1);
    assert_eq!(nodes[0].node_timeout_ms, Some(120_000));
    assert_eq!(nodes[0].timeout_deadline_ms, Some(121_000));
    assert_eq!(nodes[0].max_attempts, 2);
    let queries = db.queries.lock().await;
    assert!(queries[1].sql().contains("session_id = ?"));
    assert_eq!(queries[1].params()[1], DbValue::from("group-1:abcdef12"));
    assert!(queries[2].sql().contains("session_id = ?"));
    assert!(!queries[2].sql().contains("LIMIT 1"));
}

#[tokio::test]
async fn mysql_runtime_rejects_invalid_persisted_opening_message_override_json() {
    let run = test_run();
    let db = Arc::new(RecordingDb {
        runtime_run_row: Mutex::new(Some(run_row_with_opening_json(
            &run,
            DbValue::from("{invalid"),
        ))),
        ..RecordingDb::default()
    });
    let store = MySqlCollaborationStore::new(db, "dev".to_string());

    let error = store
        .get_run(&run.run_id)
        .await
        .expect_err("invalid persisted override must fail the read");
    assert!(error.to_string().contains("opening_message_override_json"));
}

#[tokio::test]
async fn mysql_runtime_node_and_run_updates_use_cas_sql() {
    let db = Arc::new(RecordingDb::default());
    let store = MySqlCollaborationStore::new(db.clone(), "dev".to_string());

    store
        .mark_node_running("sm-run-1", "answer", 1, "delivery-1".to_string(), 1_000)
        .await
        .expect("mark running");
    let artifact_recorded = store
        .record_node_artifact_if_running(
            "sm-run-1",
            "answer",
            1,
            "candidate".to_string(),
        )
        .await
        .expect("record node artifact");
    let completed = store
        .complete_node_attempt(
            "sm-run-1",
            "answer",
            1,
            "complete".to_string(),
            "done".to_string(),
            None,
            2_000,
        )
        .await
        .expect("complete node");
    let updated = store
        .update_run_status(
            "sm-run-1",
            StateMachineRunStatus::Completed,
            Some("done".to_string()),
            None,
            2_100,
            Some(2_100),
        )
        .await
        .expect("update run");
    let retry_scheduled = store
        .schedule_node_retry("sm-run-1", "answer", 1, 2)
        .await
        .expect("schedule retry");
    let skipped = store
        .skip_node("sm-run-1", "revise", 2_200)
        .await
        .expect("skip node");

    assert!(artifact_recorded);
    assert!(completed);
    assert!(updated);
    assert!(retry_scheduled);
    assert!(skipped);
    let executes = db.executes.lock().await;
    assert_eq!(executes.len(), 5);
    assert!(executes[0].sql().contains("timeout_deadline_ms = CASE"));
    assert_eq!(executes[0].params()[0], DbValue::from(1));
    assert_eq!(executes[0].params()[1], DbValue::from("delivery-1"));
    assert!(executes[1].sql().contains("SET artifact_text = ?"));
    assert!(executes[1].sql().contains("AND attempt = ? AND status = 'running'"));
    assert_eq!(executes[1].params()[0], DbValue::from("candidate"));
    assert_eq!(executes[1].params()[4], DbValue::from(1));
    let transactions = db.transactions.lock().await;
    let [DbTransactionStep::Query(lock), DbTransactionStep::Execute(complete)] = transactions[0].as_slice()
        else { panic!("expected Run lock before completion") };
    assert!(lock.sql().contains("bcs_state_machine_runs") && lock.sql().ends_with("FOR UPDATE"));
    assert!(complete.sql().contains("AND attempt = ? AND status = 'running'"));
    assert_eq!(complete.params()[7], DbValue::from(1));
    assert!(executes[2].sql().contains("status NOT IN ('completed', 'failed', 'aborted')"));
    assert!(executes[3].sql().contains("AND attempt = ? AND status = 'failed'"));
    assert_eq!(executes[3].params()[4], DbValue::from(1));
    assert!(executes[4].sql().contains("SET status = 'skipped'"));
    assert!(executes[4].sql().contains("AND status IN ('pending', 'ready', 'retry_scheduled')"));
    assert_eq!(executes[4].params()[0], DbValue::from(2_200_u64));
}

#[tokio::test]
async fn mysql_human_activation_uses_empty_assignee_sentinel_and_persisted_deadline() {
    let db = Arc::new(RecordingDb::default());
    let store = MySqlCollaborationStore::new(db.clone(), "dev".to_string());

    let marked = store
        .mark_human_node_running_if_run_active(MarkHumanNodeRunningCommand {
            run_id: "sm-run-1".to_string(),
            node_id: "review".to_string(),
            attempt: 0,
            started_at_ms: 1_000,
            timeout_deadline_ms: 61_000,
        })
        .await
        .expect("mark Human node running");

    assert!(marked);
    let executes = db.executes.lock().await;
    assert_eq!(executes.len(), 1);
    assert!(executes[0].sql().contains("assignee_bot_id = ''"));
    assert_eq!(executes[0].params()[0], DbValue::from(1_000_u64));
    assert_eq!(executes[0].params()[1], DbValue::from(61_000_u64));
    assert_eq!(executes[0].params()[4], DbValue::from("review"));
}

#[tokio::test]
async fn mysql_human_response_is_atomically_persisted_once() {
    let db = Arc::new(RecordingDb::default());
    let store = MySqlCollaborationStore::new(db.clone(), "dev".to_string());

    let recorded = store
        .record_human_response_if_running(
            "sm-run-1",
            "review",
            0,
            "请补充风险说明".to_string(),
            "human_1001".to_string(),
        )
        .await
        .expect("record Human response");

    assert!(recorded);
    let executes = db.executes.lock().await;
    assert_eq!(executes.len(), 1);
    assert!(
        executes[0]
            .sql()
            .contains("SET artifact_text = ?, responded_by = ?")
    );
    assert!(executes[0].sql().contains("AND artifact_text IS NULL"));
    assert_eq!(
        executes[0].params()[0],
        DbValue::from("请补充风险说明")
    );
    assert_eq!(executes[0].params()[1], DbValue::from("human_1001"));
    assert_eq!(executes[0].params()[5], DbValue::from(0));
}

#[tokio::test]
async fn mysql_runtime_delivery_correlation_and_events_are_persistent() {
    let correlation = test_correlation();
    let db = Arc::new(RecordingDb {
        correlation_row: Mutex::new(Some(correlation_row(&correlation))),
        event_rows: Mutex::new(vec![collaboration_event_row(
            "sm-run-1",
            Some("answer"),
            Some(1),
            "chat.final",
            json!({"node_id": "answer", "attempt": 1, "text": "done"}),
            3_000,
        )]),
        ..RecordingDb::default()
    });
    let store = MySqlCollaborationStore::new(db.clone(), "dev".to_string());

    store
        .upsert_delivery_correlation(correlation.clone())
        .await
        .expect("upsert correlation");
    store
        .register_delivery_alias("delivery-1", "bot-run-1".to_string())
        .await
        .expect("register alias");
    let loaded = store
        .lookup_delivery_correlation("delivery-1")
        .await
        .expect("lookup correlation")
        .expect("correlation row");
    store
        .append_event(
            "sm-run-1",
            Some("answer"),
            Some(1),
            "chat.final",
            json!({"node_id": "answer", "attempt": 1, "text": "done"}),
            3_000,
        )
        .await
        .expect("append event");
    let events = store
        .list_events_by_run_and_type("sm-run-1", "chat.final")
        .await
        .expect("list events");
    let node_events = store
        .list_events_by_run_node_and_type("sm-run-1", "answer", "chat.final")
        .await
        .expect("list node events");

    assert_eq!(loaded.delivery_request_id, "delivery-1");
    assert_eq!(loaded.bot_delivery_run_id.as_deref(), Some("bot-run-1"));
    assert_eq!(events.len(), 1);
    assert_eq!(events[0].node_id.as_deref(), Some("answer"));
    assert_eq!(events[0].attempt, Some(1));
    assert_eq!(events[0].payload["text"].as_str(), Some("done"));
    assert_eq!(node_events.len(), 1);
    assert_eq!(node_events[0].payload["text"].as_str(), Some("done"));
    let transactions = db.transactions.lock().await;
    assert_eq!(transactions.len(), 1);
    assert_eq!(transactions[0].len(), 2);
    let executes = db.executes.lock().await;
    assert_eq!(executes.len(), 2);
    assert!(
        executes[0]
            .sql()
            .contains("bcs_state_machine_delivery_correlations")
    );
    assert!(executes[1].sql().contains("bcs_collaboration_events"));
    assert_eq!(executes[1].params()[2], DbValue::from("answer"));
    assert_eq!(executes[1].params()[3], DbValue::from(1));
}

#[tokio::test]
async fn mysql_runtime_cas_failures_return_false() {
    let db = Arc::new(RecordingDb {
        transaction_affected_rows: Mutex::new(VecDeque::from([1, 0])),
        execute_affected_rows: Mutex::new(VecDeque::from([0, 0, 0, 0, 0])),
        ..RecordingDb::default()
    });
    let store = MySqlCollaborationStore::new(db, "dev".to_string());

    let completed = store
        .complete_node_attempt(
            "sm-run-1",
            "answer",
            1,
            "complete".to_string(),
            "done".to_string(),
            None,
            2_000,
        )
        .await
        .expect("complete node");
    let artifact_recorded = store
        .record_node_artifact_if_running(
            "sm-run-1",
            "answer",
            1,
            "candidate".to_string(),
        )
        .await
        .expect("record node artifact");
    let human_response_recorded = store
        .record_human_response_if_running(
            "sm-run-1",
            "review",
            1,
            "response".to_string(),
            "human_1001".to_string(),
        )
        .await
        .expect("record Human response");
    let failed = store
        .fail_node_attempt("sm-run-1", "answer", 1, "error".to_string(), 2_000)
        .await
        .expect("fail node");
    let retry_scheduled = store
        .schedule_node_retry("sm-run-1", "answer", 1, 2)
        .await
        .expect("schedule retry");
    let run_updated = store
        .update_run_status(
            "sm-run-1",
            StateMachineRunStatus::Completed,
            Some("done".to_string()),
            None,
            2_100,
            Some(2_100),
        )
        .await
        .expect("update run");

    assert!(!completed);
    assert!(!artifact_recorded);
    assert!(!human_response_recorded);
    assert!(!failed);
    assert!(!retry_scheduled);
    assert!(!run_updated);
}

#[tokio::test]
async fn mysql_runtime_register_delivery_alias_errors_when_correlation_missing() {
    let db = Arc::new(RecordingDb {
        transaction_affected_rows: Mutex::new(VecDeque::from([0, 0])),
        ..RecordingDb::default()
    });
    let store = MySqlCollaborationStore::new(db, "dev".to_string());

    let err = store
        .register_delivery_alias("missing-delivery", "bot-run-1".to_string())
        .await
        .expect_err("missing correlation should error");

    assert!(err.to_string().contains("delivery correlation not found"));
}

#[tokio::test]
async fn memory_runtime_rejects_updates_for_missing_runs_nodes_and_correlations() {
    let store = MemoryCollaborationStore::new();

    assert!(
        store
            .update_run_status(
                "missing-run",
                StateMachineRunStatus::Failed,
                None,
                Some("failed".to_string()),
                2_000,
                Some(2_000),
            )
            .await
            .is_err()
    );
    assert!(
        store
            .mark_node_running(
                "missing-run",
                "missing-node",
                0,
                "delivery-1".to_string(),
                1_000,
            )
            .await
            .is_err()
    );
    assert!(
        store
            .register_delivery_alias("missing-delivery", "bot-run-1".to_string())
            .await
            .is_err()
    );

    store
        .create_run(test_run(), Vec::new())
        .await
        .expect("seed run without nodes");
    assert!(
        store
            .mark_node_running(
                "sm-run-1",
                "missing-node",
                0,
                "delivery-1".to_string(),
                1_000,
            )
            .await
            .is_err()
    );
}

#[tokio::test]
async fn mysql_runtime_propagates_database_failures_across_repository_operations() {
    let store = MySqlCollaborationStore::new(Arc::new(AlwaysFailDb), "dev".to_string());
    let definition = test_definition();
    let run = test_run();
    let node = test_node();

    assert!(
        StateMachineDefinitionRepoPort::upsert(&store, definition.clone())
            .await
            .is_err()
    );
    assert!(
        StateMachineDefinitionRepoPort::get(&store, &definition.id, definition.version)
            .await
            .is_err()
    );
    assert!(
        store
            .save_run_snapshot(&run, run.group_version, &definition, None, None)
            .await
            .is_err()
    );
    assert!(store.get_run_snapshot(&run.run_id).await.is_err());
    assert!(
        GroupRuntimeBindingRepoPort::get(&store, &run.group_id)
            .await
            .is_err()
    );
    assert!(
        store
            .bind_default_definition(&run.group_id, run.group_version, None, None, false)
            .await
            .is_err()
    );
    assert!(
        store
            .bind_default_definition_if_current(
                &run.group_id,
                run.group_version,
                None,
                None,
                None,
                false,
            )
            .await
            .is_err()
    );
    assert!(
        store
            .create_run(run.clone(), vec![node.clone()])
            .await
            .is_err()
    );
    assert!(store.get_run(&run.run_id).await.is_err());
    assert!(store.get_run_by_session_id(&run.session_id).await.is_err());
    assert!(store.list_node_runs(&run.run_id).await.is_err());
    assert!(
        store
            .get_node_run(&run.run_id, &node.node_id)
            .await
            .is_err()
    );
    assert!(
        store
            .mark_node_running(
                &run.run_id,
                &node.node_id,
                node.attempt,
                "delivery-failed".to_string(),
                1_000,
            )
            .await
            .is_err()
    );
    assert!(
        store
            .mark_node_running_if_run_active(
                &run.run_id,
                &node.node_id,
                node.attempt,
                "delivery-cas-failed".to_string(),
                1_000,
            )
            .await
            .is_err()
    );
    assert!(
        store
            .mark_human_node_running_if_run_active(MarkHumanNodeRunningCommand {
                run_id: run.run_id.clone(),
                node_id: "review".to_string(),
                attempt: 0,
                started_at_ms: 1_000,
                timeout_deadline_ms: 61_000,
            })
            .await
            .is_err()
    );
    assert!(
        store
            .record_node_artifact_if_running(
                &run.run_id,
                &node.node_id,
                node.attempt,
                "artifact".to_string(),
            )
            .await
            .is_err()
    );
    assert!(
        store
            .record_human_response_if_running(
                &run.run_id,
                "review",
                0,
                "response".to_string(),
                "human_1001".to_string(),
            )
            .await
            .is_err()
    );
    assert!(
        store
            .complete_node_attempt(
                &run.run_id,
                &node.node_id,
                node.attempt,
                "complete".to_string(),
                "artifact".to_string(),
                None,
                2_000,
            )
            .await
            .is_err()
    );
    assert!(
        store
            .fail_node_attempt(
                &run.run_id,
                &node.node_id,
                node.attempt,
                "failed".to_string(),
                2_000,
            )
            .await
            .is_err()
    );
    assert!(
        store
            .schedule_node_retry(&run.run_id, &node.node_id, node.attempt, node.attempt + 1)
            .await
            .is_err()
    );
    assert!(
        store
            .skip_node(&run.run_id, &node.node_id, 2_000)
            .await
            .is_err()
    );
    assert!(
        store
            .update_run_status(
                &run.run_id,
                StateMachineRunStatus::Failed,
                None,
                Some("failed".to_string()),
                2_000,
                Some(2_000),
            )
            .await
            .is_err()
    );
    assert!(
        store
            .upsert_delivery_correlation(test_correlation())
            .await
            .is_err()
    );
    assert!(
        store
            .register_delivery_alias("delivery-1", "bot-run-1".to_string())
            .await
            .is_err()
    );
    assert!(
        store
            .lookup_delivery_correlation("delivery-1")
            .await
            .is_err()
    );
    assert!(
        store
            .list_expired_running_node_runs(10_000, 0, 10)
            .await
            .is_err()
    );
    assert!(
        store
            .append_event(
                &run.run_id,
                Some(&node.node_id),
                Some(node.attempt),
                "test.event",
                json!({"ok": true}),
                2_000,
            )
            .await
            .is_err()
    );
    assert!(
        store
            .list_events_by_run_and_type(&run.run_id, "test.event")
            .await
            .is_err()
    );
    assert!(
        store
            .list_events_by_run_node_and_type(&run.run_id, &node.node_id, "test.event")
            .await
            .is_err()
    );
}

#[tokio::test]
async fn mysql_alias_lookup_propagates_second_query_failure() {
    let store =
        MySqlCollaborationStore::new(Arc::new(AliasLookupFailDb), "dev".to_string());

    assert!(
        store
            .lookup_delivery_correlation("bot-run-1")
            .await
            .is_err()
    );
}
