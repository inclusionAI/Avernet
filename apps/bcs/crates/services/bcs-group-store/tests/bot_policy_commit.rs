//! SQL Group commits recheck exact incremental `bot_policy` admission inside
//! the same transaction. Every read uses a migrated SQLite database and a cold
//! Store (a fresh Store over the same plugin) unless the test explicitly warms
//! one cache to prove failures never publish a candidate.

use std::sync::{Arc, Mutex};

use async_trait::async_trait;
use bcs_db_api::{
    DbError, DbExecuteResult, DbHealth, DbPlugin, DbResult, DbRow, DbStatement,
    DbTransactionStep, DbTransactionStepResult, DbValue,
};
use bcs_db_local::LocalSqliteDbPlugin;
use bcs_group_store::public_group_admission::admission_denied;
use bcs_group_store::{GroupRepoPort, MySqlGroupStore};
use bcs_service_api::port::repo::{CommitGroupEventfulMutation, GroupEventfulMutation};
use bcs_service_api::{
    Group, GroupMutableFieldsPatch, Participant, ParticipantRole, ServiceError,
};

const ENV: &str = "bot-policy-commit";

async fn migrated() -> Arc<dyn DbPlugin> {
    let db: Arc<dyn DbPlugin> = Arc::new(LocalSqliteDbPlugin::new().expect("sqlite db"));
    bcs_db_migrations::run_sqlite_migrations(db.as_ref())
        .await
        .expect("migrate sqlite");
    db
}

async fn seed_bot(db: &Arc<dyn DbPlugin>, id: &str) {
    db.execute(DbStatement::with_params(
        "INSERT INTO bcs_bots (bot_uuid, env, name, created_by) VALUES (?, ?, ?, 'system')",
        vec![DbValue::from(id), DbValue::from(ENV), DbValue::from(id)],
    ))
    .await
    .expect("seed bot");
}

async fn set_policy(db: &Arc<dyn DbPlugin>, id: &str, raw: &str) {
    db.execute(DbStatement::with_params(
        "DELETE FROM permission_profiles WHERE bot_id = ? AND env = ? AND name = 'bot_policy'",
        vec![DbValue::from(id), DbValue::from(ENV)],
    ))
    .await
    .expect("clear bot_policy");
    db.execute(DbStatement::with_params(
        "INSERT INTO permission_profiles \
         (bot_id, env, name, is_default, status, rules_template, revision, digest, created_by) \
         VALUES (?, ?, 'bot_policy', 0, 'active', ?, 1, 'test', 'system')",
        vec![DbValue::from(id), DbValue::from(ENV), DbValue::from(raw)],
    ))
    .await
    .expect("seed bot_policy");
}

const GRANTED: &str = r#"{"allow_public_workflow_usage":true}"#;
const REVOKED: &str = r#"{"allow_public_workflow_usage":false}"#;

async fn seed_granted(db: &Arc<dyn DbPlugin>, ids: &[&str]) {
    for id in ids {
        seed_bot(db, id).await;
        set_policy(db, id, GRANTED).await;
    }
}

fn group(id: &str, visibility: &str, bots: &[&str]) -> Group {
    let driver = bots.first().copied().expect("at least one bot");
    let participants = bots
        .iter()
        .map(|bot| {
            Participant::bot(
                *bot,
                if *bot == driver {
                    ParticipantRole::Driver
                } else {
                    ParticipantRole::Consultant
                },
            )
        })
        .collect::<Vec<_>>();
    let mut group = Group::new(id, driver, participants);
    group.visibility = visibility.into();
    group
}

fn admission_store(db: &Arc<dyn DbPlugin>) -> MySqlGroupStore {
    MySqlGroupStore::sqlite(Arc::clone(db), ENV.into()).with_public_group_admission()
}

fn cold_store(db: &Arc<dyn DbPlugin>) -> MySqlGroupStore {
    MySqlGroupStore::sqlite(Arc::clone(db), ENV.into())
}

async fn cold_group(db: &Arc<dyn DbPlugin>, id: &str) -> Option<Group> {
    cold_store(db).try_get(id).await.expect("cold read")
}

async fn blocking_ids(error: &ServiceError) -> Vec<String> {
    match error {
        ServiceError::ExistNonPublicBots { bots } => {
            bots.iter().map(|(id, _)| id.clone()).collect()
        }
        other => panic!("expected ExistNonPublicBots, got {other}"),
    }
}

// --- Coverage: every transition that admits Bots ---------------------------

#[tokio::test]
async fn new_public_group_requires_every_bot_policy() {
    let db = migrated().await;
    seed_granted(&db, &["a"]).await;
    seed_bot(&db, "b").await;
    set_policy(&db, "b", REVOKED).await;

    let denied = admission_store(&db)
        .upsert(group("g-new", "public", &["a", "b"]))
        .await
        .expect_err("revoked bot must block a new public group");
    assert_eq!(blocking_ids(&denied).await, vec!["b".to_string()]);
    assert!(cold_group(&db, "g-new").await.is_none());

    set_policy(&db, "b", GRANTED).await;
    admission_store(&db)
        .upsert(group("g-new", "public", &["a", "b"]))
        .await
        .expect("both policies granted");
    assert_eq!(
        cold_group(&db, "g-new").await.unwrap().visibility,
        "public"
    );
}

#[tokio::test]
async fn publish_rechecks_legacy_humans_against_live_registry_not_id_spelling() {
    let db = migrated().await;
    seed_granted(&db, &["driver"]).await;
    seed_bot(&db, "person").await;
    db.execute(DbStatement::new("UPDATE bcs_bots SET actor_kind='human' WHERE bot_uuid='person'"))
        .await.unwrap();
    seed_bot(&db, "human_bot").await;
    let repo = admission_store(&db);
    repo.upsert(group("legacy", "private", &["driver", "person", "human_bot"])).await.unwrap();
    let denied = repo.update_visibility("legacy", "public").await.unwrap_err();
    assert_eq!(blocking_ids(&denied).await, ["human_bot"]);
    assert_eq!(cold_group(&db, "legacy").await.unwrap().visibility, "private");
    set_policy(&db, "human_bot", GRANTED).await;
    repo.update_visibility("legacy", "public").await.unwrap();
    assert_eq!(cold_group(&db, "legacy").await.unwrap().visibility, "public");
}

#[tokio::test]
async fn private_to_public_rechecks_all_members() {
    let db = migrated().await;
    seed_granted(&db, &["a"]).await;
    seed_bot(&db, "b").await;
    set_policy(&db, "b", REVOKED).await;
    let repo = admission_store(&db);
    repo.upsert(group("g-pub", "private", &["a", "b"]))
        .await
        .expect("private groups need no admission");

    let denied = repo
        .update_visibility("g-pub", "public")
        .await
        .expect_err("revoked member must block the publish");
    assert_eq!(blocking_ids(&denied).await, vec!["b".to_string()]);
    let cold = cold_group(&db, "g-pub").await.unwrap();
    assert_eq!(cold.visibility, "private");
    assert_eq!(cold.version, 1);
}

#[tokio::test]
async fn public_to_public_checks_only_the_delta() {
    let db = migrated().await;
    seed_granted(&db, &["a", "b"]).await;
    seed_bot(&db, "c").await;
    set_policy(&db, "c", REVOKED).await;
    let repo = admission_store(&db);
    repo.upsert(group("g-delta", "public", &["a", "b"]))
        .await
        .expect("seed public group");
    let before = cold_group(&db, "g-delta").await.unwrap();

    let denied = repo
        .upsert(group("g-delta", "public", &["a", "b", "c"]))
        .await
        .expect_err("new revoked member must block");
    assert_eq!(blocking_ids(&denied).await, vec!["c".to_string()]);
    let cold = cold_group(&db, "g-delta").await.unwrap();
    assert_eq!(cold.version, before.version);
    assert_eq!(cold.participants.len(), 2);

    set_policy(&db, "c", GRANTED).await;
    repo.upsert(group("g-delta", "public", &["a", "b", "c"]))
        .await
        .expect("granted member is admitted");
    assert_eq!(cold_group(&db, "g-delta").await.unwrap().participants.len(), 3);
}

#[tokio::test]
async fn public_private_public_checks_the_new_public_transition() {
    let db = migrated().await;
    seed_granted(&db, &["a"]).await;
    let repo = admission_store(&db);
    repo.upsert(group("g-cycle", "public", &["a"]))
        .await
        .expect("seed public group");
    repo.update_visibility("g-cycle", "private")
        .await
        .expect("leaving public needs no admission");
    set_policy(&db, "a", REVOKED).await;

    let denied = repo
        .update_visibility("g-cycle", "public")
        .await
        .expect_err("second publish must recheck the closed policy");
    assert_eq!(blocking_ids(&denied).await, vec!["a".to_string()]);
    assert_eq!(
        cold_group(&db, "g-cycle").await.unwrap().visibility,
        "private"
    );
}

#[tokio::test]
async fn removed_then_reinvited_bot_is_checked_again() {
    let db = migrated().await;
    seed_granted(&db, &["a", "b"]).await;
    let repo = admission_store(&db);
    repo.upsert(group("g-reinvite", "public", &["a", "b"]))
        .await
        .expect("seed public group");
    repo.remove_participant("g-reinvite", "b")
        .await
        .expect("removal needs no admission");
    set_policy(&db, "b", REVOKED).await;

    let denied = repo
        .add_participant(
            "g-reinvite",
            Participant::bot("b", ParticipantRole::Consultant),
        )
        .await
        .expect_err("re-invited revoked bot must be blocked");
    assert_eq!(blocking_ids(&denied).await, vec!["b".to_string()]);
    assert!(cold_group(&db, "g-reinvite")
        .await
        .unwrap()
        .get_participant("b")
        .is_none());

    set_policy(&db, "b", GRANTED).await;
    repo.add_participant(
        "g-reinvite",
        Participant::bot("b", ParticipantRole::Consultant),
    )
    .await
    .expect("re-granted bot is admitted");
    assert!(cold_group(&db, "g-reinvite")
        .await
        .unwrap()
        .get_participant("b")
        .is_some());
}

// --- Incrementality --------------------------------------------------------

struct Probe {
    db: Arc<dyn DbPlugin>,
    facts_reads: Mutex<Vec<Vec<DbValue>>>,
    transactions: Mutex<Vec<Vec<String>>>,
    after_facts: Mutex<Option<String>>,
}

impl Probe {
    fn new(db: Arc<dyn DbPlugin>) -> Self {
        Self {
            db,
            facts_reads: Mutex::new(Vec::new()),
            transactions: Mutex::new(Vec::new()),
            after_facts: Mutex::new(None),
        }
    }
}

#[async_trait]
impl DbPlugin for Probe {
    async fn query(&self, statement: DbStatement) -> DbResult<Vec<DbRow>> {
        let facts = statement.sql().contains("p.name='bot_policy'");
        let params = statement.params().to_vec();
        if facts {
            self.facts_reads.lock().unwrap().push(params);
        }
        let rows = self.db.query(statement).await?;
        if facts {
            let hook = self.after_facts.lock().unwrap().take();
            if let Some(sql) = hook {
                self.db.execute(DbStatement::new(sql)).await?;
            }
        }
        Ok(rows)
    }

    async fn execute(&self, statement: DbStatement) -> DbResult<DbExecuteResult> {
        self.db.execute(statement).await
    }

    async fn health_check(&self) -> DbResult<DbHealth> {
        self.db.health_check().await
    }

    async fn transaction(
        &self,
        steps: Vec<DbTransactionStep>,
    ) -> DbResult<Vec<DbTransactionStepResult>> {
        let sqls = steps
            .iter()
            .map(|step| match step {
                DbTransactionStep::Query(statement)
                | DbTransactionStep::QueryRequired { statement, .. }
                | DbTransactionStep::Execute(statement)
                | DbTransactionStep::ExecuteChecked { statement, .. } => statement.sql().to_string(),
                _ => unreachable!("unsupported DbTransactionStep variant in bot policy commit recorder"),
            })
            .collect::<Vec<_>>();
        self.transactions.lock().unwrap().push(sqls);
        self.db.transaction(steps).await
    }
}

#[tokio::test]
async fn adding_c_never_reads_the_closed_policy_of_b() {
    let db = migrated().await;
    seed_granted(&db, &["a", "b", "c"]).await;
    let probe = Arc::new(Probe::new(db.clone()));
    let repo = MySqlGroupStore::sqlite(Arc::clone(&probe) as Arc<dyn DbPlugin>, ENV.into())
        .with_public_group_admission();
    repo.upsert(group("g-inc", "public", &["a", "b"]))
        .await
        .expect("seed public group");
    set_policy(&db, "b", REVOKED).await;
    probe.facts_reads.lock().unwrap().clear();

    repo.add_participant("g-inc", Participant::bot("c", ParticipantRole::Consultant))
        .await
        .expect("adding only the still-granted C");

    let reads = probe.facts_reads.lock().unwrap().clone();
    assert_eq!(reads.len(), 1, "one pre-read for the single delta chunk");
    assert_eq!(
        reads[0],
        vec![DbValue::from(ENV), DbValue::from("c")],
        "the incremental delta carries C and never the already-admitted B"
    );
}

#[tokio::test]
async fn last_batch_failure_rolls_back_prior_batches() {
    let db = migrated().await;
    let ids = (0..101)
        .map(|index| format!("bot-{index:03}"))
        .collect::<Vec<_>>();
    for id in &ids {
        seed_bot(&db, id).await;
        set_policy(
            &db,
            id,
            if id == "bot-100" { REVOKED } else { GRANTED },
        )
        .await;
    }
    let probe = Arc::new(Probe::new(db.clone()));
    let repo = MySqlGroupStore::sqlite(Arc::clone(&probe) as Arc<dyn DbPlugin>, ENV.into())
        .with_public_group_admission();
    let bot_refs = ids.iter().map(String::as_str).collect::<Vec<_>>();

    let denied = repo
        .upsert(group("g-batches", "public", &bot_refs))
        .await
        .expect_err("the second batch must fail the whole commit");
    assert_eq!(blocking_ids(&denied).await, vec!["bot-100".to_string()]);
    assert!(cold_group(&db, "g-batches").await.is_none());

    let reads = probe.facts_reads.lock().unwrap().len();
    // Two pre-read batches plus the single post-denial diagnosis pass.
    assert_eq!(reads, 4, "101 ids: two pre-reads and one diagnosis pass");
    let transactions = probe.transactions.lock().unwrap().clone();
    assert_eq!(transactions.len(), 1, "one attempted transaction");
    let steps = transactions.last().expect("one transaction");
    assert_eq!(
        steps.iter().filter(|sql| sql.contains("p.name='bot_policy'") && sql.contains("SELECT b.bot_uuid "))
            .count(),
        2,
        "one in-transaction recheck per batch"
    );
    assert_eq!(
        steps.iter().filter(|sql| sql.as_str() == "SELECT ? AS admitted").count(),
        2,
        "one must-consume binding per batch"
    );
}

// --- Failure semantics and exact error matching ----------------------------

fn update_policy_sql(id: &str, raw: &str) -> String {
    format!(
        "UPDATE permission_profiles SET rules_template = '{raw}' WHERE bot_id = '{id}' AND env = '{ENV}' AND name = 'bot_policy'"
    )
}

#[tokio::test]
async fn revoked_after_the_application_precheck_is_denied_at_commit() {
    let db = migrated().await;
    seed_granted(&db, &["a", "b"]).await;
    let probe = Arc::new(Probe::new(db.clone()));
    *probe.after_facts.lock().unwrap() = Some(update_policy_sql("b", REVOKED));
    let repo = MySqlGroupStore::sqlite(Arc::clone(&probe) as Arc<dyn DbPlugin>, ENV.into())
        .with_public_group_admission();

    let denied = repo
        .upsert(group("g-revoked", "public", &["a", "b"]))
        .await
        .expect_err("a precheck that was true cannot outrun the transaction");
    assert_eq!(blocking_ids(&denied).await, vec!["b".to_string()]);
    assert!(cold_group(&db, "g-revoked").await.is_none());
}

#[tokio::test]
async fn raw_policy_text_change_after_the_pre_read_is_a_conflict() {
    let db = migrated().await;
    seed_granted(&db, &["a", "b"]).await;
    let probe = Arc::new(Probe::new(db.clone()));
    *probe.after_facts.lock().unwrap() = Some(update_policy_sql(
        "b",
        r#"{"allow_public_workflow_usage":true,"note":"changed"}"#,
    ));
    let repo = MySqlGroupStore::sqlite(Arc::clone(&probe) as Arc<dyn DbPlugin>, ENV.into())
        .with_public_group_admission();

    let error = repo
        .upsert(group("g-raw", "public", &["a", "b"]))
        .await
        .expect_err("byte-exact recheck must reject rewritten text");
    assert!(matches!(error, ServiceError::Conflict(_)), "{error}");
    assert!(cold_group(&db, "g-raw").await.is_none());
}

#[tokio::test]
async fn duplicate_and_escape_aliased_policy_keys_never_commit() {
    for raw in [
        r#"{"allow_public_workflow_usage":true,"allow_public_workflow_usage":false}"#,
        r#"{"allow_public_workflow_usage":false,"allow_public_workflow_usage":true}"#,
        "{\"allow_public_workflow_usage\":false,\"allow_public_workflow_\\u0075sage\":true}",
        "{\"allow_public_workflow_\\u0075sage\":true,\"allow_public_workflow_usage\":false}",
    ] {
        let db = migrated().await;
        seed_bot(&db, "a").await;
        set_policy(&db, "a", raw).await;
        let error = admission_store(&db)
            .upsert(group("g-corrupt", "public", &["a"]))
            .await
            .expect_err("corrupt policy text must fail the commit");
        assert!(matches!(error, ServiceError::InternalError(_)), "{error}");
        assert!(cold_group(&db, "g-corrupt").await.is_none());
    }
}

// --- Reserved-name history integrity ---------------------------------------

#[tokio::test]
async fn invalid_default_flag_on_a_sibling_blocks_publish_even_after_pre_read() {
    for during_commit in [false, true] {
        let db = migrated().await;
        seed_granted(&db, &["a"]).await;
        let probe = Arc::new(Probe::new(db.clone()));
        let repo = MySqlGroupStore::sqlite(probe.clone(), ENV.into()).with_public_group_admission();
        repo.upsert(group("g-flag", "private", &["a"])).await.unwrap();
        let sql = format!("INSERT INTO permission_profiles \
            (bot_id,env,name,is_default,status,rules_template,digest,created_by) \
            VALUES ('a','{ENV}','bot_policy',1,'deleted','{{}}','d','system')");
        if during_commit {
            *probe.after_facts.lock().unwrap() = Some(sql);
        } else {
            db.execute(DbStatement::new(sql)).await.unwrap();
        }
        let err = repo.upsert(group("g-flag", "public", &["a"])).await.expect_err("invalid sibling");
        assert!(matches!(err, ServiceError::InternalError(_)), "{err}");
        assert_eq!(cold_group(&db, "g-flag").await.unwrap().visibility, "private");
        let rows = db.query(DbStatement::new("SELECT rules_template FROM permission_profiles ORDER BY id")).await.unwrap();
        assert_eq!(rows.len(), 2);
        assert_eq!(rows[0].get_string("rules_template").unwrap().as_deref(), Some(GRANTED));
        assert_eq!(rows[1].get_string("rules_template").unwrap().as_deref(), Some("{}"));
    }
}

#[tokio::test]
async fn invalid_policy_history_is_an_integrity_error_not_an_admission() {
    // One active grant plus one tombstoned sibling for the same Bot: SQL
    // admission must refuse the corrupt history exactly like GET/PATCH/facts,
    // never silently admit by picking the active row.
    let db = migrated().await;
    seed_granted(&db, &["a"]).await;
    db.execute(DbStatement::with_params(
        "INSERT INTO permission_profiles \
         (bot_id, env, name, is_default, status, rules_template, revision, digest, created_by) \
         VALUES ('a', ?, 'bot_policy', 0, 'deleted', '{}', 9, 'tomb', 'system')",
        vec![DbValue::from(ENV)],
    ))
    .await
    .expect("seed tombstone sibling");
    let error = admission_store(&db)
        .upsert(group("g-history", "public", &["a"]))
        .await
        .expect_err("active plus tombstoned history must fail, never admit");
    assert!(matches!(error, ServiceError::InternalError(_)), "{error}");
    assert!(cold_group(&db, "g-history").await.is_none());

    // A tombstone-only policy behind a live Bot is corrupt, not an ordinary
    // blocking denial.
    let db = migrated().await;
    seed_bot(&db, "a").await;
    db.execute(DbStatement::with_params(
        "INSERT INTO permission_profiles \
         (bot_id, env, name, is_default, status, rules_template, revision, digest, created_by) \
         VALUES ('a', ?, 'bot_policy', 0, 'deleted', '{}', 3, 'tomb', 'system')",
        vec![DbValue::from(ENV)],
    ))
    .await
    .expect("seed tombstone-only policy");
    let error = admission_store(&db)
        .upsert(group("g-tomb", "public", &["a"]))
        .await
        .expect_err("tombstone-only history must fail as an integrity error");
    assert!(matches!(error, ServiceError::InternalError(_)), "{error}");
    assert!(cold_group(&db, "g-tomb").await.is_none());
}

#[tokio::test]
async fn admission_denial_matches_the_full_row_and_step_suffix_only() {
    let message = "transaction parameter 0 references missing row 1 from step 10";
    let error = DbError::InvalidInput(message.to_string());
    assert!(admission_denied(&error, &[(10, 1)]));
    assert!(!admission_denied(&error, &[(1, 10)]), "1/step-10 must not match row-10/step-1");
    assert!(!admission_denied(&error, &[(10, 10)]));
    assert!(!admission_denied(&error, &[(10, 11)]));
    assert!(!admission_denied(
        &DbError::Backend(message.to_string()),
        &[(10, 1)]
    ));
}

// --- upsert semantics ------------------------------------------------------

#[tokio::test]
async fn create_only_insert_is_admitted_and_cannot_overwrite() {
    let db = migrated().await;
    seed_granted(&db, &["a"]).await;
    seed_bot(&db, "b").await;
    set_policy(&db, "b", REVOKED).await;
    let repo = admission_store(&db);

    let denied = repo
        .create_with_catalog_labels(group("g-create", "public", &["a", "b"]), None)
        .await
        .expect_err("create_only cannot bypass admission");
    assert_eq!(blocking_ids(&denied).await, vec!["b".to_string()]);
    assert!(cold_group(&db, "g-create").await.is_none());

    let mut seeded = group("g-create", "private", &["a"]);
    seeded.label = Some("original".into());
    repo.create_with_catalog_labels(seeded, None)
        .await
        .expect("private create");
    let mut replacement = group("g-create", "private", &["a"]);
    replacement.label = Some("overwrite".into());
    let conflict = repo
        .create_with_catalog_labels(replacement, None)
        .await
        .expect_err("strict insert must not overwrite");
    assert!(matches!(conflict, ServiceError::Conflict(_)), "{conflict}");
    assert_eq!(
        cold_group(&db, "g-create").await.unwrap().label.as_deref(),
        Some("original")
    );
}

#[tokio::test]
async fn ordinary_upsert_bumps_on_change_and_keeps_noop_semantics() {
    let db = migrated().await;
    seed_granted(&db, &["a"]).await;
    let repo = admission_store(&db);
    repo.upsert(group("g-update", "private", &["a"]))
        .await
        .expect("seed group");
    let before = cold_group(&db, "g-update").await.unwrap();

    let mut changed = before.clone();
    changed.label = Some("renamed".into());
    repo.upsert(changed).await.expect("label update");
    let updated = cold_group(&db, "g-update").await.unwrap();
    assert_eq!(updated.label.as_deref(), Some("renamed"));
    assert_eq!(updated.version, before.version + 1);

    // Re-upserting the exact stored state is a no-op and does not bump.
    repo.upsert(updated.clone()).await.expect("no-op upsert");
    let noop = cold_group(&db, "g-update").await.unwrap();
    assert_eq!(noop.version, updated.version);
    assert_eq!(noop.label, updated.label);
}

#[tokio::test]
async fn ordinary_upsert_cas_binds_the_snapshot_version() {
    let db = migrated().await;
    seed_granted(&db, &["a"]).await;
    let repo = admission_store(&db);
    repo.upsert(group("g-cas", "private", &["a"]))
        .await
        .expect("seed group");
    let probe = Arc::new(Probe::new(db.clone()));
    *probe.after_facts.lock().unwrap() = Some(
        "UPDATE bcs_groups SET version = version + 1 WHERE group_id = 'g-cas' AND env = 'bot-policy-commit'"
            .to_string(),
    );
    let racing = MySqlGroupStore::sqlite(Arc::clone(&probe) as Arc<dyn DbPlugin>, ENV.into())
        .with_public_group_admission();
    let mut candidate = cold_group(&db, "g-cas").await.unwrap();
    candidate.visibility = "public".into();
    candidate.label = Some("racing".into());

    let error = racing
        .upsert(candidate)
        .await
        .expect_err("the version must be re-checked inside the transaction");
    assert!(matches!(error, ServiceError::Conflict(_)), "{error}");
    let after = cold_group(&db, "g-cas").await.unwrap();
    assert_eq!(after.visibility, "private");
    assert_ne!(after.label.as_deref(), Some("racing"));
}

#[tokio::test]
async fn provider_scope_rejection_keeps_priority_over_policy() {
    let db = migrated().await;
    db.execute(DbStatement::with_params(
        "INSERT INTO bcs_providers (provider_id, env, name, config, created_by, owners) \
         VALUES ('p', ?, 'P', '{\"collaboration_scope\":\"same_owner\"}', 'system', '[]')",
        vec![DbValue::from(ENV)],
    ))
    .await
    .unwrap();
    db.execute(DbStatement::with_params(
        "INSERT INTO bcs_bots (bot_uuid, env, name, provider_id, created_by) VALUES ('a', ?, 'A', 'p', 'system')",
        vec![DbValue::from(ENV)],
    ))
    .await
    .unwrap();
    set_policy(&db, "a", REVOKED).await;
    let repo = admission_store(&db);

    let create = repo
        .upsert(group("g-provider", "public", &["a"]))
        .await
        .expect_err("provider rejection wins");
    assert!(matches!(create, ServiceError::Forbidden(_)), "{create}");
    assert!(cold_group(&db, "g-provider").await.is_none());

    repo.upsert(group("g-provider", "private", &["a"]))
        .await
        .expect("private insert bypasses the public provider guard");
    let update = repo
        .upsert(group("g-provider", "public", &["a"]))
        .await
        .expect_err("provider rejection still wins on update");
    assert!(matches!(update, ServiceError::Forbidden(_)), "{update}");
    assert_eq!(
        cold_group(&db, "g-provider").await.unwrap().visibility,
        "private"
    );
}

// --- Batch cost accounting -------------------------------------------------

#[tokio::test]
async fn admission_batch_cost_is_pinned() {
    for (count, chunks) in [(0usize, 0usize), (100, 1), (101, 2), (256, 3)] {
        let db = migrated().await;
        let probe = Arc::new(Probe::new(db));
        let repo = MySqlGroupStore::sqlite(Arc::clone(&probe) as Arc<dyn DbPlugin>, ENV.into())
            .with_public_group_admission();
        let ids = (0..count)
            .map(|index| format!("bot-{index:03}"))
            .collect::<Vec<_>>();
        let mut steps = Vec::new();
        let checks = repo
            .append_admission(&mut steps, &ids)
            .await
            .expect("admission assembly");
        assert_eq!(probe.facts_reads.lock().unwrap().len(), chunks, "{count} ids");
        assert_eq!(checks.len(), chunks, "{count} ids");
        assert_eq!(steps.len(), chunks * 2, "{count} ids");
        assert_eq!(
            steps
                .iter()
                .filter(|step| matches!(step, DbTransactionStep::Query(statement) if statement.sql() == "SELECT ? AS admitted"))
                .count(),
            chunks,
            "{count} ids: one binding per batch"
        );
        assert_eq!(
            steps
                .iter()
                .filter(|step| matches!(step, DbTransactionStep::Query(statement) if statement.sql().contains("p.name='bot_policy'")))
                .count(),
            chunks,
            "{count} ids: one recheck per batch"
        );
    }
}

#[tokio::test]
async fn empty_admission_list_adds_no_steps() {
    let db = migrated().await;
    let repo = admission_store(&db);
    let mut steps = Vec::new();
    let checks = repo.append_admission(&mut steps, &[]).await.unwrap();
    assert!(checks.is_empty());
    assert!(steps.is_empty(), "an empty list must never add a bogus step");
}

#[tokio::test]
async fn eventful_denial_leaves_version_members_card_event_and_cache_unchanged() {
    let db = migrated().await;
    seed_granted(&db, &["driver"]).await;
    seed_bot(&db, "consultant").await;
    set_policy(&db, "consultant", REVOKED).await;
    let repo = admission_store(&db);
    let mut seeded = Group::new(
        "g-eventful",
        "driver",
        vec![Participant::bot("driver", ParticipantRole::Driver)],
    );
    seeded.visibility = "public".into();
    seeded.group_strategy = bcs_service_api::GroupStrategy::ManagerWorker;
    seeded.label = Some("stable".into());
    repo.create_with_catalog_labels(seeded, None)
        .await
        .expect("seed public manager-worker group");
    let before = cold_group(&db, "g-eventful").await.unwrap();
    let card_before = repo
        .read_card_snapshot("g-eventful")
        .await
        .unwrap()
        .expect("card")
        .card_template;

    // Warm this Store's cache; a rejected commit must not publish the candidate.
    repo.try_get("g-eventful").await.unwrap();
    let event = bcs_service_api::port::NewEvent {
        event_id: "evt-denied".into(),
        event_type: "group.updated".into(),
        schema_version: bcs_service_api::types::EVENT_SCHEMA_VERSION_V1.into(),
        producer: "bot-policy-commit-test".into(),
        producer_key: "evt-denied:v1".into(),
        occurred_at: "2026-08-19T00:00:00.000Z".into(),
        subject: bcs_service_api::types::EventSubject {
            subject_type: "group".into(),
            id: "g-eventful".into(),
        },
        scope: bcs_service_api::types::EventScope {
            group_id: Some("g-eventful".into()),
            ..Default::default()
        },
        stream_key: "group:g-eventful".into(),
        actor: None,
        correlation_id: None,
        causation_event_id: None,
        trace_id: None,
        data: Default::default(),
    };
    let denied = repo
        .commit_eventful_mutation(CommitGroupEventfulMutation {
            group_id: "g-eventful".into(),
            expected_version: before.version,
            mutated_at_ms: 1_787_028_000_000,
            mutation: GroupEventfulMutation::AddParticipant {
                participant: Participant::bot("consultant", ParticipantRole::Consultant),
                actor_is_public: true,
            },
            event: Some(bcs_service_api::port::repo::AppendEventRecord {
                event,
                recorded_at: "2026-08-19T00:00:00.001Z".into(),
                retention_until_ms: 2_000_000_000_000,
                env: ENV.into(),
            }),
        })
        .await
        .expect_err("revoked consultant must be rejected");
    assert_eq!(blocking_ids(&denied).await, vec!["consultant".to_string()]);

    let after = cold_group(&db, "g-eventful").await.unwrap();
    assert_eq!(after.version, before.version);
    assert_eq!(after.participants.len(), 1);
    assert_eq!(after.visibility, "public");
    assert!(repo.try_get("g-eventful").await.unwrap().unwrap().get_participant("consultant").is_none());
    let card_after = repo
        .read_card_snapshot("g-eventful")
        .await
        .unwrap()
        .expect("card")
        .card_template;
    assert_eq!(card_after, card_before);
    let events = db
        .query(DbStatement::with_params(
            "SELECT COUNT(*) AS count FROM bcs_events WHERE env = ? AND stream_key = ?",
            vec![DbValue::from(ENV), DbValue::from("group:g-eventful")],
        ))
        .await
        .unwrap();
    let count: i64 = bcs_db_api::db_get_column(&events[0], "count").unwrap();
    assert_eq!(count, 0, "a rejected commit appends no Event");
    // A no-op patch also preserves the label mutation surface.
    let noop = repo
        .patch_mutable_fields(
            "g-eventful",
            GroupMutableFieldsPatch {
                label: Some("stable".into()),
                ..Default::default()
            },
        )
        .await;
    assert!(noop.is_ok(), "unchanged patch remains a no-op: {noop:?}");
}

// --- Group-scope epoch row on the production admission path (QR round 3) ----

/// Minimal group-scoped append record, mirroring the production append shape.
fn scoped_append(event_id: &str, group_id: &str) -> bcs_service_api::port::repo::AppendEventRecord {
    bcs_service_api::port::repo::AppendEventRecord {
        event: bcs_service_api::port::NewEvent {
            event_id: event_id.into(),
            event_type: "group.created".into(),
            schema_version: bcs_service_api::types::EVENT_SCHEMA_VERSION_V1.into(),
            producer: "bot-policy-commit-test".into(),
            producer_key: format!("{event_id}:v1"),
            occurred_at: "2026-08-19T00:00:00.000Z".into(),
            subject: bcs_service_api::types::EventSubject {
                subject_type: "group".into(),
                id: group_id.into(),
            },
            scope: bcs_service_api::types::EventScope {
                group_id: Some(group_id.into()),
                ..Default::default()
            },
            stream_key: format!("group:{group_id}"),
            actor: None,
            correlation_id: None,
            causation_event_id: None,
            trace_id: None,
            data: Default::default(),
        },
        recorded_at: "2026-08-19T00:00:00.001Z".into(),
        retention_until_ms: 2_000_000_000_000,
        env: ENV.into(),
    }
}

#[tokio::test]
async fn admitted_create_writes_the_group_scope_epoch_row_in_the_same_commit() {
    // QR round-3 P0-2 regression: both production assemblies build the SQL
    // group store with public admission, so the admitted create path IS the
    // production creation path. Since the append shared lock is
    // `QueryRequired` (min one row), that path must write the group-scope
    // epoch row inside the SAME transaction as the group INSERT; otherwise
    // a new group fails its first group-level append with a missing-row
    // rollback (migrations only backfill pre-existing groups).
    let db = migrated().await;
    seed_granted(&db, &["a"]).await;
    let probe = Arc::new(Probe::new(db.clone()));
    let repo = MySqlGroupStore::sqlite(Arc::clone(&probe) as Arc<dyn DbPlugin>, ENV.into())
        .with_public_group_admission();

    repo.upsert(group("g-epoch", "public", &["a"]))
        .await
        .expect("admitted create");

    // Regression guard: the epoch upsert ran inside the creation transaction
    // itself (one unit of work with the group row), never as a second commit.
    let transactions = probe.transactions.lock().unwrap().clone();
    let create = transactions
        .iter()
        .find(|sqls| sqls.iter().any(|sql| sql.contains("INSERT INTO bcs_groups")))
        .expect("the create transaction must have been recorded");
    assert!(
        create
            .iter()
            .any(|sql| sql.contains("INSERT INTO bcs_event_scope_epochs")),
        "the admitted create must include the scope epoch upsert in the same transaction, got {create:?}"
    );

    // The created group owns exactly one durable epoch row.
    let rows = db
        .query(DbStatement::with_params(
            "SELECT epoch FROM bcs_event_scope_epochs \
             WHERE env = ? AND scope_type = 'group' AND scope_id = ?",
            vec![DbValue::from(ENV), DbValue::from("g-epoch")],
        ))
        .await
        .expect("read the scope epoch row");
    assert_eq!(rows.len(), 1, "exactly one epoch row for the new group");

    // Positive end-to-end: the FIRST group-level append succeeds, because
    // the fixed creation UoW already wrote the row the shared lock requires.
    use bcs_service_api::port::repo::EventRepoPort as _;
    let events = bcs_event_store::DbEventStore::sqlite(db.clone());
    events
        .append_event(scoped_append("evt-epoch-first", "g-epoch"))
        .await
        .expect("first group-level append succeeds after the create UoW");
    assert!(
        events.get_event("evt-epoch-first", ENV).await.unwrap().is_some(),
        "the first append must be committed"
    );

    // Negative counter-example: the identical append fails closed when the
    // epoch row is missing — the state a pre-fix admitted create left the
    // group in — proving the positive case is carried by the epoch row.
    db.execute(DbStatement::with_params(
        "DELETE FROM bcs_event_scope_epochs \
         WHERE env = ? AND scope_type = 'group' AND scope_id = ?",
        vec![DbValue::from(ENV), DbValue::from("g-epoch")],
    ))
    .await
    .expect("drop the epoch row for the counter-example");
    let error = events
        .append_event(scoped_append("evt-epoch-gone", "g-epoch"))
        .await
        .expect_err("an append without the epoch row must fail closed");
    let rendered = error.to_string();
    assert!(
        rendered.contains("required at least 1"),
        "unexpected missing-epoch error: {rendered}"
    );
    assert!(
        events.get_event("evt-epoch-gone", ENV).await.unwrap().is_none(),
        "the failed append must not have committed the event"
    );
}
