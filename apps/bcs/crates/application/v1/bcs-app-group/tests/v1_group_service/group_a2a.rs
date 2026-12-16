//! Group A2A setting use-case contracts (group A2A publication spec §3):
//! the manual enable/disable matrix, the standalone withdrawal receipt,
//! management authorization, and the manual-enable ID whitelist.

use super::*;
use bcs_service_api::application::v1::DisableGroupA2a;

use bcs_group_store::MemoryGroupRepo;
use bcs_service_api::port::repo::GroupRepoPort;

fn application_error_code(error: &ApplicationError) -> Option<&str> {
    match error {
        ApplicationError::InvalidInput { code, .. }
        | ApplicationError::ForbiddenCode { code, .. }
        | ApplicationError::NotFound { code, .. }
        | ApplicationError::Conflict { code, .. } => Some(code.as_str()),
        _ => None,
    }
}

fn collab_spec() -> CreateCollaborationGroup {
    match collaboration_create_command().group {
        CreateGroupSpec::Collaboration(request) => request,
        CreateGroupSpec::DirectMessage(_) => panic!("expected collaboration spec"),
    }
}

fn support_patch(support: Option<bool>) -> GroupPatch {
    GroupPatch {
        support_a2a: support,
        ..Default::default()
    }
}

async fn update_support(
    fixture: &Fixture,
    group_id: &str,
    support: bool,
) -> Result<GroupDetail, ApplicationError> {
    fixture
        .service
        .update(UpdateGroup {
            caller: bot_principal("driver"),
            group_id: group_id.into(),
            patch: support_patch(Some(support)),
        })
        .await
}

async fn collaboration_support(detail: &GroupDetail) -> bool {
    match detail {
        GroupDetail::Collaboration(detail) => detail.support_a2a,
        GroupDetail::DirectMessage(_) => panic!("expected collaboration detail"),
    }
}

/// A fixture whose Group store is observable for publication snapshots.
struct PublicationFixture {
    fixture: Fixture,
    groups: Arc<MemoryGroupRepo>,
}

impl PublicationFixture {
    async fn new() -> Self {
        Self::with_runtime(None).await
    }

    async fn with_runtime(runtime: Option<Arc<dyn CollaborationRuntimeService>>) -> Self {
        let repo = Arc::new(MemoryGroupRepo::new());
        let fixture = Fixture::build_with_group_repo(runtime, None, None, repo.clone()).await;
        Self { fixture, groups: repo }
    }

    async fn snapshot(&self, group_id: &str) -> bcs_service_api::types::GroupPublicationSnapshot {
        self.groups
            .read_publication_snapshot(group_id)
            .await
            .expect("publication snapshot read")
            .expect("group exists")
    }
}

fn stored_group(group_id: &str, strategy: GroupStrategy, visibility: &str, support: bool) -> Group {
    let mut group = normal_group(
        group_id,
        "driver",
        vec![Participant::bot(
            "driver",
            ParticipantRole::Driver,
        )],
        strategy,
        1,
    );
    group.visibility = visibility.to_string();
    group.support_a2a = support;
    group
}

#[tokio::test]
async fn each_normal_strategy_can_enable_and_disable_the_switch() {
    // Enablement is by relation and visibility, not by strategy (spec §3):
    // every normal collaboration strategy may carry the switch.
    for strategy in [
        GroupStrategy::Chat,
        GroupStrategy::ManagerWorker,
        GroupStrategy::StateMachine,
    ] {
        let runtime = Arc::new(RecordingRuntime::default());
        let fixture = Fixture::new_with_runtime(runtime.clone()).await;
        fixture.add_public_bot("driver").await;
        fixture
            .groups
            .upsert(stored_group("orders", strategy, "public", false))
            .await
            .expect("store group");
        if strategy == GroupStrategy::StateMachine {
            // The ordinary update/detail projection of a StateMachine Group
            // loads its default definition; provide one so the switch cycle
            // is exercised on the real projection path.
            runtime
                .configure_group_runtime(ConfigureGroupRuntimeCommand {
                    group_id: "orders".into(),
                    definition_yaml: None,
                    definition: None,
                    definition_ref: Some(CollaborationDefinitionRef {
                        id: "orders-definition".into(),
                        version: 1,
                    }),
                    participant_bindings: Default::default(),
                    auto_start_on_service_invocation: false,
                })
                .await
                .expect("configure runtime");
        }

        let enabled = update_support(&fixture, "orders", true)
            .await
            .unwrap_or_else(|error| panic!("{strategy:?}: {error:?}"));
        assert!(collaboration_support(&enabled).await, "{strategy:?}");
        assert!(
            fixture
                .groups
                .try_get("orders")
                .await
                .unwrap()
                .expect("stored")
                .support_a2a,
            "{strategy:?}: enablement is not strategy-gated"
        );

        let disabled = update_support(&fixture, "orders", false)
            .await
            .unwrap_or_else(|error| panic!("{strategy:?}: {error:?}"));
        assert!(!collaboration_support(&disabled).await, "{strategy:?}");
    }
}

#[tokio::test]
async fn enabling_a_private_group_rejects_the_whole_write() {
    let fixture = Fixture::new().await;
    fixture.add_public_bot("driver").await;
    fixture
        .groups
        .upsert(stored_group("private-group", GroupStrategy::Chat, "private", false))
        .await
        .expect("store group");

    let error = update_support(&fixture, "private-group", true)
        .await
        .expect_err("private groups cannot enable");
    assert!(
        matches!(error, ApplicationError::InvalidInput { .. }),
        "unexpected {:?}",
        error
    );
    let stored = fixture
        .groups
        .try_get("private-group")
        .await
        .unwrap()
        .expect("stored");
    assert_eq!(stored.version, 1, "no version advance on a rejected enable");
    assert!(!stored.support_a2a);
    assert_eq!(stored.visibility, "private");
}

#[tokio::test]
async fn a_dm_group_cannot_be_enabled_and_the_whole_patch_rejects() {
    let fixture = Fixture::new().await;
    fixture.add_public_bot("driver").await;
    let mut dm = stored_group("dm-group", GroupStrategy::Chat, "private", false);
    dm.group_kind = bcs_service_api::GroupKind::Dm;
    dm.participants = vec![
        Participant::bot("driver", ParticipantRole::Driver),
        Participant::bot("driver", ParticipantRole::Consultant),
    ];
    fixture.groups.upsert(dm).await.expect("store dm");

    let error = fixture
        .service
        .update(UpdateGroup {
            caller: bot_principal("driver"),
            group_id: "dm-group".into(),
            patch: GroupPatch {
                name: Some("Renamed".into()),
                support_a2a: Some(true),
                ..Default::default()
            },
        })
        .await
        .expect_err("DM groups cannot be configured as A2A Agents");
    assert!(matches!(error, ApplicationError::InvalidInput { .. }));

    let stored = fixture
        .groups
        .try_get("dm-group")
        .await
        .unwrap()
        .expect("stored");
    assert_eq!(stored.version, 1);
    assert!(!stored.support_a2a);
}

#[tokio::test]
async fn create_resolves_the_default_false_and_rejects_a_private_enable() {
    let fixture = Fixture::new().await;
    fixture.add_public_bot("driver").await;

    for support in [None, Some(false)] {
        let created = fixture
            .service
            .create(CreateGroup {
                caller: bot_principal("driver"),
                group: CreateGroupSpec::Collaboration(CreateCollaborationGroup {
                    catalog_labels: Default::default(),
                    support_a2a: support,
                    ..collab_spec()
                }),
            })
            .await
            .expect("create");
        assert!(
            !collaboration_support(&created).await,
            "omission or explicit false default the new Group to false"
        );
    }

    // The V1 normal create is fixed to private visibility, so an explicit
    // enable is rejected before any Group write.
    let fixture = Fixture::new().await;
    fixture.add_public_bot("driver").await;
    let error = fixture
        .service
        .create(CreateGroup {
            caller: bot_principal("driver"),
            group: CreateGroupSpec::Collaboration(CreateCollaborationGroup {
                support_a2a: Some(true),
                ..collab_spec()
            }),
        })
        .await
        .expect_err("private creation rejects an explicit enable");
    assert!(matches!(error, ApplicationError::InvalidInput { .. }));
    assert!(
        fixture.groups.list().await.is_empty(),
        "no Group row may be persisted by a rejected enable"
    );
}

#[tokio::test]
async fn the_withdrawal_receipt_commits_the_locked_row_without_a_definition() {
    // A public StateMachine group whose runtime has no default definition:
    // the ordinary detail/update path keeps failing on the configuration
    // error, but the withdrawal still succeeds (spec §3 switch constraint
    // 2) and the detail GET keeps reporting its original contract error.
    let runtime = Arc::new(RecordingRuntime::default());
    let fixture = PublicationFixture::with_runtime(Some(runtime.clone())).await;
    fixture.fixture.add_public_bot("driver").await;
    fixture
        .groups
        .upsert(stored_group(
            "broken-fsm",
            GroupStrategy::StateMachine,
            "public",
            true,
        ))
        .await
        .expect("store group");
    // "坏定义群": the persisted runtime has no default definition for this
    // Group — the ordinary detail/update path reports the configuration
    // error while the withdrawal remains available.
    runtime
        .configure_group_runtime(ConfigureGroupRuntimeCommand {
            group_id: "broken-fsm".into(),
            definition_yaml: None,
            definition: None,
            definition_ref: None,
            participant_bindings: Default::default(),
            auto_start_on_service_invocation: false,
        })
        .await
        .expect("configure runtime");
    assert!(fixture.snapshot("broken-fsm").await.support_a2a);

    let receipt = fixture
        .fixture
        .service
        .disable_a2a(DisableGroupA2a {
            caller: bot_principal("driver"),
            group_id: "broken-fsm".into(),
        })
        .await
        .expect("a broken-definition group can still withdraw");
    assert_eq!(receipt.group_id, "broken-fsm");
    assert_eq!(receipt.version, 2);
    assert_eq!(receipt.visibility, GroupVisibility::Public);
    assert!(!receipt.support_a2a);

    let after = fixture.snapshot("broken-fsm").await;
    assert!(!after.support_a2a, "the master store reads back false");

    // Repeating the close does not advance the version or register a
    // duplicate intent.
    let repeated = fixture
        .fixture
        .service
        .disable_a2a(DisableGroupA2a {
            caller: bot_principal("driver"),
            group_id: "broken-fsm".into(),
        })
        .await
        .expect("a repeated close still returns the current receipt");
    assert_eq!(repeated.version, receipt.version, "no version advance");
    assert!(!repeated.support_a2a);

    // The ordinary detail GET keeps its original configuration error.
    let detail_error = fixture
        .fixture
        .service
        .get(GetGroup {
            caller: bot_principal("driver"),
            group_id: "broken-fsm".into(),
        })
        .await
        .expect_err("a StateMachine detail without a default definition still fails");
    assert_eq!(
        application_error_code(&detail_error),
        Some("state_machine_definition_missing")
    );
    let update_error = update_support(&fixture.fixture, "broken-fsm", true)
        .await
        .expect_err("an ordinary mixed update still fails on the definition");
    assert!(
        matches!(update_error, ApplicationError::Conflict { .. } | ApplicationError::InvalidInput { .. }),
        "unexpected {:?}",
        update_error
    );
}

#[tokio::test]
async fn non_management_subjects_can_neither_enable_nor_withdraw() {
    let publication = PublicationFixture::new().await;
    publication.fixture.add_public_bot("stranger").await;
    publication
        .groups
        .upsert(stored_group("guarded", GroupStrategy::Chat, "public", false))
        .await
        .expect("store group");

    let error = publication
        .fixture
        .service
        .update(UpdateGroup {
            caller: human_principal_with_profile("stranger", "stranger", None, None),
            group_id: "guarded".into(),
            patch: support_patch(Some(true)),
        })
        .await
        .expect_err("a stranger must not enable");
    assert!(matches!(error, ApplicationError::Forbidden(_)));
    let error = publication
        .fixture
        .service
        .disable_a2a(DisableGroupA2a {
            caller: human_principal_with_profile("stranger", "stranger", None, None),
            group_id: "guarded".into(),
        })
        .await
        .expect_err("a stranger must not withdraw");
    assert!(matches!(error, ApplicationError::Forbidden(_)));

    let stored = publication
        .groups
        .try_get("guarded")
        .await
        .unwrap()
        .expect("stored");
    assert_eq!(stored.version, 1);
    assert!(!stored.support_a2a);
}

#[tokio::test]
async fn manual_enablement_rejects_unroutable_ids_without_side_effects() {
    let publication = PublicationFixture::new().await;
    publication.fixture.add_public_bot("driver").await;
    let invalid = [
        "team/blue".to_string(),
        "team%2Fblue".to_string(),
        ".".to_string(),
        " ".to_string(),
        "订单".to_string(),
        "a".repeat(65),
    ];
    for group_id in invalid.iter() {
        publication
            .groups
            .upsert(stored_group(group_id, GroupStrategy::Chat, "public", false))
            .await
            .expect("store group");
        let error = publication
            .fixture
            .service
            .update(UpdateGroup {
                caller: bot_principal("driver"),
                group_id: group_id.clone(),
                patch: support_patch(Some(true)),
            })
            .await
            .expect_err("unroutable ids cannot be enabled");
        assert_eq!(
            application_error_code(&error),
            Some("group_a2a_id_unsupported"),
            "{group_id}: {error:?}"
        );
        let stored = publication
            .groups
            .try_get(group_id)
            .await
            .unwrap()
            .expect("stored");
        assert!(!stored.support_a2a, "{group_id}");
        // Enablement is what requires a routable id; an existing group
        // keeps the withdrawal available regardless of its legacy ID.
        let receipt = publication
            .fixture
            .service
            .disable_a2a(DisableGroupA2a {
                caller: bot_principal("driver"),
                group_id: group_id.clone(),
            })
            .await
            .unwrap_or_else(|error| panic!("{group_id}: {error:?}"));
        assert!(!receipt.support_a2a, "{group_id}");
    }

    // Boundary: one-byte and 64-byte ids remain publishable when enabled.
    for group_id in ["a".to_string(), "b".repeat(64)] {
        publication
            .groups
            .upsert(stored_group(&group_id, GroupStrategy::Chat, "public", false))
            .await
            .expect("store group");
        let enabled = publication
            .fixture
            .service
            .update(UpdateGroup {
                caller: bot_principal("driver"),
                group_id: group_id.clone(),
                patch: support_patch(Some(true)),
            })
            .await
            .unwrap_or_else(|error| panic!("{group_id}: {error:?}"));
        assert!(collaboration_support(&enabled).await, "{group_id}");
    }
}

#[tokio::test]
async fn turning_private_clears_the_switch_and_republishing_does_not_re_enable() {
    let fixture = Fixture::new().await;
    fixture.add_public_bot("driver").await;
    fixture
        .groups
        .upsert(stored_group("cycle", GroupStrategy::Chat, "public", false))
        .await
        .expect("store group");
    update_support(&fixture, "cycle", true)
        .await
        .expect("enable");

    // Flipping private with the field omitted clears the switch in the same
    // commit (T1's invariant, through the ordinary PATCH path).
    let privatized = fixture
        .service
        .update(UpdateGroup {
            caller: bot_principal("driver"),
            group_id: "cycle".into(),
            patch: GroupPatch {
                visibility: Some(GroupVisibility::Private),
                ..Default::default()
            },
        })
        .await
        .expect("flip private");
    assert!(!collaboration_support(&privatized).await);

    // An explicit private+true combination rejects the whole request.
    let error = fixture
        .service
        .update(UpdateGroup {
            caller: bot_principal("driver"),
            group_id: "cycle".into(),
            patch: GroupPatch {
                visibility: Some(GroupVisibility::Private),
                support_a2a: Some(true),
                ..Default::default()
            },
        })
        .await
        .expect_err("private + true rejects the whole write");
    assert!(matches!(error, ApplicationError::InvalidInput { .. }));

    // Re-publishing does not automatically restore the switch.
    let republished = fixture
        .service
        .update(UpdateGroup {
            caller: bot_principal("driver"),
            group_id: "cycle".into(),
            patch: GroupPatch {
                visibility: Some(GroupVisibility::Public),
                ..Default::default()
            },
        })
        .await
        .expect("re-publish");
    assert!(
        !collaboration_support(&republished).await,
        "re-publishing must not re-enable the switch"
    );
}

#[tokio::test]
async fn a_mixed_public_true_patch_passes_the_original_public_authorization() {
    let fixture = Fixture::new().await;
    fixture.add_public_bot("driver").await;
    fixture.add_protected_bot("secret").await;
    let mut group = stored_group("mixed-true", GroupStrategy::Chat, "private", false);
    group
        .participants
        .push(Participant::bot("secret", ParticipantRole::Consultant));
    fixture.groups.upsert(group).await.expect("store group");

    // A non-public participant blocks the whole public+true request.
    let error = fixture
        .service
        .update(UpdateGroup {
            caller: bot_principal("driver"),
            group_id: "mixed-true".into(),
            patch: GroupPatch {
                visibility: Some(GroupVisibility::Public),
                support_a2a: Some(true),
                ..Default::default()
            },
        })
        .await
        .expect_err("non-public participants block the public transition");
    assert_eq!(
        application_error_code(&error),
        Some("non_public_participant")
    );
    let stored = fixture
        .groups
        .try_get("mixed-true")
        .await
        .unwrap()
        .expect("stored");
    assert_eq!(stored.visibility, "private", "the whole request rolled back");
    assert!(!stored.support_a2a);

    // With all participants public the same mixed request commits both
    // changes together.
    let publication = PublicationFixture::new().await;
    publication.fixture.add_public_bot("driver").await;
    publication
        .groups
        .upsert(stored_group("mixed-ok", GroupStrategy::Chat, "private", false))
        .await
        .expect("store group");
    let committed = publication
        .fixture
        .service
        .update(UpdateGroup {
            caller: bot_principal("driver"),
            group_id: "mixed-ok".into(),
            patch: GroupPatch {
                visibility: Some(GroupVisibility::Public),
                support_a2a: Some(true),
                ..Default::default()
            },
        })
        .await
        .expect("public + true commits together");
    let GroupDetail::Collaboration(detail) = committed else {
        panic!("expected collaboration detail");
    };
    assert_eq!(detail.support_a2a, true);
    assert!(matches!(detail.visibility, GroupVisibility::Public));
}

#[tokio::test]
async fn withdrawal_of_an_unknown_group_reports_not_found() {
    let fixture = Fixture::new().await;
    let error = fixture
        .service
        .disable_a2a(DisableGroupA2a {
            caller: bot_principal("driver"),
            group_id: "missing".into(),
        })
        .await
        .expect_err("an unknown group cannot be withdrawn");
    assert_eq!(application_error_code(&error), Some("group_not_found"));
}
