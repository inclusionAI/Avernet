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
        message.contains("'guarded-a' (id: guarded-a, visibility: 'protected', expected: 'public')"),
        "{message}"
    );
    assert!(
        message.contains("'sealed-b' (id: sealed-b, visibility: 'private', expected: 'public')"),
        "{message}"
    );
    assert!(
        message.contains(
            "Switch each listed Bot to public visibility or remove it from the Group, then retry"
        ),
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
