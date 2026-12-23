use super::*;

#[tokio::test]
async fn patch_to_public_enumerates_every_blocking_participant_with_reasons() {
    // A private Group holds several non-public Bot members. Flipping
    // visibility to public must reject with ONE conflict that names every
    // blocking member and the exact difference (its current visibility vs
    // the required public state) plus the self-service resolution — not a
    // generic sentence that dead-ends the owner.
    let fixture = Fixture::new().await;
    fixture.add_public_bot("driver").await;
    fixture.add_bot_owned_by("guarded-a", "driver", "protected").await;
    fixture.add_bot_owned_by("sealed-b", "driver", "private").await;

    let created = fixture
        .service
        .create(CreateGroup {
            caller: bot_principal("driver"),
            group: CreateGroupSpec::Collaboration(CreateCollaborationGroup {
                catalog_labels: Default::default(),
                human_mention_notify_mode: Default::default(),
                originator: None,
                name: Some("Publicity deadlock".into()),
                context: None,
                opening_message: None,
                visibility: GroupVisibility::Private,
                driver_bot_uuid: "driver".into(),
                participants: vec![
                    CreateParticipant {
                        actor_id: "guarded-a".into(),
                        role: ParticipantRole::Consultant,
                        tags: Vec::new(),
                        message_view_scope: None,
                    },
                    CreateParticipant {
                        actor_id: "sealed-b".into(),
                        role: ParticipantRole::Consultant,
                        tags: Vec::new(),
                        message_view_scope: None,
                    },
                ],
                collaboration: CollaborationConfiguration::Chat(ChatConfiguration {
                    delivery_policy: GroupDeliveryPolicy {
                        bot_final_delivery: BotFinalDelivery::SendToDriver,
                    },
                }),
            }),
        })
        .await
        .expect("create private Group");
    let GroupDetail::Collaboration(created) = created else {
        panic!("expected collaboration detail")
    };
    assert_eq!(created.visibility, GroupVisibility::Private);

    let error = fixture
        .service
        .update(UpdateGroup {
            caller: bot_principal("driver"),
            group_id: created.group_id.clone(),
            patch: GroupPatch {
                visibility: Some(GroupVisibility::Public),
                ..Default::default()
            },
        })
        .await
        .expect_err("non-public participants must block publicity");    let ApplicationError::Conflict { code, message } = &error else {
        panic!("expected conflict, got {error:?}")
    };
    assert_eq!(code, "non_public_participant");
    assert!(message.contains("2 participant Bot(s) block publicity"), "{message}");
    assert!(
        message.contains(
            "'guarded-a' (id: guarded-a, role: consultant, visibility: 'protected', expected: 'public'): switch it to public visibility, or remove it from the Group if you have permission"
        ),
        "{message}"
    );
    assert!(
        message.contains(
            "'sealed-b' (id: sealed-b, role: consultant, visibility: 'private', expected: 'public'): switch it to public visibility, or remove it from the Group if you have permission"
        ),
        "{message}"
    );
    assert!(
        message.contains(". Resolve every listed Bot, then retry"),
        "{message}"
    );
    // The Group must be left private: never half-patched on conflict.
    let reloaded = fixture
        .service
        .get(GetGroup {
            caller: bot_principal("driver"),
            group_id: created.group_id,
        })
        .await
        .expect("reload group");
    let GroupDetail::Collaboration(reloaded) = reloaded else {
        panic!("expected collaboration detail")
    };
    assert_eq!(reloaded.visibility, GroupVisibility::Private);
}

#[tokio::test]
async fn patch_to_public_succeeds_when_every_bot_participant_is_public() {
    // Positive control: with only public Bot members the same PATCH flips
    // the Group to public and reports it back.
    let fixture = Fixture::new().await;
    fixture.add_public_bot("driver").await;
    fixture.add_public_bot("open-a").await;

    let created = fixture
        .service
        .create(CreateGroup {
            caller: bot_principal("driver"),
            group: CreateGroupSpec::Collaboration(CreateCollaborationGroup {
                catalog_labels: Default::default(),
                human_mention_notify_mode: Default::default(),
                originator: None,
                name: Some("Ready to open".into()),
                context: None,
                opening_message: None,
                visibility: GroupVisibility::Private,
                driver_bot_uuid: "driver".into(),
                participants: vec![CreateParticipant {
                    actor_id: "open-a".into(),
                    role: ParticipantRole::Consultant,
                    tags: Vec::new(),
                    message_view_scope: None,
                }],
                collaboration: CollaborationConfiguration::Chat(ChatConfiguration {
                    delivery_policy: GroupDeliveryPolicy {
                        bot_final_delivery: BotFinalDelivery::SendToDriver,
                    },
                }),
            }),
        })
        .await
        .expect("create private Group");
    let GroupDetail::Collaboration(created) = created else {
        panic!("expected collaboration detail")
    };

    let updated = fixture
        .service
        .update(UpdateGroup {
            caller: bot_principal("driver"),
            group_id: created.group_id,
            patch: GroupPatch {
                visibility: Some(GroupVisibility::Public),
                ..Default::default()
            },
        })
        .await
        .expect("public participants admit publicity");
    let GroupDetail::Collaboration(updated) = updated else {
        panic!("expected collaboration detail")
    };
    assert_eq!(updated.visibility, GroupVisibility::Public);
}

#[tokio::test]
async fn patch_to_public_names_the_originator_role_limit() {
    // Reviewer scenario (originator leg): an originator-participant distinct
    // from the driver can never be removed by the member-removal rules, so
    // its hint must state the role limit and point at the visibility owner,
    // while a plain consultant keeps the actionable removal option.
    let fixture = Fixture::new().await;
    fixture.add_protected_bot("origin").await;
    fixture.add_public_bot("pilot").await;
    fixture.add_bot_owned_by("guarded-origin-c", "origin", "protected").await;
    // Anchoring rule: with a Bot originator every Bot participant — here the
    // driver and the guarded consultant — must be reachable from it.
    fixture.befriend("origin", "pilot").await;
    fixture.befriend("origin", "guarded-origin-c").await;

    let created = fixture
        .service
        .create(CreateGroup {
            caller: bot_principal("origin"),
            group: CreateGroupSpec::Collaboration(CreateCollaborationGroup {
                catalog_labels: Default::default(),
                human_mention_notify_mode: Default::default(),
                originator: Some("origin".into()),
                name: Some("Originator deadlock".into()),
                context: None,
                opening_message: None,
                visibility: GroupVisibility::Private,
                driver_bot_uuid: "pilot".into(),
                participants: vec![
                    CreateParticipant {
                        actor_id: "origin".into(),
                        role: ParticipantRole::Consultant,
                        tags: Vec::new(),
                        message_view_scope: None,
                    },
                    CreateParticipant {
                        actor_id: "guarded-origin-c".into(),
                        role: ParticipantRole::Consultant,
                        tags: Vec::new(),
                        message_view_scope: None,
                    },
                ],
                collaboration: CollaborationConfiguration::Chat(ChatConfiguration {
                    delivery_policy: GroupDeliveryPolicy {
                        bot_final_delivery: BotFinalDelivery::SendToDriver,
                    },
                }),
            }),
        })
        .await
        .expect("create private Group with an originator participant");
    let GroupDetail::Collaboration(created) = created else {
        panic!("expected collaboration detail")
    };

    let error = fixture
        .service
        .update(UpdateGroup {
            caller: bot_principal("origin"),
            group_id: created.group_id,
            patch: GroupPatch {
                visibility: Some(GroupVisibility::Public),
                ..Default::default()
            },
        })
        .await
        .expect_err("non-public originator must block publicity");
    let ApplicationError::Conflict { code, message } = &error else {
        panic!("expected conflict, got {error:?}")
    };
    assert_eq!(code, "non_public_participant");
    assert!(
        message.contains(
            "'origin' (id: origin, role: originator, visibility: 'protected', expected: 'public'): the originator of this Group cannot be removed; switch it to public visibility or contact its owner to change visibility"
        ),
        "{message}"
    );
    assert!(
        message.contains(
            "'guarded-origin-c' (id: guarded-origin-c, role: consultant, visibility: 'protected', expected: 'public'): switch it to public visibility, or remove it from the Group if you have permission"
        ),
        "{message}"
    );
    // The public driver is not a blocker and must not appear in the list.
    assert!(!message.contains("id: pilot,"), "{message}");
}

#[tokio::test]
async fn patch_to_public_names_the_manager_worker_manager_role_limit() {
    // Reviewer scenario (ManagerWorker leg): in a manager_worker Group the
    // driver holds the Manager role, and the member-removal rules forbid
    // removing the Manager — the hint must say so instead of suggesting a
    // removal the platform would refuse.
    let fixture = Fixture::new().await;
    fixture.add_protected_bot("lead-manager").await;
    fixture.add_bot_owned_by("crew-worker-x", "lead-manager", "protected").await;

    let created = fixture
        .service
        .create(CreateGroup {
            caller: bot_principal("lead-manager"),
            group: CreateGroupSpec::Collaboration(CreateCollaborationGroup {
                catalog_labels: Default::default(),
                human_mention_notify_mode: Default::default(),
                originator: None,
                name: Some("ManagerWorker deadlock".into()),
                context: None,
                opening_message: None,
                visibility: GroupVisibility::Private,
                driver_bot_uuid: "lead-manager".into(),
                participants: vec![CreateParticipant {
                    actor_id: "crew-worker-x".into(),
                    role: ParticipantRole::Worker,
                    tags: Vec::new(),
                    message_view_scope: None,
                }],
                collaboration: CollaborationConfiguration::ManagerWorker(
                    bcs_service_api::application::v1::ManagerWorkerConfiguration::default(),
                ),
            }),
        })
        .await
        .expect("create private ManagerWorker Group");
    let GroupDetail::Collaboration(created) = created else {
        panic!("expected collaboration detail")
    };

    let error = fixture
        .service
        .update(UpdateGroup {
            caller: bot_principal("lead-manager"),
            group_id: created.group_id,
            patch: GroupPatch {
                visibility: Some(GroupVisibility::Public),
                ..Default::default()
            },
        })
        .await
        .expect_err("non-public manager and worker must block publicity");
    let ApplicationError::Conflict { code, message } = &error else {
        panic!("expected conflict, got {error:?}")
    };
    assert_eq!(code, "non_public_participant");
    assert!(message.contains("2 participant Bot(s) block publicity"), "{message}");
    assert!(
        message.contains(
            "'lead-manager' (id: lead-manager, role: manager, visibility: 'protected', expected: 'public'): the manager of this Group cannot be removed; switch it to public visibility or contact its owner to change visibility"
        ),
        "{message}"
    );
    // Counterexample for the other direction of the ManagerWorker rule: a
    // non-Manager participant in the same group stays removable, so its hint
    // keeps the removal option.
    assert!(
        message.contains(
            "'crew-worker-x' (id: crew-worker-x, role: worker, visibility: 'protected', expected: 'public'): switch it to public visibility, or remove it from the Group if you have permission"
        ),
        "{message}"
    );
}

#[tokio::test]
async fn patch_to_public_resolution_path_follows_the_role_limits() {
    // Reviewer scenario steps 1-3 (driver leg): a protected driver plus a
    // removable private consultant blocks publicity with per-role hints;
    // removing the consultant leaves the driver as the only blocker, and
    // the flip succeeds only after the driver itself turns public.
    let fixture = Fixture::new().await;
    fixture.add_protected_bot("crew-driver").await;
    fixture.add_bot_owned_by("consultant-y", "crew-driver", "private").await;

    let created = fixture
        .service
        .create(CreateGroup {
            caller: bot_principal("crew-driver"),
            group: CreateGroupSpec::Collaboration(CreateCollaborationGroup {
                catalog_labels: Default::default(),
                human_mention_notify_mode: Default::default(),
                originator: None,
                name: Some("Mixed-role deadlock".into()),
                context: None,
                opening_message: None,
                visibility: GroupVisibility::Private,
                driver_bot_uuid: "crew-driver".into(),
                participants: vec![CreateParticipant {
                    actor_id: "consultant-y".into(),
                    role: ParticipantRole::Consultant,
                    tags: Vec::new(),
                    message_view_scope: None,
                }],
                collaboration: CollaborationConfiguration::Chat(ChatConfiguration {
                    delivery_policy: GroupDeliveryPolicy {
                        bot_final_delivery: BotFinalDelivery::SendToDriver,
                    },
                }),
            }),
        })
        .await
        .expect("create private Group");
    let GroupDetail::Collaboration(created) = created else {
        panic!("expected collaboration detail")
    };

    // Step 1: both block, each with its own role-appropriate hint.
    let error = fixture
        .service
        .update(UpdateGroup {
            caller: bot_principal("crew-driver"),
            group_id: created.group_id.clone(),
            patch: GroupPatch {
                visibility: Some(GroupVisibility::Public),
                ..Default::default()
            },
        })
        .await
        .expect_err("driver and consultant both block publicity");
    let ApplicationError::Conflict { code, message } = &error else {
        panic!("expected conflict, got {error:?}")
    };
    assert_eq!(code, "non_public_participant");
    assert!(message.contains("2 participant Bot(s) block publicity"), "{message}");
    assert!(
        message.contains(
            "'crew-driver' (id: crew-driver, role: driver, visibility: 'protected', expected: 'public'): the driver of this Group cannot be removed; switch it to public visibility or contact its owner to change visibility"
        ),
        "{message}"
    );
    assert!(
        message.contains(
            "'consultant-y' (id: consultant-y, role: consultant, visibility: 'private', expected: 'public'): switch it to public visibility, or remove it from the Group if you have permission"
        ),
        "{message}"
    );

    // Step 2: the owner removes the removable consultant; retrying leaves
    // exactly the structural driver blocker.
    let removed = fixture
        .service
        .delete_participant(bcs_service_api::application::v1::DeleteGroupParticipant {
            caller: bot_principal("crew-driver"),
            group_id: created.group_id.clone(),
            actor_id: "consultant-y".into(),
        })
        .await
        .expect("removable consultant is removed");
    assert!(removed.deleted);
    let error = fixture
        .service
        .update(UpdateGroup {
            caller: bot_principal("crew-driver"),
            group_id: created.group_id.clone(),
            patch: GroupPatch {
                visibility: Some(GroupVisibility::Public),
                ..Default::default()
            },
        })
        .await
        .expect_err("driver alone still blocks publicity");
    let ApplicationError::Conflict { code, message } = &error else {
        panic!("expected conflict, got {error:?}")
    };
    assert_eq!(code, "non_public_participant");
    assert!(message.contains("1 participant Bot(s) block publicity"), "{message}");
    assert!(message.contains("role: driver"), "{message}");
    assert!(!message.contains("consultant-y"), "{message}");

    // Step 3: once the driver itself is public the same flip succeeds.
    fixture.add_public_bot("crew-driver").await;
    let updated = fixture
        .service
        .update(UpdateGroup {
            caller: bot_principal("crew-driver"),
            group_id: created.group_id,
            patch: GroupPatch {
                visibility: Some(GroupVisibility::Public),
                ..Default::default()
            },
        })
        .await
        .expect("public driver admits publicity");
    let GroupDetail::Collaboration(updated) = updated else {
        panic!("expected collaboration detail")
    };
    assert_eq!(updated.visibility, GroupVisibility::Public);
}

#[tokio::test]
async fn create_to_public_gives_the_required_driver_a_hint_the_caller_can_execute() {
    // Reviewer scenario (create guard): creating a PUBLIC Group whose
    // required Driver is non-public must reject with the stable conflict
    // code, name the Driver seat, and only advise what the caller can do
    // before the Group exists — "remove it from the Group" is impossible
    // on a Group that does not exist yet, and dropping the Driver from
    // `participants` would be re-added from `driver_bot_uuid`. Making the
    // Driver public unblocks the retry.
    let fixture = Fixture::new().await;
    fixture.add_protected_bot("crew-driver").await;
    fixture.add_bot_owned_by("open-crew", "crew-driver", "public").await;
    let request = || CreateGroup {
        caller: bot_principal("crew-driver"),
        group: CreateGroupSpec::Collaboration(CreateCollaborationGroup {
            catalog_labels: Default::default(),
            human_mention_notify_mode: Default::default(),
            originator: None,
            name: Some("Create-time driver guard".into()),
            context: None,
            opening_message: None,
            visibility: GroupVisibility::Public,
            driver_bot_uuid: "crew-driver".into(),
            participants: vec![CreateParticipant {
                actor_id: "open-crew".into(),
                role: ParticipantRole::Consultant,
                tags: Vec::new(),
                message_view_scope: None,
            }],
            collaboration: CollaborationConfiguration::Chat(ChatConfiguration {
                delivery_policy: GroupDeliveryPolicy {
                    bot_final_delivery: BotFinalDelivery::SendToDriver,
                },
            }),
        }),
    };

    let error = fixture
        .service
        .create(request())
        .await
        .expect_err("non-public driver must block public creation");
    let ApplicationError::Conflict { code, message } = &error else {
        panic!("expected conflict, got {error:?}")
    };
    assert_eq!(code, "non_public_participant");
    assert!(message.contains("1 participant Bot(s) block publicity"), "{message}");
    assert!(
        message.contains(
            "'crew-driver' (id: crew-driver, visibility: 'non-public', expected: 'public'): the required Driver of the new Group cannot be dropped from the creation request; switch it to public visibility, contact its owner to change visibility, or choose a public Driver Bot, then retry"
        ),
        "{message}"
    );
    // No execution-impossible removal advice on the create path.
    assert!(!message.contains("remove"), "{message}");
    // The public participant is not a blocker and must not be listed.
    assert!(!message.contains("open-crew"), "{message}");

    // Positive control: once the Driver is public the same create succeeds.
    fixture.add_public_bot("crew-driver").await;
    let created = fixture
        .service
        .create(request())
        .await
        .expect("public driver admits public creation");
    let GroupDetail::Collaboration(created) = created else {
        panic!("expected collaboration detail")
    };
    assert_eq!(created.visibility, GroupVisibility::Public);
}
