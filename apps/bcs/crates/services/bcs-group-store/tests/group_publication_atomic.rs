//! Group switch invariants on memory and real SQLite stores.
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::Arc;

use async_trait::async_trait;
use bcs_db_api::{
    DbExecuteResult, DbHealth, DbPlugin, DbResult, DbRow, DbStatement, DbTransactionStep,
    DbTransactionStepResult, DbValue, db_get_column,
};
use bcs_db_local::LocalSqliteDbPlugin;
use bcs_group_store::{GroupRepoPort, MemoryGroupRepo, MySqlGroupStore};
use bcs_service_api::port::repo::{CommitGroupEventfulMutation, GroupEventfulMutation};
use bcs_service_api::types::GroupPublicationSnapshot;
use bcs_service_api::{
    Group, GroupKind, GroupMutableFieldsPatch, GroupStrategy, ServiceError,
};

const ENV: &str = "publish-test";

async fn sqlite_store(db: Arc<dyn DbPlugin>) -> MySqlGroupStore {
    MySqlGroupStore::sqlite(db, ENV.to_string())
}

async fn snapshot(repo: &dyn GroupRepoPort, id: &str) -> GroupPublicationSnapshot {
    repo.read_publication_snapshot(id)
        .await
        .unwrap()
        .expect("authoritative Group row exists")
}

fn legacy_group(id: &str, strategy: GroupStrategy, visibility: &str) -> Group {
    let mut group = Group::new(id, "driver", Vec::new());
    group.group_strategy = strategy;
    group.visibility = visibility.to_string();
    group
}

fn enable_switch_patch(value: bool) -> GroupMutableFieldsPatch {
    GroupMutableFieldsPatch { support_a2a: Some(value), ..Default::default() }
}

async fn new_group_defaults_to_false_and_explicit_true_requires_public_normal(repo: &dyn GroupRepoPort) {
    // A new public normal group created with the field omitted stays false
    let public_group = legacy_group("pub-default", GroupStrategy::Chat, "public");
    repo.upsert(public_group.clone()).await.unwrap();
    let stored = repo.try_get("pub-default").await.unwrap().unwrap();
    assert!(!stored.support_a2a, "omitted creation defaults the switch to false");
    let initial = snapshot(repo, "pub-default").await;
    assert!(!initial.support_a2a);
    assert_eq!(initial.visibility, "public");

    // DM + true: the whole write is rejected; no Group row.
    let mut dm = legacy_group("dm-1", GroupStrategy::Chat, "public");
    dm.group_kind = GroupKind::Dm;
    dm.dm_pair_key = Some("a|b".into());
    dm.support_a2a = true;
    let rejected = repo.upsert(dm).await.unwrap_err();
    assert!(
        matches!(rejected, ServiceError::InvalidOperation { .. }),
        "DM + true rejected: {rejected}"
    );
    assert!(repo.try_get("dm-1").await.unwrap().is_none());
    assert!(
        repo.read_publication_snapshot("dm-1").await.unwrap().is_none(),
        "a rejected creation has no publishable snapshot"
    );

    // Private normal + true upsert: rejected the same way.
    let mut private_group = legacy_group("priv-true", GroupStrategy::Chat, "private");
    private_group.support_a2a = true;
    let rejected = repo.upsert(private_group).await.unwrap_err();
    assert!(
        matches!(rejected, ServiceError::InvalidOperation { .. }),
        "private + true rejected: {rejected}"
    );
    assert!(repo.try_get("priv-true").await.unwrap().is_none());
    assert!(repo.read_publication_snapshot("priv-true").await.unwrap().is_none());

    // PATCH true alone on a private group is rejected without weakening the
    // stored row.
    let private_group = legacy_group("priv-1", GroupStrategy::Chat, "private");
    repo.upsert(private_group).await.unwrap();
    let rejected = repo.patch_mutable_fields("priv-1", enable_switch_patch(true)).await.unwrap_err();
    assert!(matches!(rejected, ServiceError::InvalidOperation { .. }), "{rejected}");
    let stored = repo.try_get("priv-1").await.unwrap().unwrap();
    assert_eq!(stored.visibility, "private");
    assert!(!stored.support_a2a);

    // The versioned eventful route rejects private + true identically.
    let rejected = repo
        .commit_eventful_mutation(CommitGroupEventfulMutation {
            group_id: "priv-1".into(),
            expected_version: stored.version,
            mutated_at_ms: 1,
            mutation: GroupEventfulMutation::PatchMutableFields(enable_switch_patch(true)),
            event: None,
        })
        .await
        .unwrap_err();
    assert!(matches!(rejected, ServiceError::InvalidOperation { .. }), "{rejected}");
    let current = repo.try_get("priv-1").await.unwrap().unwrap();
    assert!(!current.support_a2a);
}

async fn omitted_patch_preserves_switch_and_private_flip_clears_with_withdraw(repo: &dyn GroupRepoPort) {
    let group = legacy_group("flip-1", GroupStrategy::ManagerWorker, "public");
    repo.upsert(group.clone()).await.unwrap();

    repo.patch_mutable_fields("flip-1", enable_switch_patch(true)).await.unwrap();
    assert!(repo.try_get("flip-1").await.unwrap().unwrap().support_a2a);

    // Omitting the field in a PATCH keeps the switch.
    repo.patch_mutable_fields(
        "flip-1",
        GroupMutableFieldsPatch { label: Some("renamed".into()), ..Default::default() },
    )
    .await
    .unwrap();
    assert!(repo.try_get("flip-1").await.unwrap().unwrap().support_a2a);

    // public -> private in one PATCH clears the switch atomically.
    repo.patch_mutable_fields(
        "flip-1",
        GroupMutableFieldsPatch { visibility: Some("private".into()), ..Default::default() },
    )
    .await
    .unwrap();
    let cleared = repo.try_get("flip-1").await.unwrap().unwrap();
    assert_eq!(cleared.visibility, "private");
    assert!(!cleared.support_a2a);

    // Becoming public again does not auto-restore the switch.
    repo.patch_mutable_fields(
        "flip-1",
        GroupMutableFieldsPatch { visibility: Some("public".into()), ..Default::default() },
    )
    .await
    .unwrap();
    let reopened = repo.try_get("flip-1").await.unwrap().unwrap();
    assert_eq!(reopened.visibility, "public");
    assert!(!reopened.support_a2a);

    // The legacy visibility PUT clears the switch too, not only the PATCH.
    repo.patch_mutable_fields("flip-1", enable_switch_patch(true)).await.unwrap();
    assert!(repo.try_get("flip-1").await.unwrap().unwrap().support_a2a);
    repo.update_visibility("flip-1", "private").await.unwrap();
    let hidden = repo.try_get("flip-1").await.unwrap().unwrap();
    assert_eq!(hidden.visibility, "private");
    assert!(!hidden.support_a2a, "legacy PUT visibility must clear the switch");
}

async fn sqlite_fixture() -> (Arc<LocalSqliteDbPlugin>, MySqlGroupStore) {
    let db = Arc::new(LocalSqliteDbPlugin::new().unwrap());
    bcs_db_migrations::run_sqlite_migrations(db.as_ref()).await.unwrap();
    let store = sqlite_store(db.clone()).await;
    (db, store)
}

async fn combined_public_and_enable_patch_commits_as_one_write(repo: &dyn GroupRepoPort) {
    // Spec §3: private -> public and `support_a2a: true` MAY be carried in one
    // PATCH. The visibility write itself forces the committed row public, so
    // the enable needs no extra attestation — the tightened guard must not
    // over-reject this path.
    let group = legacy_group("combined-1", GroupStrategy::Chat, "private");
    repo.upsert(group).await.unwrap();

    repo.patch_mutable_fields(
        "combined-1",
        GroupMutableFieldsPatch {
            visibility: Some("public".into()),
            support_a2a: Some(true),
            ..Default::default()
        },
    )
    .await
    .unwrap();

    let snapshot = snapshot(repo, "combined-1").await;
    assert_eq!(snapshot.visibility, "public");
    assert!(snapshot.support_a2a);
}

#[tokio::test]
async fn memory_new_group_defaults_to_false_and_explicit_true_requires_public_normal() {
    let repo = Arc::new(MemoryGroupRepo::new());
    new_group_defaults_to_false_and_explicit_true_requires_public_normal(repo.as_ref()).await;
}

#[tokio::test]
async fn memory_omitted_patch_preserves_switch_and_private_flip_clears_with_withdraw() {
    let repo = Arc::new(MemoryGroupRepo::new());
    omitted_patch_preserves_switch_and_private_flip_clears_with_withdraw(repo.as_ref()).await;
}

#[tokio::test]
async fn sqlite_new_group_defaults_to_false_and_explicit_true_requires_public_normal() {
    let (_db, repo) = sqlite_fixture().await;
    new_group_defaults_to_false_and_explicit_true_requires_public_normal(&repo).await;
}

#[tokio::test]
async fn sqlite_omitted_patch_preserves_switch_and_private_flip_clears_with_withdraw() {
    let (_db, repo) = sqlite_fixture().await;
    omitted_patch_preserves_switch_and_private_flip_clears_with_withdraw(&repo).await;
}

#[tokio::test]
async fn memory_combined_public_and_enable_patch_commits_as_one_write() {
    let repo = Arc::new(MemoryGroupRepo::new());
    combined_public_and_enable_patch_commits_as_one_write(repo.as_ref()).await;
}

#[tokio::test]
async fn sqlite_combined_public_and_enable_patch_commits_as_one_write() {
    let (_db, repo) = sqlite_fixture().await;
    combined_public_and_enable_patch_commits_as_one_write(&repo).await;
}

#[tokio::test]
async fn legacy_upsert_preserves_the_switch_but_private_upsert_clears_it() {
    let (_db, repo) = sqlite_fixture().await;

    let group = legacy_group("keep-1", GroupStrategy::Chat, "public");
    repo.upsert(group.clone()).await.unwrap();
    repo.patch_mutable_fields("keep-1", enable_switch_patch(true)).await.unwrap();
    assert!(repo.try_get("keep-1").await.unwrap().unwrap().support_a2a);

    // A legacy caller rebuilds the Group from scratch (the switch defaults
    // to false, visibility still public): the stored switch survives.
    let mut legacy_rebuilt = legacy_group("keep-1", GroupStrategy::Chat, "public");
    legacy_rebuilt.label = Some("legacy rewrite".into());
    repo.upsert(legacy_rebuilt).await.unwrap();
    let preserved = repo.try_get("keep-1").await.unwrap().unwrap();
    assert!(preserved.support_a2a, "omitted upsert values preserve the stored switch");
    assert_eq!(preserved.label.as_deref(), Some("legacy rewrite"));

    // The same minimally-built Group upserted with visibility=private is a
    // visibility change: the switch clears and the old value is not preserved.
    let mut legacy_private = legacy_group("keep-1", GroupStrategy::Chat, "private");
    legacy_private.label = Some("went private".into());
    repo.upsert(legacy_private).await.unwrap();
    let cleared = repo.try_get("keep-1").await.unwrap().unwrap();
    assert_eq!(cleared.visibility, "private");
    assert!(!cleared.support_a2a);

    // Upserting support_a2a=true together with private is rejected as one
    // write: the stored row keeps its cleared state.
    let mut contradiction = legacy_group("keep-1", GroupStrategy::Chat, "private");
    contradiction.support_a2a = true;
    let rejected = repo.upsert(contradiction).await.unwrap_err();
    assert!(
        matches!(rejected, ServiceError::InvalidOperation { .. }),
        "private + true rejected even on the upsert path: {rejected}"
    );
    let stored = repo.try_get("keep-1").await.unwrap().unwrap();
    assert!(!stored.support_a2a);
    assert_eq!(stored.visibility, "private");


}

#[tokio::test]
async fn redundant_visibility_enable_is_guarded_against_a_concurrent_private_put() {
    let db = Arc::new(InterleavingPrivatePut {
        inner: LocalSqliteDbPlugin::new().unwrap(),
        master_reads: AtomicUsize::new(0),
        armed: AtomicBool::new(true),
    });
    bcs_db_migrations::run_sqlite_migrations(db.as_ref()).await.unwrap();
    let store = sqlite_store(db.clone()).await;

    let group = legacy_group("race-1", GroupStrategy::Chat, "public");
    store.upsert(group).await.unwrap();

    // A PATCHes an enable that also carries the STORED (redundant) visibility.
    // The pre-read passes on the public row; B's legacy PUT — which does not
    // bump Group.version, exactly what the row guard exists for — commits
    // private in the read/write window. The enable must not land on the
    // now-private row.
    let rejected = store
        .patch_mutable_fields(
            "race-1",
            GroupMutableFieldsPatch {
                visibility: Some("public".into()),
                support_a2a: Some(true),
                ..Default::default()
            },
        )
        .await
        .expect_err("a stale enable attestation cannot survive concurrent hiding");
    assert!(
        matches!(rejected, ServiceError::InvalidOperation { .. })
            || matches!(rejected, ServiceError::Conflict(_)),
        "{rejected}"
    );

    let rows = db
        .inner
        .query(DbStatement::with_params(
            "SELECT visibility, support_a2a FROM bcs_groups WHERE env = ? AND group_id = ?",
            vec![DbValue::from(ENV), DbValue::from("race-1")],
        ))
        .await
        .unwrap();
    let visibility: String = db_get_column(&rows[0], "visibility").unwrap();
    let support: bool = db_get_column(&rows[0], "support_a2a").unwrap();
    assert_eq!(visibility, "private", "B keeps the group hidden");
    assert!(!support, "no private + true row may survive the race");
}

struct InterleavingPrivatePut {
    inner: LocalSqliteDbPlugin,
    master_reads: AtomicUsize,
    armed: AtomicBool,
}

#[async_trait]
impl DbPlugin for InterleavingPrivatePut {
    async fn query(&self, statement: DbStatement) -> DbResult<Vec<DbRow>> {
        let sql = statement.sql().to_string();
        let results = self.inner.query(statement).await?;
        if sql.contains("human_mention_notify_mode")
            && sql.contains("FROM bcs_groups WHERE group_id = ? AND env = ?")
        {
            let read = self.master_reads.fetch_add(1, Ordering::SeqCst);
            // A's first read is the existence probe; its second read is the
            // authoritative pre-read the enable decision is linearized on.
            if read == 1 && self.armed.swap(false, Ordering::SeqCst) {
                self.inner
                    .execute(DbStatement::with_params(
                        "UPDATE bcs_groups SET visibility = 'private', support_a2a = 0, \
                         gmt_modified = CURRENT_TIMESTAMP WHERE group_id = ? AND env = ?",
                        vec![DbValue::from("race-1"), DbValue::from(ENV)],
                    ))
                    .await
                    .expect("interleaved writer B commits");
            }
        }
        Ok(results)
    }
    async fn execute(&self, statement: DbStatement) -> DbResult<DbExecuteResult> {
        self.inner.execute(statement).await
    }
    async fn transaction(&self, steps: Vec<DbTransactionStep>) -> DbResult<Vec<DbTransactionStepResult>> {
        self.inner.transaction(steps).await
    }
    async fn health_check(&self) -> DbResult<DbHealth> {
        self.inner.health_check().await
    }
}
