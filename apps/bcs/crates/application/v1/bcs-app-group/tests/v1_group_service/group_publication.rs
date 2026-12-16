//! Group A2A publication read use case (group A2A publication spec §3/§4):
//! the effective-publication predicate — normal
//! kind, public visibility, the `support_a2a` switch, the qualified ID,
//! `record_status=active` and the `Active`/`Completed` lifecycle — judged
//! on the authoritative snapshot, with drifted raw values and store
//! faults mapped to dependency errors instead of a fake 404.

use super::*;
use bcs_app_group::GroupPublicationServiceImpl;
use bcs_db_local::LocalSqliteDbPlugin;
use bcs_group_store::MemoryGroupRepo;
use bcs_service_api::application::group_publication::{
    GroupPublicationService, PublishedGroup, PublicationError,
};
use bcs_service_api::core::{GroupMutationCommand, GroupMutationKind};
use bcs_service_api::port::repo::GroupRepoPort;
use bcs_service_api::{Group, GroupKind, GroupMutableFieldsPatch, GroupStrategy};

async fn fixture() -> (GroupPublicationServiceImpl, Arc<MemoryGroupRepo>) {
    let repo = Arc::new(MemoryGroupRepo::new());
    let groups = Arc::new(GroupCore::with_repo(repo.clone()));
    (GroupPublicationServiceImpl::new(groups), repo)
}

fn public_switched_group(id: &str, strategy: GroupStrategy) -> Group {
    let mut group = Group::new(id.to_string(), "driver", Vec::new());
    group.group_strategy = strategy;
    group.visibility = "public".to_string();
    group.support_a2a = true;
    group
}

#[tokio::test]
async fn an_effectively_published_group_projects_its_name_and_labels() {
    let (service, repo) = fixture().await;
    let mut group = public_switched_group("orders", GroupStrategy::Chat);
    group.label = Some("订单协作".to_string());
    repo.upsert(group).await.expect("seed public group");

    let published = service.published("orders").await.expect("published");
    assert_eq!(
        published,
        PublishedGroup {
            group_id: "orders".to_string(),
            display_name: "订单协作".to_string(),
            labels: Default::default(),
        }
    );
    // A missing label stays blank; the wire projection falls back to the ID.
    let (service, repo) = fixture().await;
    repo.upsert(public_switched_group("blank", GroupStrategy::StateMachine))
        .await
        .expect("seed group");
    let published = service.published("blank").await.expect("published");
    assert_eq!(published.display_name, "");
}

#[tokio::test]
async fn every_local_gate_answers_not_published() {
    let (service, repo) = fixture().await;
    let mut private = Group::new("private".to_string(), "driver", Vec::new());
    private.visibility = "private".to_string();
    repo.upsert(private).await.expect("seed private");
    let mut dm = Group::new("dm".to_string(), "driver", Vec::new());
    dm.group_kind = GroupKind::Dm;
    dm.dm_pair_key = Some("a|b".to_string());
    repo.upsert(dm).await.expect("seed dm");
    let mut off = Group::new("switched-off".to_string(), "driver", Vec::new());
    off.visibility = "public".to_string();
    repo.upsert(off).await.expect("seed switched-off");
    let mut provisioning = public_switched_group("provisioning", GroupStrategy::Chat);
    provisioning.record_status = "provisioning".to_string();
    repo.upsert(provisioning).await.expect("seed provisioning");
    let mut deleted = public_switched_group("deleted", GroupStrategy::Chat);
    deleted.record_status = "deleted".to_string();
    repo.upsert(deleted).await.expect("seed deleted row");
    for id in [
        "missing",
        "private",
        "dm",
        "switched-off",
        "provisioning",
        "deleted",
    ] {
        assert_eq!(
            service.published(id).await.expect_err(id),
            PublicationError::NotPublished,
            "{id}"
        );
    }
    // Lifecycle gates: only Active and Completed are effectively published.
    for status in [
        bcs_service_api::GroupStatus::Closed,
        bcs_service_api::GroupStatus::Error,
        bcs_service_api::GroupStatus::Inactive,
        bcs_service_api::GroupStatus::Active,
        bcs_service_api::GroupStatus::Completed,
    ] {
        let id = format!("lifecycle-{status:?}");
        let mut group = public_switched_group(&id, GroupStrategy::Chat);
        group.status = status;
        repo.upsert(group).await.unwrap_or_else(|e| panic!("{e}"));
        let outcome = service.published(&id).await;
        assert_eq!(
            outcome.is_ok(),
            matches!(
                status,
                bcs_service_api::GroupStatus::Active | bcs_service_api::GroupStatus::Completed
            ),
            "{status:?}"
        );
    }
    // All three normal strategies stay eligible; the strategy never gates.
    for strategy in [
        GroupStrategy::Chat,
        GroupStrategy::ManagerWorker,
        GroupStrategy::StateMachine,
    ] {
        let id = format!("s-{strategy:?}");
        repo.upsert(public_switched_group(&id, strategy)).await.expect("seed");
        assert!(service.published(&id).await.is_ok(), "{strategy:?}");
    }
}

#[tokio::test]
async fn an_unaddressable_backfilled_id_stays_hidden() {
    let (service, repo) = fixture().await;

    // The one-time upgrade backfilled historical public normal rows to
    // `true`; an ID outside the manual-enable whitelist still cannot
    // publish a Card URL, and nothing transcodes it into a usable address.
    repo.upsert(public_switched_group("legacy/old.id", GroupStrategy::Chat))
        .await
        .expect("seed legacy row");
    assert_eq!(
        service.published("legacy/old.id").await.unwrap_err(),
        PublicationError::NotPublished,
        "an unaddressable historical ID stays unpublished even backfilled true"
    );
}

#[tokio::test]
async fn drifted_raw_values_and_store_failures_are_dependency_faults() {
    let (service, repo) = fixture().await;
    // A drifted record_status on the authoritative row is never a fake 404.
    let mut drifted = public_switched_group("drifted-status", GroupStrategy::Chat);
    drifted.record_status = "corrupt".to_string();
    repo.upsert(drifted).await.expect("seed drifted record_status");
    let outcome = service.published("drifted-status").await;
    assert!(
        matches!(outcome, Err(PublicationError::DependencyUnavailable(_))),
        "{outcome:?}"
    );
    // Unknown visibility is a dependency fault even with the switch off —
    // decode-validity precedes every publication gate.
    let mut drifted = Group::new("drifted-visibility".to_string(), "driver", Vec::new());
    drifted.visibility = "protected".to_string();
    repo.upsert(drifted).await.expect("seed drifted visibility");
    let outcome = service.published("drifted-visibility").await;
    assert!(
        matches!(outcome, Err(PublicationError::DependencyUnavailable(_))),
        "{outcome:?}"
    );
    // A malformed stored group kind is also a dependency fault, never a 404.
    let db = Arc::new(LocalSqliteDbPlugin::new().unwrap());
    bcs_db_migrations::run_sqlite_migrations(db.as_ref()).await.unwrap();
    let store = Arc::new(MySqlGroupStore::sqlite(db.clone(), "dev".to_string()));
    let service = GroupPublicationServiceImpl::new(Arc::new(GroupCore::with_repo(store.clone())));
    store
        .upsert(public_switched_group("drifted-store", GroupStrategy::Chat))
        .await
        .expect("seed sql group");
    db.execute(DbStatement::with_params(
        "UPDATE bcs_groups SET group_kind = 'invalid' WHERE group_id = 'drifted-store'",
        vec![],
    ))
    .await
    .unwrap();
    let outcome = service.published("drifted-store").await;
    assert!(
        matches!(outcome, Err(PublicationError::DependencyUnavailable(_))),
        "{outcome:?}"
    );
}

/// The standalone `{"supportA2A": false}` commit shadows into
/// NotPublished — the V1 withdrawal commits the same Group mutation the
/// Card route then reads.
#[tokio::test]
async fn the_standalone_withdrawal_makes_the_group_unpublished() {
    let (service, repo) = fixture().await;
    repo.upsert(public_switched_group("orders", GroupStrategy::Chat))
        .await
        .expect("seed published group");
    assert!(service.published("orders").await.is_ok());
    let groups = Arc::new(GroupCore::with_repo(repo.clone()));
    groups
        .mutate_with_snapshot(GroupMutationCommand {
            group_id: "orders".to_string(),
            actor: EventActor {
                actor_type: EventActorType::Bot,
                id: "driver".to_string(),
                display_name: None,
            },
            correlation_id: None,
            trace_id: None,
            mutation: GroupMutationKind::PatchMutableFields(GroupMutableFieldsPatch {
                support_a2a: Some(false),
                ..Default::default()
            }),
        })
        .await
        .expect("withdrawal commit");
    let outcome = service.published("orders").await.unwrap_err();
    assert_eq!(outcome, PublicationError::NotPublished, "{outcome:?}");
}
