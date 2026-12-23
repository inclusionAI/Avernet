    use super::*;

    fn assert_code(error: ApplicationError, expected: &str) {
        assert_eq!(error.code(), expected);
    }

    #[test]
    fn group_use_case_errors_map_to_stable_v1_codes() {
        assert_code(
            map_group_error(GroupUseCaseError::Unauthorized("missing principal".into())),
            "unauthenticated",
        );
        assert_code(
            map_group_error(GroupUseCaseError::Forbidden("denied".into())),
            "forbidden",
        );
        assert_code(
            map_group_error(GroupUseCaseError::InvalidGroupId("bad id".into())),
            "invalid_request",
        );
        assert_code(
            map_group_error(GroupUseCaseError::InvalidGroupStatus("closed".into())),
            "invalid_request",
        );
        assert_code(
            map_group_error(GroupUseCaseError::InvalidProposal("bad proposal".into())),
            "invalid_request",
        );
        assert_code(
            map_group_error(GroupUseCaseError::InvalidHistoryLimit(0)),
            "invalid_request",
        );
        assert_code(
            map_group_error(GroupUseCaseError::InvalidParticipantMode {
                mode: ParticipantMode::Auto,
                actor_kind: ActorKind::Human,
            }),
            "invalid_participant",
        );
        assert_code(
            map_group_error(GroupUseCaseError::Conflict("version mismatch".into())),
            "conflict",
        );
        assert_code(
            map_group_error(GroupUseCaseError::Service(ServiceError::BotNotFound(
                "bot-1".into(),
            ))),
            "bot_not_found",
        );
    }

    #[test]
    fn service_errors_map_to_stable_v1_codes() {
        assert_code(
            map_service_error(ServiceError::GroupNotFound("group-1".into())),
            "group_not_found",
        );
        assert_code(
            map_service_error(ServiceError::BotNotFound("bot-1".into())),
            "bot_not_found",
        );
        assert_code(
            map_service_error(ServiceError::BotNotRegistered("bot-2".into())),
            "bot_not_found",
        );
        assert_code(
            map_service_error(ServiceError::ParticipantNotFound("bot-3".into())),
            "participant_not_found",
        );
        assert_code(
            map_service_error(ServiceError::Unauthorized("missing principal".into())),
            "unauthenticated",
        );
        assert_code(
            map_service_error(ServiceError::Forbidden("denied".into())),
            "forbidden",
        );
        assert_code(
            map_service_error(ServiceError::Conflict("version mismatch".into())),
            "conflict",
        );
        assert_code(
            map_service_error(ServiceError::InvalidOperation {
                message: "bad patch".into(),
                request_id: Some("request-1".into()),
            }),
            "invalid_request",
        );
        assert_code(
            map_service_error(ServiceError::SessionInvalidParams("bad session".into())),
            "invalid_request",
        );
        assert_code(
            map_service_error(ServiceError::ExistNonPublicBots { bots: Vec::new() }),
            "non_public_participant",
        );
        assert_code(
            map_service_error(ServiceError::BotHidden("bot-4".into())),
            "forbidden",
        );
        assert_code(
            map_service_error(ServiceError::PrivateBotCannotCollaborate),
            "forbidden",
        );
        assert_code(
            map_service_error(ServiceError::NotFriends(vec!["bot-5".into()])),
            "forbidden",
        );
        assert_code(
            map_service_error(ServiceError::InternalError("database unavailable".into())),
            "internal_error",
        );
    }

    #[test]
    fn exist_non_public_bots_conflict_enumerates_every_blocking_participant() {
        let error = map_service_error(ServiceError::ExistNonPublicBots {
            bots: vec![
                ("bot-1".into(), Some("Guarded One".into())),
                ("bot-2".into(), None),
            ],
        });
        assert_eq!(error.code(), "non_public_participant");
        let ApplicationError::Conflict { message, .. } = &error else {
            panic!("expected conflict, got {error:?}")
        };
        assert!(message.contains("2 participant Bot(s) block publicity"), "{message}");
        assert!(message.contains("'Guarded One' (id: bot-1"), "{message}");
        // A missing display name falls back to the Bot id.
        assert!(message.contains("'bot-2' (id: bot-2"), "{message}");
        assert!(message.contains(
            "Switch each listed Bot to public visibility or remove it from the Group, then retry"
        ));
    }

    #[test]
    fn collaboration_runtime_errors_map_to_stable_v1_codes() {
        assert_code(
            map_runtime_error(CollaborationRuntimeError::DefinitionNotFound(
                "definition-1".into(),
                1,
            )),
            "collaboration_definition_not_found",
        );
        assert_code(
            map_runtime_error(CollaborationRuntimeError::InvalidDefinition(
                "bad definition".into(),
            )),
            "invalid_request",
        );
        assert_code(
            map_runtime_error(CollaborationRuntimeError::InvalidParticipantBinding(
                "bad binding".into(),
            )),
            "invalid_request",
        );
        assert_code(
            map_runtime_error(CollaborationRuntimeError::InvalidRequest("bad request".into())),
            "invalid_request",
        );
        assert_code(
            map_runtime_error(CollaborationRuntimeError::Unauthenticated),
            "unauthenticated",
        );
        assert_code(
            map_runtime_error(CollaborationRuntimeError::Forbidden("denied".into())),
            "forbidden",
        );
        assert_code(
            map_runtime_error(CollaborationRuntimeError::Conflict("run active".into())),
            "conflict",
        );
        assert_code(
            map_runtime_error(CollaborationRuntimeError::RunNotFound("run-1".into())),
            "internal_error",
        );
    }

    #[test]
    fn runtime_rollback_failure_preserves_primary_and_cleanup_errors() {
        let error = map_runtime_and_rollback_error(
            CollaborationRuntimeError::InvalidRequest("bad definition".to_string()),
            Some("session store unavailable".to_string()),
            Some("group store unavailable".to_string()),
        );

        assert!(matches!(
            error,
            ApplicationError::Internal(message)
                if message.contains("bad definition")
                    && message.contains("session store unavailable")
                    && message.contains("group store unavailable")
        ));
    }

    #[test]
    fn successful_runtime_rollback_keeps_client_error_classification() {
        let error = map_runtime_and_rollback_error(
            CollaborationRuntimeError::InvalidParticipantBinding("unknown actor".to_string()),
            None,
            None,
        );

        assert!(matches!(
            error,
            ApplicationError::InvalidInput { code, message }
                if code == "invalid_request" && message == "unknown actor"
        ));
    }

    #[test]
    fn create_conflict_never_advises_removing_the_required_driver() {
        // Reviewer scenario (create guard, driver leg): the required Driver
        // is re-added from `driver_bot_uuid` even when dropped from
        // `participants`, so the create-path conflict must name the Driver
        // seat and offer only executable resolutions — never a removal the
        // platform would refuse.
        let error = create::map_create_group_error(
            GroupUseCaseError::Service(ServiceError::ExistNonPublicBots {
                bots: vec![("driver-1".into(), Some("Lead Driver".into()))],
            }),
            "driver-1",
        );
        assert_eq!(error.code(), "non_public_participant");
        let ApplicationError::Conflict { code, message } = &error else {
            panic!("expected conflict, got {error:?}")
        };
        assert_eq!(code, "non_public_participant");
        assert!(message.contains("'Lead Driver' (id: driver-1"), "{message}");
        assert!(
            message.contains(
                "the required Driver of the new Group cannot be dropped from the creation request; switch it to public visibility, contact its owner to change visibility, or choose a public Driver Bot, then retry"
            ),
            "{message}"
        );
        assert!(!message.contains("remove"), "{message}");
    }

    #[test]
    fn create_conflict_points_optional_members_at_the_creation_request() {
        // Reviewer scenario (create guard, optional-member leg): before the
        // Group exists the executable removal is from the creation request,
        // so optional members keep a removal option — but the request's, not
        // the (non-existent) Group's.
        let error = create::map_create_group_error(
            GroupUseCaseError::Service(ServiceError::ExistNonPublicBots {
                bots: vec![("member-2".into(), None)],
            }),
            "driver-1",
        );
        let ApplicationError::Conflict { message, .. } = &error else {
            panic!("expected conflict, got {error:?}")
        };
        assert!(message.contains("'member-2' (id: member-2"), "{message}");
        assert!(
            message.contains(
                "switch it to public visibility or remove it from the creation request, then retry"
            ),
            "{message}"
        );
        assert!(!message.contains("remove it from the Group"), "{message}");
    }

    #[test]
    fn create_conflict_keeps_the_shared_classification_for_other_errors() {
        // Negative counterexample: only `ExistNonPublicBots` is intercepted;
        // every other use-case error keeps the shared `map_group_error`
        // classification byte for byte.
        let error = create::map_create_group_error(
            GroupUseCaseError::Conflict("duplicate group".into()),
            "driver-1",
        );
        assert!(matches!(
            error,
            ApplicationError::Conflict { ref code, ref message }
                if code == "conflict" && message == "duplicate group"
        ));
    }

    #[test]
    fn publicity_blocker_role_labels_a_manager_worker_driver_by_its_stored_role() {
        // Reviewer scenario (stored-manager leg): a ManagerWorker Group may
        // keep the driver seat and the stored Manager role on different
        // members (legacy create route), and the member-removal rules protect
        // the driver seat and the stored Manager separately — so the role
        // label must follow the stored role for the driver too: "manager"
        // only when the driver itself holds the stored Manager role,
        // "driver" otherwise.
        let group = DomainGroup {
            id: "group-1".into(),
            label: None,
            status: Default::default(),
            driver_bot: "driver-bot".into(),
            originator: None,
            routing_policy: None,
            human_mention_notify_mode: Default::default(),
            context: None,
            opening_message: None,
            participants: Vec::new(),
            messages: Vec::new(),
            service_group_uuid: None,
            service_mode: None,
            created_at: 0,
            updated_at: 0,
            group_kind: Default::default(),
            dm_pair_key: None,
            group_strategy: GroupStrategy::ManagerWorker,
            version: 1,
            record_status: "active".into(),
            visibility: "private".into(),
        };
        let as_manager = bcs_service_api::Participant {
            bot_uuid: "driver-bot".into(),
            bot_name: None,
            kind: None,
            role: bcs_service_api::ParticipantRole::Manager,
            actor_kind: ActorKind::Bot,
            mode: None,
            tags: Vec::new(),
            message_view_scope: Default::default(),
        };
        assert_eq!(publicity_blocker_role(&group, &as_manager), "manager");
        let as_worker = bcs_service_api::Participant {
            bot_uuid: "driver-bot".into(),
            bot_name: None,
            kind: None,
            role: bcs_service_api::ParticipantRole::Worker,
            actor_kind: ActorKind::Bot,
            mode: None,
            tags: Vec::new(),
            message_view_scope: Default::default(),
        };
        assert_eq!(publicity_blocker_role(&group, &as_worker), "driver");
        // Counterexample for the non-driver direction: a participant who is
        // not the driver is labeled by its stored role as before.
        let stored_manager = bcs_service_api::Participant {
            bot_uuid: "other-manager".into(),
            bot_name: None,
            kind: None,
            role: bcs_service_api::ParticipantRole::Manager,
            actor_kind: ActorKind::Bot,
            mode: None,
            tags: Vec::new(),
            message_view_scope: Default::default(),
        };
        assert_eq!(publicity_blocker_role(&group, &stored_manager), "manager");
    }
