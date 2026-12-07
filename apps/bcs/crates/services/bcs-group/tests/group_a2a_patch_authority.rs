//! GroupCore PATCH-authority scenarios for the A2A switch (spec §3).
//!
//! Store-level invariants live in `bcs-group-store`; these tests pin the
//! CORE contract: an explicit `support_a2a`/visibility PATCH is never
//! decided from a process cache — the authoritative re-read is the
//! linearization point of every no-op — and a stale writer cannot turn a
//! group that went private back on.

use std::sync::Arc;

use bcs_db_local::LocalSqliteDbPlugin;
use bcs_group::GroupCore;
use bcs_group_store::{GroupRepoPort, MySqlGroupStore};
use bcs_service_api::core::{GroupCoreService, GroupMutationCommand, GroupMutationKind};
use bcs_service_api::types::event::{EventActor, EventActorType};
use bcs_service_api::{Group, GroupMutableFieldsPatch, GroupStrategy, ServiceError};

fn switch_patch(on: bool) -> GroupMutableFieldsPatch {
    GroupMutableFieldsPatch { support_a2a: Some(on), ..Default::default() }
}

fn group(id: &str, visibility: &str) -> Group {
    let mut group = Group::new(id, "driver", Vec::new());
    group.visibility = visibility.to_string();
    group.group_strategy = GroupStrategy::ManagerWorker;
    group
}

async fn organize_switch(
    core: &GroupCore,
    id: &str,
    on: bool,
) -> Result<bcs_service_api::types::GroupMutationSnapshot, ServiceError> {
    core.mutate_with_snapshot(GroupMutationCommand {
        group_id: id.to_string(),
        actor: EventActor {
            actor_type: EventActorType::Human,
            id: "admin".into(),
            display_name: None,
        },
        correlation_id: None,
        trace_id: None,
        mutation: GroupMutationKind::PatchMutableFields(switch_patch(on)),
    })
    .await
}



#[tokio::test(flavor = "multi_thread")]
async fn a_stale_enabled_cache_cannot_re_enable_a_group_that_went_private() {
    let db = Arc::new(LocalSqliteDbPlugin::new().unwrap());
    bcs_db_migrations::run_sqlite_migrations(db.as_ref()).await.unwrap();
    let store = Arc::new(MySqlGroupStore::sqlite(db.clone(), "publish-test".into()));
    let core = GroupCore::with_repo(store.clone());
    core.upsert(group("authority", "public")).await.unwrap();
    let enabled = organize_switch(&core, "authority", true).await.unwrap();
    assert!(enabled.group.support_a2a);

    // Writer A holds the display cache's public/true view; writer B hides
    // the group through the legacy visibility PUT, which commits private in
    // the SQL directly and does not bump Group.version.
    let stale_view = core.try_get("authority").await.unwrap().unwrap();
    assert_eq!(stale_view.version, enabled.group.version);
    assert_eq!(stale_view.visibility, "public");
    bcs_db_api::DbPlugin::execute(
        db.as_ref(),
        bcs_db_api::DbStatement::with_params(
            "UPDATE bcs_groups SET visibility = 'private', support_a2a = 0 \
             WHERE env = 'publish-test' AND group_id = 'authority'",
            vec![],
        ),
    )
    .await
    .unwrap();

    // A PATCHes true again; the authoritative re-read sees the private/false
    // row (never the warm cache) and rejects without changing the row.
    let rejected = organize_switch(&core, "authority", true)
        .await
        .expect_err("stale writers must not re-enable a private group");
    assert!(
        matches!(rejected, ServiceError::InvalidOperation { .. })
            || matches!(rejected, ServiceError::Conflict(_)),
        "{rejected}"
    );
    // The authoritative row B committed stays private/false; the read goes
    // through the publication snapshot, never the warm display cache.
    let stored = store
        .read_publication_snapshot("authority")
        .await
        .unwrap()
        .expect("authoritative group row");
    assert_eq!(stored.visibility, "private");
    assert!(!stored.support_a2a);
}

#[tokio::test(flavor = "multi_thread")]
async fn repeated_closing_patches_return_the_same_version() {
    let db = Arc::new(LocalSqliteDbPlugin::new().unwrap());
    bcs_db_migrations::run_sqlite_migrations(db.as_ref()).await.unwrap();
    let store = Arc::new(MySqlGroupStore::sqlite(db.clone(), "publish-test".into()));
    let core = GroupCore::with_repo(store.clone());
    let other = GroupCore::with_repo(store.clone());
    core.upsert(group("receipts", "public")).await.unwrap();
    organize_switch(&core, "receipts", true).await.unwrap();

    // Two GroupCore instances PATCH false; the first withdraws (one revision),
    // the second is a decided no-op whose linearization point is its own
    // authoritative read: both return the current authoritative receipt.
    let first = organize_switch(&core, "receipts", false).await.unwrap();
    let second = organize_switch(&other, "receipts", false).await.unwrap();
    assert!(!first.group.support_a2a);
    assert!(!second.group.support_a2a);
    assert_eq!(first.group.version, second.group.version);
}

#[tokio::test]
async fn native_chat_detail_reflects_another_instances_enable_and_withdrawal() {
    use bcs_group::GroupManagement;
    use bcs_service_api::{GroupDetailCommand, GroupQueryService};
    use bcs_test_support::{NoopBotRegistryCoreService, NoopFriendCoreService};

    let db = Arc::new(LocalSqliteDbPlugin::new().unwrap());
    bcs_db_migrations::run_sqlite_migrations(db.as_ref()).await.unwrap();
    let store = || Arc::new(MySqlGroupStore::sqlite(db.clone(), "publish-test".into()));
    let writer = GroupCore::with_repo(store());
    let mut chat = group("chat", "public");
    chat.group_strategy = GroupStrategy::Chat;
    writer.upsert(chat).await.unwrap();

    for enabled in [true, false] {
        // Each reader has its own display cache, warm in the opposite state.
        let reader = Arc::new(GroupCore::with_repo(store()));
        assert_eq!(reader.try_get("chat").await.unwrap().unwrap().support_a2a, !enabled);
        let queries = GroupManagement::with_defaults(reader,
            Arc::new(NoopBotRegistryCoreService), Arc::new(NoopFriendCoreService));
        organize_switch(&writer, "chat", enabled).await.unwrap();
        let detail = queries.get_group(GroupDetailCommand { group_id: "chat".into() }).await.unwrap();
        assert_eq!(detail.support_a2a, enabled);
    }
}
