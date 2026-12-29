//! Real-MySQL lock-wait contract for session creation (CR rework round 4).
//!
//! The reviewer's cross-connection experiments showed a parallel
//! session-create change misclassifying duplicate keys and replaying
//! transactions around concurrent deletes. This contract pins THIS
//! repository's single retry layer (`insert_session`'s
//! `transaction_with_lock_wait_retry`) against a REAL MySQL database:
//!
//! * a genuine `HY000 1205` on the group scope epoch row (intrusive writes
//!   run first, the shared-lock read blocks behind another connection's
//!   exclusive row lock) replays within the shared budget and commits the
//!   session and its creation event exactly once;
//! * a PERSISTENT holder exhausts the budget (3 total attempts with the
//!   shared 100/400 ms backoff) and the create fails with no residue, while
//!   the next create after the release succeeds;
//! * ambiguous commit outcomes and duplicate keys are fail-closed single
//!   attempts (pinned in the SQLite conformance suite; the MySQL classifier
//!   itself is the plugin's structured `LockWaitTimeout` minted here).
//!
//! `BCS_TEST_MYSQL_URL` must point at an ISOLATED disposable EMPTY MySQL
//! database; a missing URL fails the entry immediately and the URL is never
//! logged. SQLite's `database is locked` is deliberately outside this
//! contract: it is not replayed (pinned separately in
//! `conformance_session_repo.rs`).

#![allow(clippy::expect_used, clippy::unwrap_used)]

use std::sync::Arc;
use std::time::{Duration, Instant};

use bcs_config_api::mysql::MysqlConnectionConfig;
use bcs_config_api::{MysqlDbConfig, StatementProtocol};
use bcs_db_api::{DbPlugin, DbStatement, DbValue};
use bcs_db_mysql::{MysqlDbManager, MysqlDbPlugin};
use bcs_group_store::{GroupBuilder, GroupRepoPort, MySqlGroupStore};
use bcs_service_api::port::NewEvent;
use bcs_service_api::port::repo::{
    AppendEventRecord, CreateSessionWithEvent, NewSessionParams, SessionRepoPort,
};
use bcs_service_api::types::{EVENT_SCHEMA_VERSION_V1, EventScope, EventSubject};
use bcs_service_api::{Participant, ParticipantRole, ServiceError};
use bcs_session_store::MySqlSessionStore;
#[path = "../../../test-support/authority_mysql_chain.rs"]
mod mysql_chain;

use mysql_async::prelude::Queryable;
use mysql_async::{Conn, Opts};
use mysql_chain::MysqlConformanceDb;

const ENV: &str = "dev";

/// Real lock waits must be fast enough for CI: the victim store's ONLY
/// pooled connection lowers its `innodb_lock_wait_timeout` to one second
/// before the contract runs, so every blocked statement is a genuine
/// server-side `HY000 1205` after a real wait, not a mocked one.
async fn victim_store_on_single_connection(
) -> (MySqlSessionStore, Arc<dyn DbPlugin>, MysqlDbManager) {
    let url = std::env::var("BCS_TEST_MYSQL_URL")
        .expect("BCS_TEST_MYSQL_URL must be set to run the ignored MySQL conformance gate");
    let opts = Opts::from_url(&url).expect("BCS_TEST_MYSQL_URL must be a valid MySQL URL");
    let mut config = MysqlDbConfig::new()
        .with_database(opts.db_name().expect(
            "BCS_TEST_MYSQL_URL must include an isolated disposable database name",
        ))
        .with_connection(MysqlConnectionConfig {
            connection_type: "direct".to_string(),
            host: Some(opts.ip_or_hostname().to_string()),
            port: Some(opts.tcp_port()),
            user: opts.user().map(str::to_string),
            password: opts.pass().map(str::to_string),
            extra: Default::default(),
        })
        .with_statement_protocol(StatementProtocol::Text);
    config.pool_size = 1;
    config.min_pool_size = 1;
    let manager = MysqlDbManager::new(config)
        .await
        .expect("open the victim's single-connection MySQL pool");
    let plugin: Arc<dyn DbPlugin> = Arc::new(MysqlDbPlugin::new(manager.clone(), "bcs"));
    plugin
        .execute(DbStatement::new(
            "SET SESSION innodb_lock_wait_timeout = 1",
        ))
        .await
        .expect("lower the victim session's lock wait timeout");
    let rows = plugin
        .query(DbStatement::new(
            "SELECT @@SESSION.innodb_lock_wait_timeout AS v",
        ))
        .await
        .expect("read back the victim session's lock wait timeout");
    let timeout: i64 = bcs_db_api::db_get_column(&rows[0], "v").expect("timeout column");
    assert_eq!(timeout, 1, "the victim session must keep the lowered timeout");
    let store = MySqlSessionStore::new(plugin.clone(), ENV.to_string());
    (store, plugin, manager)
}

/// A raw second connection that holds an exclusive row lock on the group
/// scope epoch row until released.
struct EpochRowHolder {
    conn: Conn,
}

impl EpochRowHolder {
    async fn acquire(group_id: &str) -> Self {
        let url = std::env::var("BCS_TEST_MYSQL_URL")
            .expect("BCS_TEST_MYSQL_URL must be set to run the ignored MySQL conformance gate");
        let mut conn = Conn::new(Opts::from_url(&url).expect("valid MySQL URL"))
            .await
            .expect("open the holder's independent MySQL connection");
        conn.query_drop("SET SESSION innodb_lock_wait_timeout = 50")
            .await
            .expect("the holder never waits: it only holds");
        conn.query_drop("START TRANSACTION")
            .await
            .expect("holder transaction");
        conn.query_drop(&format!(
            "SELECT epoch FROM bcs_event_scope_epochs \
             WHERE env = '{ENV}' AND scope_type = 'group' AND scope_id = '{group_id}' FOR UPDATE"
        ))
        .await
        .expect("take the exclusive row lock on the scope epoch row");
        Self { conn }
    }

    async fn release(mut self) {
        self.conn
            .query_drop("COMMIT")
            .await
            .expect("release the exclusive row lock");
    }
}

fn create_params(session_id: &str) -> NewSessionParams {
    NewSessionParams {
        id: Some(session_id.to_string()),
        participants: vec![Participant::bot("bot-1", ParticipantRole::Driver)],
        ..NewSessionParams::default()
    }
}

fn created_event(session_id: &str, group_id: &str, tag: &str) -> AppendEventRecord {
    AppendEventRecord {
        event: NewEvent {
            event_id: format!("evt-lw-{tag}"),
            event_type: "session.created".to_string(),
            schema_version: EVENT_SCHEMA_VERSION_V1.to_string(),
            producer: "session-store-test".to_string(),
            producer_key: format!("evt-lw-{tag}"),
            occurred_at: "2026-12-28T12:00:00.000Z".to_string(),
            subject: EventSubject {
                subject_type: "session".to_string(),
                id: session_id.to_string(),
            },
            scope: EventScope {
                group_id: Some(group_id.to_string()),
                session_id: Some(session_id.to_string()),
                ..EventScope::default()
            },
            stream_key: format!("session:{session_id}"),
            actor: None,
            correlation_id: None,
            causation_event_id: None,
            trace_id: None,
            data: Default::default(),
        },
        recorded_at: "2026-12-28T12:00:00.001Z".to_string(),
        retention_until_ms: 2_000_000_000_000,
        env: ENV.to_string(),
    }
}

async fn count_for_session(db: &dyn DbPlugin, sql: &str, session_id: &str) -> i64 {
    let rows = db
        .query(DbStatement::with_params(
            sql,
            vec![DbValue::from(ENV), DbValue::from(session_id)],
        ))
        .await
        .expect("count query");
    bcs_db_api::db_get_column(rows.first().expect("count row"), "c").expect("count column")
}

/// Plan-§6-shaped MySQL gate: the session-create lock-wait contract above.
#[tokio::test]
#[ignore = "requires BCS_TEST_MYSQL_URL; CI runs the session-create lock-wait MySQL contract"]
async fn session_create_lock_wait_contract_on_real_mysql() {
    let database = MysqlConformanceDb::open_empty().await;
    let applied = database.apply_full_migration_chain().await;
    assert!(
        !applied.is_empty(),
        "full MySQL migration chain applied ({} versions)",
        applied.len()
    );

    let groups = MySqlGroupStore::new(database.plugin.clone(), ENV.to_string());
    for group_id in ["group-lw-transient", "group-lw-persistent"] {
        let group = GroupBuilder::new("driver").id(group_id).build();
        groups.upsert(group).await.unwrap_or_else(|error| {
            panic!("seed group {group_id} with its scope epoch row: {error:?}")
        });
        // Sanity: the production creation unit of work wrote the epoch row
        // the shared-lock append read requires.
        let rows = database
            .plugin
            .query(DbStatement::with_params(
                "SELECT epoch FROM bcs_event_scope_epochs \
                 WHERE env = ? AND scope_type = 'group' AND scope_id = ?",
                vec![DbValue::from(ENV), DbValue::from(group_id)],
            ))
            .await
            .expect("read the seeded epoch row");
        assert_eq!(
            rows.len(),
            1,
            "the group creation unit of work must own exactly one epoch row for {group_id}"
        );
    }

    let (victim, victim_plugin, victim_manager) = victim_store_on_single_connection().await;

    // -- Scenario 1: transient hold ------------------------------------
    // The holder takes the epoch row lock, the victim's first attempt faces
    // a real 1205 and rolls back; the holder releases during the second
    // attempt's wait so the replay commits.
    {
        let holder = EpochRowHolder::acquire("group-lw-transient").await;
        let session_id = "group-lw-transient:00000001".to_string();
        let started = Instant::now();
        let victim_create = tokio::spawn({
            let store = MySqlSessionStore::new(victim_plugin.clone(), ENV.to_string());
            let group_id = "group-lw-transient".to_string();
            let params = create_params(&session_id);
            let event = created_event(&session_id, &group_id, "transient");
            async move {
                store
                    .create_with_event(CreateSessionWithEvent {
                        group_id,
                        params,
                        event,
                    })
                    .await
            }
        });
        tokio::time::sleep(Duration::from_millis(1550)).await;
        holder.release().await;
        let session = victim_create
            .await
            .expect("join the create")
            .expect("a transient lock wait must replay within the budget");
        let elapsed = started.elapsed();
        assert_eq!(session.id, session_id);
        assert!(
            elapsed >= Duration::from_millis(1000),
            "the create must have waited through a real server-side lock wait: {elapsed:?}"
        );
        assert_eq!(
            count_for_session(
                database.plugin.as_ref(),
                "SELECT COUNT(*) AS c FROM bcs_group_sessions WHERE env = ? AND session_id = ?",
                &session_id,
            )
            .await,
            1,
            "exactly one session row"
        );
        assert_eq!(
            count_for_session(
                database.plugin.as_ref(),
                "SELECT COUNT(*) AS c FROM bcs_events WHERE env = ? AND session_id = ?",
                &session_id,
            )
            .await,
            1,
            "exactly one creation event across the replay"
        );
    }

    // -- Scenario 2: persistent hold exhausts the budget -----------------
    // The holder never releases during the create: the budget bounds the
    // victim to three attempts (1s lock waits + 100/400 ms backoffs), the
    // create fails, and NOTHING is left behind; the next create after the
    // release succeeds through the same budget.
    {
        let holder = EpochRowHolder::acquire("group-lw-persistent").await;
        let session_id = "group-lw-persistent:00000002".to_string();
        let started = Instant::now();
        let result = victim
            .create_with_event(CreateSessionWithEvent {
                group_id: "group-lw-persistent".to_string(),
                params: create_params(&session_id),
                event: created_event(&session_id, "group-lw-persistent", "persistent"),
            })
            .await;
        let elapsed = started.elapsed();
        holder.release().await;

        let error = result.expect_err("a persistent hold must exhaust the budget");
        match &error {
            ServiceError::InternalError(message) => {
                assert!(
                    message.contains("1205"),
                    "the lock wait failure must surface: {message}"
                );
            }
            other => panic!("expected InternalError, got {other:?}"),
        }
        assert!(
            elapsed >= Duration::from_millis(3300),
            "three real lock waits plus the shared backoffs must have elapsed: {elapsed:?}"
        );
        assert!(
            elapsed <= Duration::from_secs(10),
            "the budget must bound the attempts: {elapsed:?}"
        );
        for (label, sql) in [
            (
                "registry",
                "SELECT COUNT(*) AS c FROM bcs_session_registry WHERE env = ? AND session_id = ?",
            ),
            (
                "session",
                "SELECT COUNT(*) AS c FROM bcs_group_sessions WHERE env = ? AND session_id = ?",
            ),
            (
                "events",
                "SELECT COUNT(*) AS c FROM bcs_events WHERE env = ? AND session_id = ?",
            ),
        ] {
            assert_eq!(
                count_for_session(database.plugin.as_ref(), sql, &session_id).await,
                0,
                "no {label} residue may survive the exhausted budget"
            );
        }

        // The fixture stays healthy: once the row lock is gone a fresh
        // create commits through the same single-connection budget.
        let follow_up_id = "group-lw-persistent:00000003".to_string();
        victim
            .create_with_event(CreateSessionWithEvent {
                group_id: "group-lw-persistent".to_string(),
                params: create_params(&follow_up_id),
                event: created_event(&follow_up_id, "group-lw-persistent", "follow-up"),
            })
            .await
            .expect("a create after the release must succeed");
    }

    victim_manager.close().await;
    database.close().await;
}

