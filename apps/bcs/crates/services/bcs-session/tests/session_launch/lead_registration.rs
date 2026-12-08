use super::*;
use bcs_service_api::ServiceError;

#[tokio::test]
async fn launch_matrix_routes_only_state_machine_service_to_runtime() {
    let cases = [
        (GroupStrategy::Chat, SessionKind::Chat, false),
        (GroupStrategy::Chat, SessionKind::ServiceInvocation, false),
        (GroupStrategy::ManagerWorker, SessionKind::Chat, false),
        (
            GroupStrategy::ManagerWorker,
            SessionKind::ServiceInvocation,
            false,
        ),
        (GroupStrategy::StateMachine, SessionKind::Chat, false),
        (
            GroupStrategy::StateMachine,
            SessionKind::ServiceInvocation,
            true,
        ),
    ];

    for (index, (strategy, kind, expects_runtime)) in cases.into_iter().enumerate() {
        let fixture = Fixture::new();
        let lead_role = if strategy == GroupStrategy::ManagerWorker {
            ParticipantRole::Manager
        } else {
            ParticipantRole::Driver
        };
        fixture.add_bot("lead", "alice").await;
        let mut group = Group::new(
            format!("group-{index}"),
            "lead",
            vec![Participant::bot("lead", lead_role)],
        );
        group.group_strategy = strategy;
        let group_id = group.id.clone();
        fixture.add_group(group).await;

        let outcome = fixture
            .service
            .create(CreateSessionLaunch {
                request: SessionLaunchRequest {
                    kind: Some(kind),
                    input: Some(serde_json::json!({"case": index})),
                    ..request(human("alice"), &group_id, Some("lead"))
                },
            })
            .await
            .expect("matrix launch succeeds");
        tokio::task::yield_now().await;

        assert_eq!(outcome.state_machine_run.is_some(), expects_runtime);
        assert_eq!(outcome.initial_run.is_none(), expects_runtime);
        assert_eq!(
            fixture
                .runtime
                .commands
                .lock()
                .expect("runtime commands lock")
                .len(),
            usize::from(expects_runtime)
        );
        assert_eq!(
            fixture
                .system_message
                .events
                .lock()
                .expect("system events lock")
                .len(),
            usize::from(!expects_runtime)
        );
    }
}

#[tokio::test]
async fn missing_launch_bot_retries_do_not_persist_or_dispatch() {
    for strategy in [
        GroupStrategy::Chat,
        GroupStrategy::ManagerWorker,
        GroupStrategy::StateMachine,
    ] {
        for kind in [SessionKind::Chat, SessionKind::ServiceInvocation] {
            let fixture = Fixture::new();
            fixture.add_bot("lead", "alice").await;
            let mut group = Group::new(
                "group",
                "lead",
                vec![
                    Participant::bot("lead", strategy.lead_role()),
                    Participant::human("human_alice", ParticipantRole::Observer),
                ],
            );
            group.group_strategy = strategy;
            fixture.add_group(group).await;
            assert!(fixture.bots.soft_delete("lead").await);
            for _ in 0..2 {
                let result = fixture
                    .service
                    .create(CreateSessionLaunch {
                        request: SessionLaunchRequest {
                            kind: Some(kind),
                            ..request(human("alice"), "group", None)
                        },
                    })
                    .await;
                assert!(
                    matches!(result, Err(SessionLaunchError::Internal(ServiceError::BotNotFound(ref id))) if id == "lead"),
                    "{strategy:?}/{kind:?}: {result:?}"
                );
            }
            assert_eq!(
                fixture
                    .session_repo
                    .count_by_group("group", None, None, None)
                    .await
                    .unwrap(),
                0
            );
            assert!(fixture.runtime.commands.lock().unwrap().is_empty());
            assert!(fixture.system_message.events.lock().unwrap().is_empty());
            let denied = fixture
                .service
                .create(CreateSessionLaunch {
                    request: request(human("outsider"), "group", None),
                })
                .await;
            assert!(matches!(denied, Err(SessionLaunchError::Forbidden(_))));
        }
    }
}

#[tokio::test]
async fn context_checks_role_selected_leads_not_retained_non_leads() {
    let fixture = Fixture::new();
    let mut group = Group::new(
        "group",
        "legacy-driver",
        vec![
            Participant::bot("manager", ParticipantRole::Manager),
            Participant::bot("legacy-driver", ParticipantRole::Worker),
            Participant::human("human_alice", ParticipantRole::Observer),
        ],
    );
    group.group_strategy = GroupStrategy::ManagerWorker;
    fixture.add_group(group).await;
    let create = || CreateSessionLaunch {
        request: request(human("alice"), "group", None),
    };
    assert!(matches!(fixture.service.create(create()).await,
        Err(SessionLaunchError::Internal(ServiceError::BotNotFound(id))) if id == "manager"));
    fixture.add_bot("manager", "alice").await;
    assert!(fixture.service.create(create()).await.unwrap().created);
}

#[tokio::test]
async fn roster_without_a_lead_uses_the_configured_driver() {
    let fixture = Fixture::new();
    fixture
        .add_group(Group::new(
            "old-group",
            "old-driver",
            vec![
                Participant::bot("old-driver", ParticipantRole::Consultant),
                Participant::human("human_alice", ParticipantRole::Observer),
            ],
        ))
        .await;
    let error = fixture
        .service
        .create(CreateSessionLaunch {
            request: request(human("alice"), "old-group", None),
        })
        .await
        .unwrap_err();
    assert!(
        matches!(error, SessionLaunchError::Internal(ServiceError::BotNotFound(id)) if id == "old-driver")
    );
}

#[tokio::test]
async fn missing_initial_assignee_never_reaches_run_creation() {
    let fixture = Fixture::new();
    fixture.add_bot("driver", "alice").await;
    let mut group = Group::new(
        "group",
        "driver",
        vec![Participant::bot("driver", ParticipantRole::Driver)],
    );
    group.group_strategy = GroupStrategy::StateMachine;
    fixture.add_group(group).await;
    *fixture.runtime.initial_bots.lock().unwrap() = vec!["driver".into(), "retired-worker".into()];
    for _ in 0..2 {
        let launch = CreateSessionLaunch {
            request: SessionLaunchRequest {
                kind: None,
                ..request(human("alice"), "group", None)
            },
        };
        assert!(
            matches!(fixture.service.create(launch).await, Err(SessionLaunchError::Internal(ServiceError::BotNotFound(id))) if id == "retired-worker")
        );
    }
    assert!(fixture.runtime.commands.lock().unwrap().is_empty());
    assert_eq!(
        fixture
            .session_repo
            .count_by_group("group", None, None, None)
            .await
            .unwrap(),
        0
    );
}
