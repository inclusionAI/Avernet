//! Membership must not inherit the V1 creation-only visibility policy (#4939).

use super::*;

async fn fixture_with_private_friend(hidden: bool) -> Fixture {
    let fixture = Fixture::new()
        .with_bot("driver", "Driver", "public", None)
        .with_bot("originator", "Originator", "public", None);
    let fixture = if hidden {
        fixture.with_hidden_bot("target", "private")
    } else {
        fixture.with_bot("target", "Target", "private", None)
    };
    fixture.with_friendship("driver", "target").await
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
        // Only the DRIVER, not the coordinator, has the friend edge.
        caller_actor_id: Some("originator".into()),
        human_actor_id: None,
        group_id: "group-under-test".into(),
        bot_id: "target".into(),
        message_view_scope: None,
    }
}

#[tokio::test]
async fn private_driver_friend_admits_membership_but_not_v1_creation_or_dm() {
    for v1 in [false, true] {
        let fixture = fixture_with_private_friend(false).await;
        let service = fixture.service_with_limits(5, 10, 10);
        let service = if v1 {
            service.for_v1_openapi()
        } else {
            service
        };
        create_membership_group(&service, "private").await;
        let added = service
            .add_member(add_member_command())
            .await
            .expect("driver friend can join");
        assert_eq!(added.member.bot_uuid, "target");
        assert!(
            fixture
                .group
                .get("group-under-test")
                .await
                .unwrap()
                .participants
                .iter()
                .any(|p| p.bot_uuid == "target")
        );

        let mut cmd = create_cmd(
            Some("driver"),
            "driver",
            vec![
                participant("driver", Some("driver")),
                participant("target", None),
            ],
        );
        cmd.group_id = Some("creation-policy".into());
        cmd.create_initial_session = false;
        let creation = service.create_group(cmd).await.map(|_| ());
        let dm = service
            .create_dm(DmCreateCommand {
                group_id: Some("dm-policy".into()),
                caller_actor_id: Some("driver".into()),
                driver_bot: None,
                target_actor_id: "target".into(),
                label: None,
                topic: None,
                context: None,
                provisioning: false,
            })
            .await
            .map(|_| ());
        for result in [creation, dm] {
            match result {
                Ok(()) if !v1 => {}
                Err(GroupUseCaseError::Service(ServiceError::BotNotFound(id))) if v1 => {
                    assert_eq!(id, "target");
                }
                result => panic!("private friend creation/DM, v1={v1}: {result:?}"),
            }
        }
        for id in ["creation-policy", "dm-policy"] {
            assert_eq!(fixture.group.get(id).await.is_some(), !v1);
        }
    }
}

#[tokio::test]
async fn v1_private_friend_cannot_bypass_hidden_or_public_group_guards() {
    for (hidden, group_visibility) in [(true, "private"), (false, "public")] {
        let fixture = fixture_with_private_friend(hidden).await;
        let service = fixture.service_with_limits(5, 10, 10).for_v1_openapi();
        create_membership_group(&service, group_visibility).await;
        let before = fixture.group.get("group-under-test").await.unwrap();
        let error = service
            .add_member(add_member_command())
            .await
            .expect_err("friendship cannot bypass guard");
        match error {
            GroupUseCaseError::Forbidden(message) if hidden => assert!(message.contains("hidden")),
            GroupUseCaseError::Service(ServiceError::ExistNonPublicBots { bots }) if !hidden => {
                assert_eq!(bots, vec![("target".to_string(), None)]);
            }
            error => panic!("hidden={hidden}, group={group_visibility}: {error:?}"),
        }
        let after = fixture.group.get("group-under-test").await.unwrap();
        assert_eq!(
            serde_json::to_value(after).unwrap(),
            serde_json::to_value(before).unwrap()
        );
    }
}
