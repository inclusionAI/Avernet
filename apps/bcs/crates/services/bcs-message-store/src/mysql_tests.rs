    use super::*;

    use std::{collections::BTreeMap, sync::Arc};

    use bcs_db_api::{
        DbError, DbExecuteResult, DbHealth, DbResult, DbRow, DbTransactionStepResult,
    };
    use tokio::sync::Mutex;

    #[derive(Default)]
    struct CapturingDb {
        executed: Mutex<Vec<DbStatement>>,
        queried: Mutex<Vec<DbStatement>>,
        fail_queries: std::sync::atomic::AtomicBool,
    }

    #[async_trait]
    impl DbPlugin for CapturingDb {
        async fn query(&self, statement: DbStatement) -> DbResult<Vec<DbRow>> {
            self.queried.lock().await.push(statement);
            if self.fail_queries.load(std::sync::atomic::Ordering::Relaxed) {
                return Err(DbError::InvalidInput("injected query failure".into()));
            }
            Ok(Vec::new())
        }

        async fn execute(&self, statement: DbStatement) -> DbResult<DbExecuteResult> {
            self.executed.lock().await.push(statement);
            Ok(DbExecuteResult::default())
        }

        async fn transaction(
            &self,
            steps: Vec<DbTransactionStep>,
        ) -> DbResult<Vec<DbTransactionStepResult>> {
            if steps.len() != 3 {
                return Err(DbError::InvalidInput(format!(
                    "unexpected transaction steps: {}",
                    steps.len()
                )));
            }
            let mut executed = self.executed.lock().await;
            for step in &steps {
                if let DbTransactionStep::Execute(statement) = step {
                    executed.push(statement.clone());
                }
            }
            let mut row = BTreeMap::new();
            row.insert("current_msg_seq".to_string(), DbValue::from(1_i64));
            Ok(vec![
                DbTransactionStepResult::Executed(DbExecuteResult {
                    affected_rows: 1,
                    last_insert_id: None,
                }),
                DbTransactionStepResult::Rows(vec![DbRow::new(row)]),
                DbTransactionStepResult::Executed(DbExecuteResult {
                    affected_rows: 1,
                    last_insert_id: None,
                }),
            ])
        }

        async fn health_check(&self) -> DbResult<DbHealth> {
            Ok(DbHealth::healthy())
        }
    }

    #[tokio::test]
    async fn canonical_history_lookup_bounds_batches_and_stops_on_failure() {
        let db = Arc::new(CapturingDb::default());
        let repo = MySqlMessageStore::new(db.clone(), "history-env".into());
        for count in [0_usize, 1, 200, 201, 450] {
            db.queried.lock().await.clear();
            let keys = (0..count).map(|i| format!("key-{i}")).collect::<Vec<_>>();
            repo.get_state_machine_messages_by_keys("session", &keys).await.unwrap();
            let queries = db.queried.lock().await;
            assert_eq!(queries.len(), 2 * count.div_ceil(200));
            for query in queries.iter() {
                assert!(query.params().len() <= 202);
                assert!(query.sql().contains("LIMIT 401"));
                assert_eq!(query.params()[0], DbValue::from("history-env"));
                assert_eq!(query.params()[1], DbValue::from("session"));
            }
        }
        db.queried.lock().await.clear();
        db.fail_queries.store(true, std::sync::atomic::Ordering::Relaxed);
        let keys = (0..450).map(|i| format!("key-{i}")).collect::<Vec<_>>();
        assert!(repo.get_state_machine_messages_by_keys("session", &keys).await.is_err());
        assert_eq!(db.queried.lock().await.len(), 1);
    }

    #[tokio::test]
    async fn append_message_binds_missing_client_msg_id_as_null() {
        let db = Arc::new(CapturingDb::default());
        let store = MySqlMessageStore::new(db.clone(), "dev".to_string());

        store
            .append_message(NewMessage {
                group_id: "group-1".to_string(),
                session_id: "group-1:session".to_string(),
                sender_id: "bot-worker".to_string(),
                sender_type: SenderType::Bot,
                message_type: "chat".to_string(),
                content: serde_json::json!("hello"),
                client_msg_id: None,
                owner_bot_id: Some("bot-worker".to_string()),
                created_at: 1,
                run_id: "run-1".to_string(),
                visibility_domain: MessageVisibilityDomain::Chat,
                audience: None,
            })
            .await
            .expect("append should succeed");

        let executed = db.executed.lock().await;
        let insert = executed
            .iter()
            .find(|statement| statement.sql().contains("INSERT INTO bcs_messages"))
            .expect("expected insert statement");
        assert_eq!(insert.params().get(9), Some(&DbValue::Null));
        assert_eq!(
            insert.params().get(10),
            Some(&DbValue::from(Some("bot-worker".to_string())))
        );
    }

    /// SQLite-backed store that records every `query` it sends, so the
    /// activity tests can assert one round trip per id chunk.
    struct RecordingDb {
        inner: Arc<dyn DbPlugin>,
        queried: Mutex<Vec<DbStatement>>,
    }

    impl RecordingDb {
        fn new(inner: Arc<dyn DbPlugin>) -> Self {
            Self { inner, queried: Mutex::new(Vec::new()) }
        }
    }

    #[async_trait]
    impl DbPlugin for RecordingDb {
        async fn query(&self, statement: DbStatement) -> DbResult<Vec<DbRow>> {
            self.queried.lock().await.push(statement.clone());
            self.inner.query(statement).await
        }

        async fn execute(&self, statement: DbStatement) -> DbResult<DbExecuteResult> {
            self.inner.execute(statement).await
        }

        async fn transaction(
            &self,
            steps: Vec<DbTransactionStep>,
        ) -> DbResult<Vec<DbTransactionStepResult>> {
            self.inner.transaction(steps).await
        }

        async fn health_check(&self) -> DbResult<DbHealth> {
            self.inner.health_check().await
        }
    }

    async fn activity_store(env: &str) -> (Arc<RecordingDb>, MySqlMessageStore) {
        use bcs_db_local::LocalSqliteDbPlugin;
        let db: Arc<dyn DbPlugin> =
            Arc::new(LocalSqliteDbPlugin::new().expect("open in-memory sqlite"));
        bcs_db_migrations::run_sqlite_migrations(db.as_ref())
            .await
            .expect("run sqlite migrations");
        let recording = Arc::new(RecordingDb::new(db));
        let store = MySqlMessageStore::sqlite(recording.clone(), env.to_string());
        (recording, store)
    }

    /// Seed one session's persisted log; each message gets its own
    /// `created_at` so the aggregate assertions are unambiguous.
    async fn seed_activity(
        db: &RecordingDb,
        env: &str,
        group_id: &str,
        session_id: &str,
        created_at: &[u64],
    ) {
        for (index, at) in created_at.iter().enumerate() {
            db.execute(DbStatement::with_params(
                "INSERT INTO bcs_messages (message_id, group_id, session_id, session_seq, env, \
                 sender_id, sender_type, message_type, content, created_at) \
                 VALUES (?, ?, ?, ?, ?, 'bot', 'bot', 'chat', '{}', ?)",
                vec![
                    DbValue::from(format!("{env}-{session_id}-{index}")),
                    DbValue::from(group_id),
                    DbValue::from(session_id),
                    DbValue::from(index as i64 + 1),
                    DbValue::from(env),
                    DbValue::from(*at),
                ],
            ))
            .await
            .expect("seed message");
        }
    }

    /// Empty id lists short-circuit to an empty map and issue no query.
    #[tokio::test]
    async fn last_activity_empty_id_list_makes_no_query() {
        let (db, store) = activity_store("dev").await;
        seed_activity(&db, "dev", "g-a", "s-a", &[1_000]).await;
        db.queried.lock().await.clear();

        assert!(store.last_activity_by_group_ids(&[]).await.unwrap().is_empty());
        assert!(store.last_activity_by_session_ids(&[]).await.unwrap().is_empty());
        assert!(db.queried.lock().await.is_empty(), "empty batches must not query");
    }

    /// Q1/Q3: per-id `MAX(created_at)` in epoch ms, one aggregate per shape.
    #[tokio::test]
    async fn last_activity_returns_max_created_at_per_group_and_session() {
        let (db, store) = activity_store("dev").await;
        seed_activity(&db, "dev", "g-a", "s-a", &[1_000, 5_000, 3_000]).await;
        seed_activity(&db, "dev", "g-b", "s-b", &[2_000, 7_000, 4_000]).await;

        let groups = store
            .last_activity_by_group_ids(&["g-a".to_string(), "g-b".to_string()])
            .await
            .unwrap();
        assert_eq!(groups.len(), 2);
        assert_eq!(groups.get("g-a"), Some(&5_000));
        assert_eq!(groups.get("g-b"), Some(&7_000));

        let sessions = store
            .last_activity_by_session_ids(&["s-a".to_string(), "s-b".to_string()])
            .await
            .unwrap();
        assert_eq!(sessions.len(), 2);
        assert_eq!(sessions.get("s-a"), Some(&5_000));
        assert_eq!(sessions.get("s-b"), Some(&7_000));
    }

    /// Ids without any persisted message are absent from the map (design D1
    /// fallback stays with the caller); they share the chunked round trip.
    #[tokio::test]
    async fn last_activity_omits_ids_without_messages() {
        let (db, store) = activity_store("dev").await;
        seed_activity(&db, "dev", "g-known", "s-known", &[4_200]).await;

        let groups = store
            .last_activity_by_group_ids(&["g-known".to_string(), "g-missing".to_string()])
            .await
            .unwrap();
        assert_eq!(groups.len(), 1);
        assert_eq!(groups.get("g-known"), Some(&4_200));
        assert!(!groups.contains_key("g-missing"));

        let sessions = store
            .last_activity_by_session_ids(&["s-known".to_string(), "s-missing".to_string()])
            .await
            .unwrap();
        assert_eq!(sessions.len(), 1);
        assert_eq!(sessions.get("s-known"), Some(&4_200));
        assert!(!sessions.contains_key("s-missing"));
    }

    /// 250 distinct ids exceed the store's 200-id IN-list chunk, so each shape
    /// must issue two round trips and merge both halves.
    #[tokio::test]
    async fn last_activity_covers_ids_beyond_one_chunk() {
        let (db, store) = activity_store("dev").await;
        db.execute(DbStatement::new(
            "WITH RECURSIVE n(x) AS (SELECT 0 UNION ALL SELECT x+1 FROM n WHERE x<249) \
             INSERT INTO bcs_messages (message_id, group_id, session_id, session_seq, env, \
             sender_id, sender_type, message_type, content, created_at) \
             SELECT printf('m-%03d', x), printf('g-%03d', x), printf('s-%03d', x), 1, 'dev', \
             'bot', 'bot', 'chat', '{}', 1000 + x FROM n",
        ))
        .await
        .expect("seed 250 groups");

        let group_ids: Vec<String> = (0..250).map(|index| format!("g-{index:03}")).collect();
        db.queried.lock().await.clear();
        let groups = store.last_activity_by_group_ids(&group_ids).await.unwrap();
        assert_eq!(groups.len(), 250);
        assert_eq!(groups.get("g-000"), Some(&1_000));
        assert_eq!(groups.get("g-249"), Some(&1_249));
        {
            let queries = db.queried.lock().await;
            assert_eq!(queries.len(), 2, "one round trip per 200-id chunk");
            assert_eq!(queries[0].params().len(), 201);
            assert_eq!(queries[1].params().len(), 51);
            for query in queries.iter() {
                assert_eq!(query.params()[0], DbValue::from("dev"));
            }
        }

        let session_ids: Vec<String> = (0..250).map(|index| format!("s-{index:03}")).collect();
        db.queried.lock().await.clear();
        let sessions = store.last_activity_by_session_ids(&session_ids).await.unwrap();
        assert_eq!(sessions.len(), 250);
        assert_eq!(sessions.get("s-000"), Some(&1_000));
        assert_eq!(sessions.get("s-249"), Some(&1_249));
        assert_eq!(db.queried.lock().await.len(), 2);
    }

    /// A candidate with thousands of messages next to shallow ones must still
    /// report its own maximum (functional assertion; cost is measured in the
    /// verification task).
    #[tokio::test]
    async fn last_activity_deep_history_candidate_uses_its_max() {
        let (db, store) = activity_store("dev").await;
        db.execute(DbStatement::new(
            "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x<3000) \
             INSERT INTO bcs_messages (message_id, group_id, session_id, session_seq, env, \
             sender_id, sender_type, message_type, content, created_at) \
             SELECT printf('deep-%05d', x), 'g-deep', 's-deep', x, 'dev', \
             'bot', 'bot', 'chat', '{}', 1000 + x FROM n",
        ))
        .await
        .expect("seed deep history");
        seed_activity(&db, "dev", "g-shallow", "s-shallow", &[9_000_000]).await;

        let groups = store
            .last_activity_by_group_ids(&["g-deep".to_string(), "g-shallow".to_string()])
            .await
            .unwrap();
        assert_eq!(groups.get("g-deep"), Some(&4_000));
        assert_eq!(groups.get("g-shallow"), Some(&9_000_000));

        let sessions = store
            .last_activity_by_session_ids(&["s-deep".to_string(), "s-shallow".to_string()])
            .await
            .unwrap();
        assert_eq!(sessions.get("s-deep"), Some(&4_000));
        assert_eq!(sessions.get("s-shallow"), Some(&9_000_000));
    }

    /// Env isolation: rows of another env never count, even for the same ids
    /// and with newer timestamps — and only-another-env ids stay absent.
    #[tokio::test]
    async fn last_activity_never_counts_another_environment() {
        let (db, store) = activity_store("dev").await;
        seed_activity(&db, "dev", "g-shared", "s-shared", &[1_000]).await;
        seed_activity(&db, "prod", "g-shared", "s-shared", &[9_000]).await;
        seed_activity(&db, "prod", "g-prod-only", "s-prod-only", &[9_000]).await;

        let groups = store
            .last_activity_by_group_ids(&["g-shared".to_string(), "g-prod-only".to_string()])
            .await
            .unwrap();
        assert_eq!(groups.len(), 1);
        assert_eq!(groups.get("g-shared"), Some(&1_000));

        let sessions = store
            .last_activity_by_session_ids(&["s-shared".to_string(), "s-prod-only".to_string()])
            .await
            .unwrap();
        assert_eq!(sessions.len(), 1);
        assert_eq!(sessions.get("s-shared"), Some(&1_000));
    }

    /// D5-revised in-group aggregate: per-session `MAX(created_at)` over the
    /// group's whole message log, in one round trip (design D5 Q4).
    #[tokio::test]
    async fn last_activity_in_group_returns_max_created_at_per_session() {
        let (db, store) = activity_store("dev").await;
        seed_activity(&db, "dev", "g-a", "g-a:s1", &[1_000, 5_000, 3_000]).await;
        seed_activity(&db, "dev", "g-a", "g-a:s2", &[2_000]).await;
        seed_activity(&db, "dev", "g-b", "g-b:s1", &[9_000]).await;
        seed_activity(&db, "prod", "g-a", "g-a:s3", &[9_000]).await;

        let activity = store.last_activity_in_group("g-a").await.unwrap();
        assert_eq!(activity.len(), 2, "other groups / envs stay out");
        assert_eq!(activity.get("g-a:s1"), Some(&5_000));
        assert_eq!(activity.get("g-a:s2"), Some(&2_000));
        assert!(store.last_activity_in_group("g-missing").await.unwrap().is_empty());
    }

    /// The aggregate issues exactly ONE query regardless of how many
    /// sessions the group has — the bounded-read replacement for chunking
    /// the candidate ids through `last_activity_by_session_ids`.
    #[tokio::test]
    async fn last_activity_in_group_stays_one_round_trip_as_the_group_grows() {
        let (db, store) = activity_store("dev").await;
        for index in 0..250_u32 {
            seed_activity(&db, "dev", "g-big", &format!("g-big:s{index:03}"), &[1_000 + index as u64])
                .await;
        }
        db.queried.lock().await.clear();

        let activity = store.last_activity_in_group("g-big").await.unwrap();

        assert_eq!(activity.len(), 250);
        assert_eq!(activity.get("g-big:s000"), Some(&1_000));
        assert_eq!(activity.get("g-big:s249"), Some(&1_249));
        let queries = db.queried.lock().await;
        assert_eq!(queries.len(), 1, "250 sessions aggregate in one round trip");
        assert_eq!(queries[0].params().len(), 2, "env + group only, no id binds");
        assert!(queries[0].sql().contains("GROUP BY session_id"));
    }

    /// Counts `transaction` calls and can inject a bounded number of
    /// ZDAS-style lock wait timeouts (HY000 1205) before letting the call
    /// succeed.
    struct FlakyLockWaitDb {
        transaction_calls: std::sync::atomic::AtomicUsize,
        lock_wait_failures: usize,
        hard_failure: Option<String>,
    }

    impl FlakyLockWaitDb {
        fn new(lock_wait_failures: usize) -> Self {
            Self {
                transaction_calls: std::sync::atomic::AtomicUsize::new(0),
                lock_wait_failures,
                hard_failure: None,
            }
        }

        fn always_failing(message: &str) -> Self {
            Self {
                transaction_calls: std::sync::atomic::AtomicUsize::new(0),
                lock_wait_failures: 0,
                hard_failure: Some(message.to_string()),
            }
        }
    }

    #[async_trait]
    impl DbPlugin for FlakyLockWaitDb {
        async fn query(&self, _statement: DbStatement) -> DbResult<Vec<DbRow>> {
            Ok(Vec::new())
        }

        async fn execute(&self, _statement: DbStatement) -> DbResult<DbExecuteResult> {
            Ok(DbExecuteResult::default())
        }

        async fn transaction(
            &self,
            _steps: Vec<DbTransactionStep>,
        ) -> DbResult<Vec<DbTransactionStepResult>> {
            self.transaction_calls
                .fetch_add(1, std::sync::atomic::Ordering::Relaxed);
            if let Some(message) = &self.hard_failure {
                return Err(DbError::Backend(message.clone()));
            }
            let calls = self
                .transaction_calls
                .load(std::sync::atomic::Ordering::Relaxed);
            if calls <= self.lock_wait_failures {
                return Err(DbError::Backend(
                    "tx.error: ERROR HY000 (1205): Lock wait timeout exceeded; \
                     try restarting transaction"
                        .to_string(),
                ));
            }
            let mut row = BTreeMap::new();
            row.insert("current_msg_seq".to_string(), DbValue::from(7_i64));
            Ok(vec![
                DbTransactionStepResult::Executed(DbExecuteResult {
                    affected_rows: 1,
                    last_insert_id: None,
                }),
                DbTransactionStepResult::Rows(vec![DbRow::new(row)]),
                DbTransactionStepResult::Executed(DbExecuteResult {
                    affected_rows: 1,
                    last_insert_id: None,
                }),
            ])
        }

        async fn health_check(&self) -> DbResult<DbHealth> {
            Ok(DbHealth::healthy())
        }
    }

    fn append_message_with_event_command(message_id: &str) -> AppendMessageWithEvent {
        use bcs_service_api::port::NewEvent;
        use bcs_service_api::port::repo::AppendEventRecord;
        use bcs_service_api::types::{EVENT_SCHEMA_VERSION_V1, EventScope, EventSubject};

        AppendMessageWithEvent {
            message_id: message_id.to_string(),
            message: NewMessage {
                group_id: "group-1".to_string(),
                session_id: "group-1:session".to_string(),
                sender_id: "bot-worker".to_string(),
                sender_type: SenderType::Bot,
                message_type: "chat".to_string(),
                content: serde_json::json!("hello"),
                client_msg_id: None,
                owner_bot_id: Some("bot-worker".to_string()),
                created_at: 1,
                run_id: "run-1".to_string(),
                visibility_domain: MessageVisibilityDomain::Chat,
                audience: None,
            },
            event: AppendEventRecord {
                event: NewEvent {
                    event_id: format!("evt-{message_id}"),
                    event_type: "message.created".to_string(),
                    schema_version: EVENT_SCHEMA_VERSION_V1.to_string(),
                    producer: "group-flow".to_string(),
                    producer_key: "message:created".to_string(),
                    occurred_at: "2026-12-25T00:00:00.000Z".to_string(),
                    subject: EventSubject {
                        subject_type: "message".to_string(),
                        id: message_id.to_string(),
                    },
                    scope: EventScope {
                        group_id: Some("group-1".to_string()),
                        session_id: Some("group-1:session".to_string()),
                        ..EventScope::default()
                    },
                    stream_key: "group:group-1:session".to_string(),
                    actor: None,
                    correlation_id: None,
                    causation_event_id: None,
                    trace_id: None,
                    data: BTreeMap::new(),
                },
                recorded_at: "2026-12-25T00:00:01.000Z".to_string(),
                retention_until_ms: 2_000_000_000_000,
                env: "dev".to_string(),
            },
        }
    }

    #[tokio::test]
    async fn append_message_with_event_replays_lock_wait_timeouts_with_bounded_budget() {
        let db = Arc::new(FlakyLockWaitDb::new(2));
        let store = MySqlMessageStore::new(db.clone(), "dev".to_string());

        let persisted = store
            .append_message_with_event(append_message_with_event_command("msg-evt-1"))
            .await
            .expect("append should recover from transient lock wait timeouts");
        assert_eq!(persisted.message_id, "msg-evt-1");
        assert_eq!(persisted.session_seq, 7);
        assert_eq!(
            db.transaction_calls.load(std::sync::atomic::Ordering::Relaxed),
            3,
            "two 1205 failures plus one successful replay"
        );
    }

    #[tokio::test]
    async fn append_message_with_event_fails_closed_after_retry_budget_is_exhausted() {
        let db = Arc::new(FlakyLockWaitDb::new(usize::MAX));
        let store = MySqlMessageStore::new(db.clone(), "dev".to_string());

        let error = store
            .append_message_with_event(append_message_with_event_command("msg-evt-2"))
            .await
            .expect_err("persistent lock waits must surface as an error");
        assert!(
            format!("{error}").contains("1205"),
            "error should carry the upstream lock wait timeout: {error}"
        );
        assert_eq!(
            db.transaction_calls.load(std::sync::atomic::Ordering::Relaxed),
            3,
            "the retry budget must stay bounded even under persistent contention"
        );
    }

    #[tokio::test]
    async fn append_message_with_event_never_replays_non_lock_wait_failures() {
        // Negative counterexample: an ambiguous outcome such as a duplicate
        // key violation must not be auto-retried — a replay could hide a
        // committed attempt or turn a transient error into a data race.
        let db = Arc::new(FlakyLockWaitDb::always_failing(
            "ERROR 1062 (23000): Duplicate entry 'msg-evt-3' for key 'PRIMARY'",
        ));
        let store = MySqlMessageStore::new(db.clone(), "dev".to_string());

        let error = store
            .append_message_with_event(append_message_with_event_command("msg-evt-3"))
            .await
            .expect_err("duplicate key failures must fail immediately");
        assert!(format!("{error}").contains("1062"));
        assert_eq!(
            db.transaction_calls.load(std::sync::atomic::Ordering::Relaxed),
            1,
            "no replay for failures that do not roll back cleanly"
        );
    }

    /// Builds an [`AppendMessageWithEvent`] command carrying a `client_msg_id`
    /// so the idempotency-during-retry path is exercised.
    fn append_message_with_event_command_with_client_msg(
        message_id: &str,
        client_msg_id: &str,
    ) -> AppendMessageWithEvent {
        let mut command = append_message_with_event_command(message_id);
        command.message.client_msg_id = Some(client_msg_id.to_string());
        command
    }

    /// Simulates a concurrent commit of the same `client_msg_id` during this
    /// append's 1205 backoff (R2, major): the first idempotency lookup sees no
    /// duplicate; the 1205 confirms a rollback; the second lookup — the
    /// per-attempt re-validation before the retry — returns the message the
    /// concurrent request committed, so the replayed INSERT is never issued.
    struct ConcurrentCommitDb {
        transaction_calls: std::sync::atomic::AtomicUsize,
        idempotency_queries: std::sync::atomic::AtomicUsize,
    }

    impl ConcurrentCommitDb {
        fn existing_row() -> DbRow {
            let mut row = BTreeMap::new();
            row.insert("message_id".to_string(), DbValue::from("concurrent-msg"));
            row.insert("group_id".to_string(), DbValue::from("group-1"));
            row.insert("session_id".to_string(), DbValue::from("group-1:session"));
            row.insert("session_seq".to_string(), DbValue::from(42_i64));
            row.insert("env".to_string(), DbValue::from("dev"));
            row.insert("sender_id".to_string(), DbValue::from("bot-worker"));
            row.insert("sender_type".to_string(), DbValue::from("bot"));
            row.insert("message_type".to_string(), DbValue::from("chat"));
            row.insert("content".to_string(), DbValue::from("hello"));
            row.insert("client_msg_id".to_string(), DbValue::from("client-1"));
            row.insert("status".to_string(), DbValue::from("normal"));
            row.insert("owner_bot_id".to_string(), DbValue::from("bot-worker"));
            row.insert("visibility_domain".to_string(), DbValue::from("chat"));
            row.insert("audience_kind".to_string(), DbValue::Null);
            row.insert("audience_actor_ids_json".to_string(), DbValue::Null);
            row.insert("created_at".to_string(), DbValue::from(2_i64));
            row.insert("run_id".to_string(), DbValue::from("run-1"));
            DbRow::new(row)
        }
    }

    #[async_trait]
    impl DbPlugin for ConcurrentCommitDb {
        async fn query(&self, statement: DbStatement) -> DbResult<Vec<DbRow>> {
            // The only `client_msg_id = ?` lookup in this flow is the idempotency
            // pre-check run before each attempt.
            if statement.sql().contains("client_msg_id = ?") {
                let n = self
                    .idempotency_queries
                    .fetch_add(1, std::sync::atomic::Ordering::Relaxed)
                    + 1;
                if n >= 2 {
                    // A concurrent request committed the same client_msg_id
                    // during this append's 1205 backoff.
                    return Ok(vec![Self::existing_row()]);
                }
            }
            Ok(Vec::new())
        }

        async fn execute(&self, _statement: DbStatement) -> DbResult<DbExecuteResult> {
            Ok(DbExecuteResult::default())
        }

        async fn transaction(
            &self,
            _steps: Vec<DbTransactionStep>,
        ) -> DbResult<Vec<DbTransactionStepResult>> {
            let calls = self
                .transaction_calls
                .fetch_add(1, std::sync::atomic::Ordering::Relaxed)
                + 1;
            // First attempt: confirmed-rollback 1205. A second attempt would
            // succeed, but the per-retry idempotency re-validation short-
            // circuits before the transaction is re-run.
            if calls == 1 {
                return Err(DbError::LockWaitTimeout(
                    "tx.error: ERROR HY000 (1205): Lock wait timeout exceeded".to_string(),
                ));
            }
            let mut row = BTreeMap::new();
            row.insert("current_msg_seq".to_string(), DbValue::from(7_i64));
            Ok(vec![
                DbTransactionStepResult::Executed(DbExecuteResult {
                    affected_rows: 1,
                    last_insert_id: None,
                }),
                DbTransactionStepResult::Rows(vec![DbRow::new(row)]),
                DbTransactionStepResult::Executed(DbExecuteResult {
                    affected_rows: 1,
                    last_insert_id: None,
                }),
            ])
        }

        async fn health_check(&self) -> DbResult<DbHealth> {
            Ok(DbHealth::healthy())
        }
    }

    #[tokio::test]
    async fn append_message_with_event_restores_concurrent_client_msg_id_instead_of_rewriting() {
        // R2 major: the idempotency lookup used to run once, before the
        // transaction. After a confirmed 1205 rollback, a different request
        // that committed the same `client_msg_id` during the backoff left its
        // row in place; replaying the byte-identical INSERT (a fresh
        // `message_id`, no unique key on `client_msg_id`) then wrote a second
        // row. Re-running the lookup before every bounded attempt now restores
        // the duplicate and never re-runs the insert transaction.
        let db = Arc::new(ConcurrentCommitDb {
            transaction_calls: std::sync::atomic::AtomicUsize::new(0),
            idempotency_queries: std::sync::atomic::AtomicUsize::new(0),
        });
        let store = MySqlMessageStore::new(db.clone(), "dev".to_string());

        let persisted = store
            .append_message_with_event(append_message_with_event_command_with_client_msg(
                "msg-evt-4",
                "client-1",
            ))
            .await
            .expect("the concurrent duplicate is restored, not double-written");

        assert_eq!(
            persisted.message_id, "concurrent-msg",
            "the concurrently committed message is returned, not the new message_id"
        );
        assert_eq!(persisted.session_seq, 42);
        assert_eq!(
            db.transaction_calls.load(std::sync::atomic::Ordering::Relaxed),
            1,
            "the replayed INSERT is never issued after the idempotency re-validation"
        );
        assert_eq!(
            db.idempotency_queries.load(std::sync::atomic::Ordering::Relaxed),
            2,
            "the idempotency lookup re-ran before the retry and found the duplicate"
        );
    }
