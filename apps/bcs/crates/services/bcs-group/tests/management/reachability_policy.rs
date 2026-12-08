//! Membership must not inherit the V1 creation-only visibility policy (#4939).

use super::*;

#[derive(Clone, Copy, Debug)]
enum Expected {
    Allowed,
    NotFound,
    NotFriends,
    Hidden,
    PublicGroupOnly,
}

fn assert_outcome<T: std::fmt::Debug>(result: Result<T, GroupUseCaseError>, expected: Expected) {
    match (result, expected) {
        (Ok(_), Expected::Allowed) => {}
        (Err(GroupUseCaseError::Service(ServiceError::BotNotFound(id))), Expected::NotFound) => {
            assert_eq!(id, "target");
        }
        (Err(GroupUseCaseError::Forbidden(message)), Expected::NotFriends) => {
            assert!(message.contains("not friends"), "{message}");
        }
        (Err(GroupUseCaseError::Forbidden(message)), Expected::Hidden) => {
            assert!(message.contains("hidden"), "{message}");
        }
        (Err(GroupUseCaseError::InvalidProposal(message)), Expected::PublicGroupOnly) => {
            assert!(message.contains("public group"), "{message}");
        }
        (result, expected) => panic!("expected {expected:?}, got {result:?}"),
    }
}

async fn fixture_with_target(visibility: &str, friend: bool, hidden: bool) -> Fixture {
    let mut fixture = Fixture::new()
        .with_bot("driver", "Driver", "public", None)
        .with_bot("originator", "Originator", "public", None);
    fixture = if hidden {
        fixture.with_hidden_bot("target", visibility)
    } else {
        fixture.with_bot("target", "Target", visibility, None)
    };
    if friend {
        fixture = fixture.with_friendship("driver", "target").await;
    }
    fixture
}

fn service(fixture: &Fixture, v1: bool) -> GroupManagement {
    let service = fixture.service_with_limits(5, 10, 10);
    if v1 {
        service.for_v1_openapi()
    } else {
        service
    }
}

async fn create_membership_group(service: &GroupManagement, visibility: &str) {
    let mut cmd = create_cmd(
        Some("originator"),
        "driver",
        vec![participant("driver", Some("driver"))],
    );
    cmd.originator = Some("originator".into());
    cmd.visibility = Some(visibility.into());
    cmd.create_initial_session = false;
    service
        .create_group(cmd)
        .await
        .expect("create membership group");
}

fn add_member_command() -> GroupAddMemberCommand {
    GroupAddMemberCommand {
        // The coordinator is not the driver: only the DRIVER has the friend edge.
        caller_actor_id: Some("originator".into()),
        human_actor_id: None,
        group_id: "group-under-test".into(),
        bot_id: "target".into(),
        message_view_scope: None,
    }
}

#[tokio::test]
async fn v1_add_member_accepts_private_driver_friend() {
    let fixture = fixture_with_target("private", true, false).await;
    let service = service(&fixture, true);
    create_membership_group(&service, "private").await;

    let added = service
        .add_member(add_member_command())
        .await
        .expect("V1 membership must admit a private Bot through the driver's live friend edge");
    assert_eq!(added.member.bot_uuid, "target");
    let stored = fixture.group.get("group-under-test").await.unwrap();
    assert!(stored.participants.iter().any(|p| p.bot_uuid == "target"));
}

#[tokio::test]
async fn add_member_reachability_is_independent_of_v1_creation_policy() {
    for v1 in [false, true] {
        for group_visibility in ["private", "public"] {
            for (visibility, friend, hidden, expected) in [
                ("public", false, false, Expected::Allowed),
                ("protected", true, false, Expected::Allowed),
                ("private", true, false, Expected::Allowed),
                ("protected", false, false, Expected::NotFriends),
                ("private", false, false, Expected::NotFound),
                ("public", true, true, Expected::Hidden),
                ("private", true, true, Expected::Hidden),
            ] {
                let fixture = fixture_with_target(visibility, friend, hidden).await;
                let service = service(&fixture, v1);
                create_membership_group(&service, group_visibility).await;
                let before = fixture.group.get("group-under-test").await.unwrap();
                let expected = if group_visibility == "public"
                    && visibility != "public"
                    && matches!(expected, Expected::Allowed)
                {
                    Expected::PublicGroupOnly
                } else {
                    expected
                };
                assert_outcome(service.add_member(add_member_command()).await, expected);
                let after = fixture.group.get("group-under-test").await.unwrap();
                assert_eq!(
                    after.participants.iter().any(|p| p.bot_uuid == "target"),
                    matches!(expected, Expected::Allowed),
                    "v1={v1}, group={group_visibility}, target={visibility}, friend={friend}, hidden={hidden}",
                );
                if !matches!(expected, Expected::Allowed) {
                    assert_eq!(
                        serde_json::to_value(after).unwrap(),
                        serde_json::to_value(before).unwrap(),
                        "rejection must not mutate the Group",
                    );
                }
            }
        }
    }
}

#[tokio::test]
async fn creation_and_dm_keep_their_existing_visibility_policies() {
    for v1 in [false, true] {
        for (visibility, friend, hidden, legacy_expected) in [
            ("public", false, false, Expected::Allowed),
            ("protected", true, false, Expected::Allowed),
            ("private", true, false, Expected::Allowed),
            ("protected", false, false, Expected::NotFriends),
            ("private", false, false, Expected::NotFound),
            ("public", true, true, Expected::Hidden),
            ("private", true, true, Expected::Hidden),
        ] {
            let expected = if v1 && visibility == "private" && !hidden {
                Expected::NotFound
            } else {
                legacy_expected
            };
            let fixture = fixture_with_target(visibility, friend, hidden).await;
            let service = service(&fixture, v1);
            let mut cmd = create_cmd(
                Some("driver"),
                "driver",
                vec![
                    participant("driver", Some("driver")),
                    participant("target", None),
                ],
            );
            cmd.create_initial_session = false;
            assert_outcome(service.create_group(cmd).await, expected);
            assert_eq!(
                fixture.group.get("group-under-test").await.is_some(),
                matches!(expected, Expected::Allowed)
            );

            assert_outcome(
                service
                    .create_dm(DmCreateCommand {
                        group_id: Some("dm-policy-test".into()),
                        caller_actor_id: Some("driver".into()),
                        driver_bot: None,
                        target_actor_id: "target".into(),
                        label: None,
                        topic: None,
                        context: None,
                        provisioning: false,
                    })
                    .await,
                expected,
            );
            assert_eq!(
                fixture.group.get("dm-policy-test").await.is_some(),
                matches!(expected, Expected::Allowed)
            );
        }
    }
}
