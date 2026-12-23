//! `BotPolicyRepoPort` conformance driver for the SQLite-backed
//! [`DbBotPolicyStore`].
//!
//! The shared harness in `bcs_test_support` pins the authenticated GET
//! (seeding once), repeated saves, `Missing` unknown Bots and fact reads after
//! writes. The extra cases pin the policy-specific rules: exact visibility
//! seeding, explicit close-before-first-GET, unknown-key preservation, corrupt
//! duplicate keys failing every read/write, tombstone integrity, batch bounds
//! and the dedicated `bot_policy` profile shape.

#![allow(clippy::expect_used, clippy::unwrap_used)]

use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::Arc;

use async_trait::async_trait;
use bcs_db_api::{
    DbExecuteResult, DbHealth, DbPlugin, DbResult, DbRow, DbSqlFlavor, DbStatement,
    DbTransactionOptions, DbTransactionStep, DbTransactionStepResult, DbValue,
};
use bcs_db_local::LocalSqliteDbPlugin;
use bcs_edge_permission_store::DbBotPolicyStore;
use bcs_service_api::port::repo::bot_policy::BotPolicyRepoPort;
use bcs_service_api::types::bot_policy::{PolicyChange, PolicyWrite, POLICY_BATCH};
use bcs_test_support::contract::repo::bot_policy_repo_port_contract_tests;

const ENV: &str = "policy-env";

struct Fixture {
    db: Arc<LocalSqliteDbPlugin>,
    store: DbBotPolicyStore,
}

async fn fixture() -> Fixture {
    let db = Arc::new(LocalSqliteDbPlugin::new().expect("local sqlite"));
    bcs_db_migrations::run_sqlite_migrations(db.as_ref())
        .await
        .expect("migrations");
    let store = DbBotPolicyStore::new(db.clone(), DbSqlFlavor::Sqlite, ENV.into());
    Fixture { db, store }
}

impl Fixture {
    async fn seed_bot(&self, id: &str, visibility: &str) {
        self.db
            .execute(DbStatement::with_params(
                "INSERT INTO bcs_bots(bot_uuid,env,name,visibility) VALUES(?,?,?,?)",
                vec![
                    DbValue::from(id),
                    DbValue::from(ENV),
                    DbValue::from(id),
                    DbValue::from(visibility),
                ],
            ))
            .await
            .expect("seed bot");
    }

    async fn policy_rows(&self, id: &str) -> Vec<DbRow> {
        self.db
            .query(DbStatement::with_params(
                "SELECT id, rules_template, revision, digest, status, updated_by \
                 FROM permission_profiles WHERE env=? AND bot_id=? AND name='bot_policy'",
                vec![DbValue::from(ENV), DbValue::from(id)],
            ))
            .await
            .expect("policy rows")
    }

    async fn insert_raw_policy(&self, id: &str, raw: &str) {
        self.db
            .execute(DbStatement::with_params(
                "INSERT INTO permission_profiles \
                 (bot_id,env,name,is_default,status,rules_template,revision,digest,\
                  created_by,updated_by) \
                 VALUES(?,?,'bot_policy',0,'active',?,7,'digest','system','alice')",
                vec![
                    DbValue::from(id),
                    DbValue::from(ENV),
                    DbValue::from(raw),
                ],
            ))
            .await
            .expect("insert raw policy");
    }
}

#[tokio::test]
async fn bot_policy_repo_port_contract_sqlite() {
    let fixture = fixture().await;
    fixture.seed_bot("contract-bot", "protected").await;
    bot_policy_repo_port_contract_tests(&fixture.store, "contract-bot").await;
}

#[tokio::test]
async fn public_is_only_an_initializer() {
    use bcs_service_api::port::repo::bot_policy::BotPolicyRepoPort;
    use bcs_service_api::types::bot_policy::*;
    let db = Arc::new(LocalSqliteDbPlugin::new().unwrap());
    bcs_db_migrations::run_sqlite_migrations(db.as_ref())
        .await
        .unwrap();
    db.execute(DbStatement::new(
        "INSERT INTO bcs_bots(bot_uuid,env,name,visibility) \
         VALUES('b','dev','B','public'),('c','dev','C','public')",
    ))
    .await
    .unwrap();
    let repo = DbBotPolicyStore::new(db.clone(), DbSqlFlavor::Sqlite, "dev".into());
    assert!(repo.facts(&["b".into()]).await.unwrap().is_empty());
    assert_eq!(repo.ensure("b").await.unwrap(), PolicyWrite::Saved(true));
    for id in ["b", "c"] {
        let c = PolicyChange {
            id: id.into(),
            actor: "alice".into(),
            value: false,
        };
        assert_eq!(repo.save(&c).await.unwrap(), PolicyWrite::Saved(false));
        assert_eq!(repo.ensure(id).await.unwrap(), PolicyWrite::Saved(false));
    }
    assert_eq!(
        db.query(DbStatement::new(
            "SELECT id FROM permission_profiles WHERE name='bot_policy'"
        ))
        .await
        .unwrap()
        .len(),
        2
    );
}

#[tokio::test]
async fn facts_only_returns_live_entity_bots_in_the_bound_env() {
    let fixture = fixture().await;
    fixture.seed_bot("live", "public").await;
    fixture.seed_bot("protected", "protected").await;
    fixture
        .db
        .execute(DbStatement::with_params(
            "INSERT INTO bcs_bots(bot_uuid,env,name,visibility,actor_kind) \
             VALUES('human',?, 'H', 'public', 'human')",
            vec![DbValue::from(ENV)],
        ))
        .await
        .unwrap();
    fixture
        .db
        .execute(DbStatement::with_params(
            "INSERT INTO bcs_bots(bot_uuid,env,name,visibility,is_deleted) \
             VALUES('gone',?, 'G', 'public', 1)",
            vec![DbValue::from(ENV)],
        ))
        .await
        .unwrap();
    fixture
        .db
        .execute(DbStatement::new(
            "INSERT INTO bcs_bots(bot_uuid,env,name,visibility) \
             VALUES('live','other-env','L','public')",
        ))
        .await
        .unwrap();
    assert_eq!(fixture.store.ensure("live").await.unwrap(), PolicyWrite::Saved(true));
    assert_eq!(
        fixture.store.ensure("protected").await.unwrap(),
        PolicyWrite::Saved(false)
    );
    let facts = fixture
        .store
        .facts(&["human".into(), "gone".into(), "live".into(), "protected".into()])
        .await
        .unwrap();
    assert_eq!(
        facts,
        vec![
            bcs_service_api::types::bot_policy::BotPolicyFact {
                id: "live".into(),
                granted: true
            },
            bcs_service_api::types::bot_policy::BotPolicyFact {
                id: "protected".into(),
                granted: false
            },
        ]
    );
}

#[tokio::test]
async fn ensure_missing_bot_is_missing_and_writes_nothing() {
    let fixture = fixture().await;
    assert_eq!(
        fixture.store.ensure("nope").await.unwrap(),
        PolicyWrite::Missing
    );
    assert!(fixture.policy_rows("nope").await.is_empty());
}

#[tokio::test]
async fn ensure_uses_exact_visibility_once_and_never_recomputes() {
    let fixture = fixture().await;
    fixture.seed_bot("pub", "public").await;
    fixture.seed_bot("prot", "protected").await;
    // Exact match only: a differently-cased visibility is not public.
    fixture.seed_bot("caps", "Public").await;

    assert_eq!(fixture.store.ensure("pub").await.unwrap(), PolicyWrite::Saved(true));
    assert_eq!(fixture.store.ensure("prot").await.unwrap(), PolicyWrite::Saved(false));
    assert_eq!(fixture.store.ensure("caps").await.unwrap(), PolicyWrite::Saved(false));

    let before = fixture.policy_rows("pub").await;
    // A later visibility change is not a policy recomputation.
    fixture
        .db
        .execute(DbStatement::with_params(
            "UPDATE bcs_bots SET visibility='protected' WHERE bot_uuid='pub' AND env=?",
            vec![DbValue::from(ENV)],
        ))
        .await
        .unwrap();
    assert_eq!(fixture.store.ensure("pub").await.unwrap(), PolicyWrite::Saved(true));
    assert_eq!(before, fixture.policy_rows("pub").await);
}

#[tokio::test]
async fn save_before_first_get_keeps_explicit_false() {
    let fixture = fixture().await;
    fixture.seed_bot("patch-first", "public").await;
    let change = PolicyChange {
        id: "patch-first".into(),
        actor: "owner@example".into(),
        value: false,
    };
    assert_eq!(
        fixture.store.save(&change).await.unwrap(),
        PolicyWrite::Saved(false)
    );
    assert_eq!(
        fixture.store.ensure("patch-first").await.unwrap(),
        PolicyWrite::Saved(false)
    );
    let rows = fixture.policy_rows("patch-first").await;
    assert_eq!(rows.len(), 1);
    assert_eq!(
        rows[0].get_string("updated_by").unwrap().as_deref(),
        Some("owner@example")
    );
    assert_eq!(
        rows[0].get_string("rules_template").unwrap().as_deref(),
        Some("{\"allow_public_workflow_usage\":false}")
    );
}

#[tokio::test]
async fn save_preserves_unknown_keys_and_never_reseeds() {
    let fixture = fixture().await;
    fixture.seed_bot("keys", "protected").await;
    fixture
        .insert_raw_policy("keys", "{\"future_key\":42}")
        .await;
    let change = PolicyChange {
        id: "keys".into(),
        actor: "alice".into(),
        value: true,
    };
    assert_eq!(fixture.store.save(&change).await.unwrap(), PolicyWrite::Saved(true));
    let rows = fixture.policy_rows("keys").await;
    assert_eq!(
        rows[0].get_string("rules_template").unwrap().as_deref(),
        Some("{\"allow_public_workflow_usage\":true,\"future_key\":42}")
    );
    // A same-value save does not bump the revision.
    let revision = rows[0].get_i64("revision").unwrap();
    assert_eq!(fixture.store.save(&change).await.unwrap(), PolicyWrite::Saved(true));
    assert_eq!(
        fixture.policy_rows("keys").await[0].get_i64("revision").unwrap(),
        revision
    );
}

#[tokio::test]
async fn corrupt_and_duplicate_keys_fail_every_read_and_write_without_mutation() {
    let fixture = fixture().await;
    fixture.seed_bot("dup", "public").await;
    let raw = "{\"allow_public_workflow_usage\":true,\"allow_public_workflow_usage\":false}";
    fixture.insert_raw_policy("dup", raw).await;
    let before = fixture.policy_rows("dup").await;

    assert!(fixture.store.facts(&["dup".into()]).await.is_err());
    assert!(fixture.store.ensure("dup").await.is_err());
    assert!(
        fixture
            .store
            .save(&PolicyChange {
                id: "dup".into(),
                actor: "alice".into(),
                value: false,
            })
            .await
            .is_err()
    );
    assert_eq!(before, fixture.policy_rows("dup").await);
}

#[tokio::test]
async fn escape_aliased_duplicate_keys_are_rejected() {
    let fixture = fixture().await;
    fixture.seed_bot("escaped", "public").await;
    // `_` decodes to `_`, so both keys are the same field.
    let raw = "{\"allow_public_workflow_usage\":true,\"allow_public_workflow\\u005fusage\":false}";
    assert!(bcs_service_api::types::bot_policy::policy_value(Some(raw)).is_err());
    fixture.insert_raw_policy("escaped", raw).await;
    assert!(fixture.store.facts(&["escaped".into()]).await.is_err());
    assert!(fixture.store.ensure("escaped").await.is_err());
}

#[tokio::test]
async fn tombstone_policy_with_a_live_bot_is_an_integrity_error() {
    let fixture = fixture().await;
    fixture.seed_bot("tomb", "public").await;
    fixture
        .db
        .execute(DbStatement::with_params(
            "INSERT INTO permission_profiles \
             (bot_id,env,name,is_default,status,rules_template,revision,digest,\
              created_by,updated_by) \
             VALUES(?,'policy-env','bot_policy',0,'deleted','{}',3,'d','system','system')",
            vec![DbValue::from("tomb")],
        ))
        .await
        .unwrap();
    assert!(fixture.store.ensure("tomb").await.is_err());
    assert!(
        fixture
            .store
            .save(&PolicyChange {
                id: "tomb".into(),
                actor: "alice".into(),
                value: true,
            })
            .await
            .is_err()
    );
    assert_eq!(fixture.policy_rows("tomb").await.len(), 1);
}

#[tokio::test]
async fn active_and_deleted_policy_siblings_fail_every_read_and_write() {
    let fixture = fixture().await;
    fixture.seed_bot("sibling", "public").await;
    fixture
        .insert_raw_policy("sibling", "{\"allow_public_workflow_usage\":true}")
        .await;
    fixture
        .db
        .execute(DbStatement::with_params(
            "INSERT INTO permission_profiles \
             (bot_id,env,name,is_default,status,rules_template,revision,digest,\
              created_by,updated_by) \
             VALUES(?,'policy-env','bot_policy',0,'deleted','{}',9,'d','system','system')",
            vec![DbValue::from("sibling")],
        ))
        .await
        .unwrap();
    // Facts and the Owner reads/writes never pick the active row silently.
    assert!(fixture.store.facts(&["sibling".into()]).await.is_err());
    assert!(fixture.store.ensure("sibling").await.is_err());
    assert!(
        fixture
            .store
            .save(&PolicyChange {
                id: "sibling".into(),
                actor: "alice".into(),
                value: false,
            })
            .await
            .is_err()
    );
    // Nothing was rewritten or duplicated.
    assert_eq!(fixture.policy_rows("sibling").await.len(), 2);
}

#[tokio::test]
async fn tombstone_only_policy_fails_facts_not_as_a_denial() {
    let fixture = fixture().await;
    fixture.seed_bot("tomb-only", "public").await;
    fixture
        .db
        .execute(DbStatement::with_params(
            "INSERT INTO permission_profiles \
             (bot_id,env,name,is_default,status,rules_template,revision,digest,\
              created_by,updated_by) \
             VALUES(?,'policy-env','bot_policy',0,'deleted','{}',3,'d','system','system')",
            vec![DbValue::from("tomb-only")],
        ))
        .await
        .unwrap();
    // A blocking list is a denial; this is corrupt history and must be a
    // service error, matching ensure/save.
    let error = fixture
        .store
        .facts(&["tomb-only".into()])
        .await
        .expect_err("a tombstone behind a live Bot is an integrity error");
    assert!(
        matches!(error, bcs_service_api::ServiceError::InternalError(_)),
        "{error:?}"
    );
}

#[tokio::test]
async fn duplicate_policy_rows_are_rejected() {
    let fixture = fixture().await;
    fixture.seed_bot("two", "public").await;
    // Model a broken unique index: two active policy rows for one Bot.
    fixture
        .db
        .execute(DbStatement::new(
            "DROP INDEX uk_profile_bot_env_default",
        ))
        .await
        .unwrap();
    for rev in [2_i64, 3_i64] {
        fixture
            .db
            .execute(DbStatement::with_params(
                "INSERT INTO permission_profiles \
                 (bot_id,env,name,is_default,status,rules_template,revision,digest,\
                  created_by,updated_by) \
                 VALUES(?,'policy-env','bot_policy',0,'active','{}',?, 'd','system','system')",
                vec![DbValue::from("two"), DbValue::from(rev)],
            ))
            .await
            .unwrap();
    }
    assert!(fixture.store.ensure("two").await.is_err());
    assert!(fixture.store.facts(&["two".into()]).await.is_err());
}

#[tokio::test]
async fn facts_rejects_an_oversized_batch() {
    let fixture = fixture().await;
    let ids: Vec<String> = (0..=POLICY_BATCH).map(|i| format!("bot-{i}")).collect();
    assert!(fixture.store.facts(&ids).await.is_err());
}

#[tokio::test]
async fn concurrent_first_get_initializes_once() {
    let fixture = fixture().await;
    fixture.seed_bot("race", "public").await;
    let store = Arc::new(DbBotPolicyStore::new(
        fixture.db.clone(),
        DbSqlFlavor::Sqlite,
        ENV.into(),
    ));
    let mut tasks = tokio::task::JoinSet::new();
    for _ in 0..8 {
        let store = store.clone();
        tasks.spawn(async move { store.ensure("race").await });
    }
    while let Some(result) = tasks.join_next().await {
        assert_eq!(result.unwrap().unwrap(), PolicyWrite::Saved(true));
    }
    assert_eq!(fixture.policy_rows("race").await.len(), 1);
}

#[tokio::test]
async fn first_get_and_patch_converge_on_one_row() {
    let fixture = fixture().await;
    fixture.seed_bot("mixed", "public").await;
    let store = Arc::new(DbBotPolicyStore::new(
        fixture.db.clone(),
        DbSqlFlavor::Sqlite,
        ENV.into(),
    ));
    let ensure = {
        let store = store.clone();
        tokio::spawn(async move { store.ensure("mixed").await })
    };
    let patch = {
        let store = store.clone();
        tokio::spawn(async move {
            store
                .save(&PolicyChange {
                    id: "mixed".into(),
                    actor: "alice".into(),
                    value: false,
                })
                .await
        })
    };
    // Whichever order wins, the explicit PATCH value is the final one and the
    // initializer never overwrites it.
    assert!(matches!(
        ensure.await.unwrap().unwrap(),
        PolicyWrite::Saved(true) | PolicyWrite::Saved(false)
    ));
    assert_eq!(patch.await.unwrap().unwrap(), PolicyWrite::Saved(false));
    let rows = fixture.policy_rows("mixed").await;
    assert_eq!(rows.len(), 1);
    assert_eq!(
        rows[0].get_string("rules_template").unwrap().as_deref(),
        Some("{\"allow_public_workflow_usage\":false}")
    );
}

/// Delegating plugin that rewrites the policy row once, right after the
/// store's narrow pre-read but before its guard transaction starts.
struct RacingDb {
    inner: Arc<LocalSqliteDbPlugin>,
    mutation: DbStatement,
    fired: AtomicBool,
}

#[async_trait]
impl DbPlugin for RacingDb {
    async fn query(&self, statement: DbStatement) -> DbResult<Vec<DbRow>> {
        self.inner.query(statement).await
    }

    async fn execute(&self, statement: DbStatement) -> DbResult<DbExecuteResult> {
        self.inner.execute(statement).await
    }

    async fn execute_batch(
        &self,
        statements: Vec<DbStatement>,
    ) -> DbResult<Vec<DbExecuteResult>> {
        self.inner.execute_batch(statements).await
    }

    async fn transaction(
        &self,
        steps: Vec<DbTransactionStep>,
    ) -> DbResult<Vec<DbTransactionStepResult>> {
        if !self.fired.swap(true, Ordering::SeqCst) {
            self.inner.execute(self.mutation.clone()).await?;
        }
        self.inner.transaction(steps).await
    }

    async fn transaction_with_options(
        &self,
        steps: Vec<DbTransactionStep>,
        options: DbTransactionOptions,
    ) -> DbResult<Vec<DbTransactionStepResult>> {
        self.inner.transaction_with_options(steps, options).await
    }

    async fn health_check(&self) -> DbResult<DbHealth> {
        self.inner.health_check().await
    }
}

#[tokio::test]
async fn backfill_reclassifies_a_page_when_an_owner_closes_a_missing_policy_first() {
    let fixture = fixture().await;
    fixture.seed_bot("raced", "public").await;
    fixture.seed_bot("other", "public").await;
    let racing = Arc::new(RacingDb {
        inner: fixture.db.clone(),
        mutation: DbStatement::new(
            "INSERT INTO permission_profiles (bot_id,env,name,is_default,status,rules_template,revision,digest,created_by) \
             VALUES ('raced','policy-env','bot_policy',0,'active','{\"allow_public_workflow_usage\":false}',1,'d','owner')",
        ),
        fired: AtomicBool::new(false),
    });
    let store = DbBotPolicyStore::sqlite(racing, ENV.into());
    let page = store.backfill_page(0, true).await.unwrap();
    assert_eq!((page.scanned, page.missing, page.inserted, page.invalid), (2, 2, 1, 0));
    assert_eq!(fixture.store.ensure("raced").await.unwrap(), PolicyWrite::Saved(false));
    assert_eq!(fixture.store.ensure("other").await.unwrap(), PolicyWrite::Saved(true));
    assert_eq!(store.backfill_page(0, false).await.unwrap().missing, 0);
}

#[tokio::test]
async fn stale_epoch_fences_first_patch_and_retries_but_not_ordinary_edits() {
    let fixture = fixture().await;
    fixture.seed_bot("raced", "protected").await;
    let change = PolicyChange { id: "raced".into(), actor: "alice".into(), value: true };
    let new_instance = DbStatement::new(
        "INSERT INTO bot_authority_changes \
         (env,bot_id,mutation_id,sequence,action,actor_kind,actor_id,subject_id) \
         VALUES('policy-env','raced','restore',0,'initialize','provider','provider_p','human_bob')",
    );
    let racing = Arc::new(RacingDb {
        inner: fixture.db.clone(), mutation: new_instance, fired: AtomicBool::new(false),
    });
    let store = DbBotPolicyStore::sqlite(racing, ENV.into());
    // The registration changes after the original pre-read. Refreshing the
    // epoch instead of reusing it on the one allowed retry would insert true.
    assert_eq!(store.save(&change).await.unwrap(), PolicyWrite::Conflict);
    assert!(fixture.policy_rows("raced").await.is_empty());
    let epoch = store.registration_epoch("raced").await.unwrap();
    assert_eq!(store.ensure_at("raced", epoch).await.unwrap(), PolicyWrite::Saved(false));
    fixture.db.execute(DbStatement::new(
        "INSERT INTO bot_authority_changes \
         (env,bot_id,mutation_id,sequence,action,actor_kind,actor_id,subject_id) \
         VALUES('policy-env','raced','transfer',0,'transfer_decide','human','human_bob','human_bob')",
    )).await.unwrap();
    assert_eq!(store.save_at(&change, epoch).await.unwrap(), PolicyWrite::Saved(true));
}

#[tokio::test]
async fn ensure_reports_a_concurrent_policy_change_as_conflict() {
    let fixture = fixture().await;
    fixture.seed_bot("raced", "public").await;
    assert_eq!(fixture.store.ensure("raced").await.unwrap(), PolicyWrite::Saved(true));
    let racing = Arc::new(RacingDb {
        inner: fixture.db.clone(),
        mutation: DbStatement::new(
            "UPDATE permission_profiles \
             SET rules_template='{\"allow_public_workflow_usage\":false}', revision=revision+1 \
             WHERE env='policy-env' AND bot_id='raced' AND name='bot_policy'",
        ),
        fired: AtomicBool::new(false),
    });
    let store = DbBotPolicyStore::new(racing, DbSqlFlavor::Sqlite, ENV.into());
    assert_eq!(
        store.ensure("raced").await.unwrap(),
        PolicyWrite::Conflict,
        "a pre-read that the in-lock guard can no longer confirm is a conflict, not a 500"
    );
    // The failing ensure never touched the concurrent value.
    assert_eq!(fixture.store.ensure("raced").await.unwrap(), PolicyWrite::Saved(false));
}

/// Delegating plugin counting statement boundaries for one backfill page.
struct CountingDb {
    inner: Arc<dyn DbPlugin>,
    queries: AtomicUsize,
    transactions: AtomicUsize,
}

impl CountingDb {
    fn new(inner: Arc<dyn DbPlugin>) -> Self {
        Self {
            inner,
            queries: AtomicUsize::new(0),
            transactions: AtomicUsize::new(0),
        }
    }

    fn reset(&self) {
        self.queries.store(0, Ordering::SeqCst);
        self.transactions.store(0, Ordering::SeqCst);
    }
}

#[async_trait]
impl DbPlugin for CountingDb {
    async fn query(&self, statement: DbStatement) -> DbResult<Vec<DbRow>> {
        self.queries.fetch_add(1, Ordering::SeqCst);
        self.inner.query(statement).await
    }

    async fn execute(&self, statement: DbStatement) -> DbResult<DbExecuteResult> {
        self.inner.execute(statement).await
    }

    async fn execute_batch(
        &self,
        statements: Vec<DbStatement>,
    ) -> DbResult<Vec<DbExecuteResult>> {
        self.inner.execute_batch(statements).await
    }

    async fn transaction(
        &self,
        steps: Vec<DbTransactionStep>,
    ) -> DbResult<Vec<DbTransactionStepResult>> {
        self.transactions.fetch_add(1, Ordering::SeqCst);
        self.inner.transaction(steps).await
    }

    async fn transaction_with_options(
        &self,
        steps: Vec<DbTransactionStep>,
        options: DbTransactionOptions,
    ) -> DbResult<Vec<DbTransactionStepResult>> {
        self.transactions.fetch_add(1, Ordering::SeqCst);
        self.inner.transaction_with_options(steps, options).await
    }

    async fn health_check(&self) -> DbResult<DbHealth> {
        self.inner.health_check().await
    }
}

#[tokio::test]
async fn backfill_page_uses_one_scan_one_batch_read_and_one_transaction() {
    let fixture = fixture().await;
    for index in 0..101 {
        fixture
            .seed_bot(&format!("page-{index:03}"), "protected")
            .await;
    }
    fixture
        .insert_raw_policy("page-000", "{\"allow_public_workflow_usage\":false}")
        .await;
    let counting = Arc::new(CountingDb::new(fixture.db.clone()));
    let store = DbBotPolicyStore::new(counting.clone(), DbSqlFlavor::Sqlite, ENV.into());

    counting.reset();
    let first = store.backfill_page(0, true).await.unwrap();
    assert_eq!((first.scanned, first.missing, first.inserted), (100, 99, 99));
    assert_eq!(counting.queries.load(Ordering::SeqCst), 2);
    assert_eq!(counting.transactions.load(Ordering::SeqCst), 1);

    let next = first.next_id.expect("full page has a cursor");
    counting.reset();
    let second = store.backfill_page(next, true).await.unwrap();
    assert_eq!((second.scanned, second.missing, second.inserted), (1, 1, 1));
    assert_eq!(counting.queries.load(Ordering::SeqCst), 2);
    assert_eq!(counting.transactions.load(Ordering::SeqCst), 1);

    counting.reset();
    let end = store.backfill_page(next + 1, false).await.unwrap();
    assert_eq!(end, Default::default());
    assert_eq!(counting.queries.load(Ordering::SeqCst), 1);
    assert_eq!(counting.transactions.load(Ordering::SeqCst), 0);
}

#[tokio::test]
async fn initialize_missing_is_idempotent_across_pages() {
    let fixture = fixture().await;
    // Empty database: nothing to do, no error.
    fixture.store.initialize_missing().await.unwrap();

    for index in 0..101 {
        fixture
            .seed_bot(&format!("init-{index:03}"), "public")
            .await;
    }
    fixture
        .insert_raw_policy("init-000", "{\"allow_public_workflow_usage\":false}")
        .await;
    // Simulate a previous interrupted run: fill only the first page.
    let first = fixture.store.backfill_page(0, true).await.unwrap();
    assert_eq!(first.inserted, 99);
    let policies = fixture.policy_rows("init-099").await.len()
        + fixture.policy_rows("init-000").await.len();
    assert_eq!(policies, 2);

    fixture.store.initialize_missing().await.unwrap();
    assert_eq!(fixture.policy_rows("init-000").await.len(), 1);
    assert_eq!(
        fixture
            .policy_rows("init-000")
            .await[0]
            .get_string("rules_template")
            .unwrap()
            .as_deref(),
        Some("{\"allow_public_workflow_usage\":false}")
    );
    assert_eq!(
        fixture
            .policy_rows("init-100")
            .await[0]
            .get_string("rules_template")
            .unwrap()
            .as_deref(),
        Some("{\"allow_public_workflow_usage\":true}")
    );
    // Repeat is a no-op.
    fixture.store.initialize_missing().await.unwrap();
}

#[tokio::test]
async fn initialize_missing_blocks_startup_on_invalid_records() {
    let fixture = fixture().await;
    fixture.seed_bot("startup-bad", "public").await;
    fixture
        .insert_raw_policy("startup-bad", "{\"allow_public_workflow_usage\":\"yes\"}")
        .await;
    assert!(fixture.store.initialize_missing().await.is_err());
    // The invalid row was not rewritten or duplicated.
    assert_eq!(fixture.policy_rows("startup-bad").await.len(), 1);
}

#[tokio::test]
async fn a_bot_policy_row_with_the_default_flag_is_malformed() {
    let fixture = fixture().await;
    fixture.seed_bot("wrong-flag", "public").await;
    fixture
        .db
        .execute(DbStatement::with_params(
            "INSERT INTO permission_profiles \
             (bot_id,env,name,is_default,status,rules_template,revision,digest,\
              created_by,updated_by) \
             VALUES(?,'policy-env','bot_policy',1,'active',\
                    '{\"allow_public_workflow_usage\":true}',1,'d','system','system')",
            vec![DbValue::from("wrong-flag")],
        ))
        .await
        .unwrap();
    assert!(fixture.store.facts(&["wrong-flag".into()]).await.is_err());
    assert!(fixture.store.ensure("wrong-flag").await.is_err());
    assert!(
        fixture
            .store
            .save(&PolicyChange {
                id: "wrong-flag".into(),
                actor: "alice".into(),
                value: false,
            })
            .await
            .is_err()
    );
}

#[tokio::test]
async fn an_empty_policy_object_reads_false_and_patch_adds_the_key() {
    let fixture = fixture().await;
    fixture.seed_bot("empty", "public").await;
    fixture.insert_raw_policy("empty", "{}").await;
    assert_eq!(
        fixture.store.ensure("empty").await.unwrap(),
        PolicyWrite::Saved(false)
    );
    assert_eq!(
        fixture
            .store
            .save(&PolicyChange {
                id: "empty".into(),
                actor: "alice".into(),
                value: true,
            })
            .await
            .unwrap(),
        PolicyWrite::Saved(true)
    );
    assert_eq!(
        fixture.policy_rows("empty").await[0]
            .get_string("rules_template")
            .unwrap()
            .as_deref(),
        Some("{\"allow_public_workflow_usage\":true}")
    );
}
