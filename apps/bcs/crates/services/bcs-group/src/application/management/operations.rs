//! `GroupManagementService` operations for the legacy Group service.

use super::*;

/// User-facing rejection when someone tries to remove or leave as the group
/// driver/originator. The `friendly_rejection:` prefix routes the message to
/// the structured bad-request envelope (bare message, `params.reason` for
/// frontend i18n), mirroring the `invalid_opening_message:` protocol.
/// Keep the `driver/coordinator` token: domain tests and the console rely on
/// it to classify this rejection.
const DRIVER_REMOVAL_REJECTION: &str = concat!(
    "friendly_rejection: ",
    "该成员是协作群的主理人（driver/coordinator），不满足退出条件，不允许移出或退出协作群"
);

#[async_trait]
impl GroupManagementService for GroupManagement {
    fn normalize_catalog_labels(&self,input:bcs_service_api::types::catalog_labels::CatalogLabelsInput)->ServiceResult<bcs_service_api::types::catalog_labels::CatalogLabels> {
        self.catalog_label_policy.normalize(input)
    }

    async fn create_group(
        &self,
        cmd: GroupCreateCommand,
    ) -> Result<GroupDetailResult, GroupUseCaseError> {
        self.with_detail_catalog_labels(self.create_group_impl(cmd).await?).await
    }

    async fn create_dm(&self, cmd: DmCreateCommand) -> Result<DmCreateResult, GroupUseCaseError> {
        self.create_dm_impl(cmd).await
    }

    async fn update_status(
        &self,
        cmd: GroupStatusCommand,
    ) -> Result<GroupDetailResult, GroupUseCaseError> {
        let status = parse_group_status(&cmd.status)?;
        let group = self
            .group
            .get(&cmd.group_id)
            .await
            .ok_or_else(|| ServiceError::GroupNotFound(cmd.group_id.clone()))?;
        let caller = cmd
            .caller_actor_id
            .as_deref()
            .filter(|caller| !caller.is_empty())
            .ok_or_else(|| GroupUseCaseError::Unauthorized("caller is required".to_string()))?;
        if caller != group.driver_bot && caller != group.originator() {
            return Err(GroupUseCaseError::Forbidden(format!(
                "Only the group coordinator (originator: {} or driver: {}) can update status, not '{}'",
                group.originator(),
                group.driver_bot,
                caller
            )));
        }

        let updated = self
            .group
            .mutate(group_mutation_command(
                &cmd.group_id,
                caller,
                GroupMutationKind::UpdateStatus {
                    status,
                    reason: "status_updated".to_string(),
                },
            ))
            .await?;
        self.with_detail_catalog_labels(group_to_detail(updated)).await
    }

    async fn add_member(
        &self,
        cmd: GroupAddMemberCommand,
    ) -> Result<GroupAddMemberResult, GroupUseCaseError> {
        let (caller, group) = self.authorize_add_member(&cmd).await?;

        let mut scope_actors = group.participants.iter().map(|p| p.bot_uuid.clone()).collect::<Vec<_>>();
        scope_actors.extend([caller.clone(), cmd.bot_id.clone()]);
        if self.registry.collaboration_owner(&scope_actors).await?.is_some() {
            if group.visibility != "private" { return Err(GroupUseCaseError::Forbidden("same_owner groups must remain private".into())); }
        }

        let bot = self
            .registry
            .get(&cmd.bot_id)
            .await
            .ok_or_else(|| ServiceError::BotNotFound(cmd.bot_id.clone()))?;
        let role = default_added_member_role(group.group_strategy);

        if bot.actor_kind == ActorKind::Human {
            let allowed = match group.group_strategy {
                GroupStrategy::Chat | GroupStrategy::StateMachine => matches!(
                    role,
                    ParticipantRole::Consultant | ParticipantRole::Observer
                ),
                GroupStrategy::ManagerWorker => {
                    matches!(role, ParticipantRole::Worker | ParticipantRole::Observer)
                }
            };
            if !allowed {
                let strategy_name = match group.group_strategy {
                    GroupStrategy::Chat => "chat",
                    GroupStrategy::ManagerWorker => "manager_worker",
                    GroupStrategy::StateMachine => "state_machine",
                };
                return Err(GroupUseCaseError::InvalidProposal(format!(
                    "Human actors cannot have role '{}' in {} groups",
                    participant_role_to_wire(role),
                    strategy_name
                )));
            }
        }

        if bot.actor_kind == ActorKind::Bot {
            self.ensure_reachable(&group.driver_bot, &cmd.bot_id)
                .await?;
            // Only a genuinely NEW fixed Bot admitted into an already-public
            // Group is newly affected: an existing member needs no read, and a
            // private Group performs ZERO policy calls.
            let new_bot = group.visibility == "public"
                && !group
                    .participants
                    .iter()
                    .any(|p| p.bot_uuid == cmd.bot_id);
            if new_bot {
                self.ensure_bots_allowed_in_public_group(std::slice::from_ref(&cmd.bot_id))
                    .await?;
            }
        }

        // Carries the POLICY pre-check conclusion for the synchronous commit
        // guard — never the Bot's `capabilities.visibility`. The guard only
        // applies to a new Bot joining a public Group, and reaching this point
        // means the pre-check admitted it (or no check was needed).
        let actor_is_public = true;

        let bot_name = bot.capabilities.name.clone();
        let mode = if bot.actor_kind == ActorKind::Human {
            Some(ParticipantMode::Present)
        } else {
            None
        };
        let participant = Participant {
            bot_uuid: cmd.bot_id.clone(),
            bot_name,
            kind: None,
            role,
            actor_kind: bot.actor_kind,
            mode,
            tags: Vec::new(),
            message_view_scope: cmd.message_view_scope.unwrap_or(MessageViewScope::Full),
        };
        if !participant
            .message_view_scope
            .is_valid_for(participant.actor_kind)
        {
            return Err(GroupUseCaseError::InvalidProposal(
                "Bot participants must use full message_view_scope".to_string(),
            ));
        }

        self.group
            .mutate(group_mutation_command(
                &cmd.group_id,
                &caller,
                GroupMutationKind::AddParticipant {
                    participant: participant.clone(),
                    actor_is_public,
                },
            ))
            .await?;

        if bot.actor_kind == ActorKind::Bot {
            self.try_write_subscription_edge(&group.driver_bot, &bot)
                .await;
        }

        // P3 prewarm intent (spec §7 member-entry): no trusted subject for
        // the added member here — record the non-sensitive intent only
        // (group, member kind). Identity and containers are established
        // per message by the admission seam, never on membership change.
        tracing::info!(
            group_id = %cmd.group_id,
            member_kind = ?bot.actor_kind,
            "caller prewarm intent recorded for member entry (no identity, no ensure)"
        );

        Ok(GroupAddMemberResult {
            group_id: cmd.group_id,
            member: GroupParticipantView {
                bot_uuid: participant.bot_uuid,
                bot_name: participant.bot_name,
                kind: participant.kind,
                role: participant_role_to_wire(participant.role).to_string(),
                actor_kind: participant.actor_kind,
                mode: participant.mode,
                tags: participant.tags,
                message_view_scope: participant.message_view_scope,
            },
        })
    }

    async fn remove_member(
        &self,
        cmd: GroupRemoveMemberCommand,
    ) -> Result<GroupRemoveMemberResult, GroupUseCaseError> {
        let caller = cmd
            .caller_actor_id
            .as_deref()
            .filter(|c| !c.is_empty())
            .ok_or_else(|| GroupUseCaseError::Unauthorized("caller is required".to_string()))?;

        let group = self
            .group
            .get(&cmd.group_id)
            .await
            .ok_or_else(|| ServiceError::GroupNotFound(cmd.group_id.clone()))?;

        if group.group_kind == GroupKind::Dm {
            return Err(GroupUseCaseError::InvalidProposal(
                "DM groups cannot remove members".to_string(),
            ));
        }

        // Row 15 (bot-authority plan Task 6.3): the
        // coordinator leg keeps its Group-fact structure
        // (caller IS the driver/originator, or CONTROLS the
        // driver/originator Bot through a live `can_manage`
        // edge); the owner leg is the live control edge for
        // the target Bot itself. The literal
        // `list_bots_by_creator` prefix is NEVER used as a
        // whitelist (plan: 不能把 list 前缀当白名单).
        let mut is_coordinator =
            group.originator() == caller || group.driver_bot == caller;
        let is_self = caller == cmd.bot_id;
        let mut is_owner = false;
        if let Some(staff_no) = caller.strip_prefix("human_") {
            if !is_coordinator {
                is_coordinator = self
                    .human_controls_bot(staff_no, &group.driver_bot)
                    .await?
                    || self
                        .human_controls_bot(staff_no, group.originator())
                        .await?;
            }
            is_owner = self.human_controls_bot(staff_no, &cmd.bot_id).await?;
        }
        if !is_coordinator && !is_self && !is_owner {
            return Err(GroupUseCaseError::Forbidden(
                "Caller is not authorized to remove this member".to_string(),
            ));
        }

        if cmd.bot_id == group.driver_bot || cmd.bot_id == group.originator() {
            return Err(GroupUseCaseError::InvalidProposal(
                DRIVER_REMOVAL_REJECTION.to_string(),
            ));
        }

        if group.group_strategy == GroupStrategy::ManagerWorker {
            if let Some(manager) = group
                .participants
                .iter()
                .find(|p| p.role == ParticipantRole::Manager)
            {
                if cmd.bot_id == manager.bot_uuid {
                    return Err(GroupUseCaseError::InvalidProposal(
                        "Cannot remove the Manager bot from a ManagerWorker group".to_string(),
                    ));
                }
            }
        }

        if !group.participants.iter().any(|p| p.bot_uuid == cmd.bot_id) {
            return Err(ServiceError::ParticipantNotFound(cmd.bot_id.clone()).into());
        }

        self.group
            .mutate(group_mutation_command(
                &cmd.group_id,
                caller,
                GroupMutationKind::RemoveParticipant {
                    actor_id: cmd.bot_id.clone(),
                    reason: if is_self {
                        "participant_left"
                    } else {
                        "participant_removed"
                    }
                    .to_string(),
                },
            ))
            .await?;

        Ok(GroupRemoveMemberResult {
            group_id: cmd.group_id,
            removed_bot_uuid: cmd.bot_id,
        })
    }

    async fn delete_group(
        &self,
        cmd: GroupDeleteCommand,
    ) -> Result<GroupDeleteResult, GroupUseCaseError> {
        let Some(group) = self.group.try_get(&cmd.group_id).await? else {
            self.channel_binding_cleanup
                .delete_bindings_for_group(&cmd.group_id)
                .await?;
            return Ok(GroupDeleteResult {
                group_id: cmd.group_id,
                deleted: false,
            });
        };

        if group.group_kind == GroupKind::Dm {
            return Err(GroupUseCaseError::InvalidProposal(
                "DM groups cannot be deleted or left".to_string(),
            ));
        }
        self.ensure_group_coordinator(&group, &cmd.caller_actor_id, "delete this group")?;

        self.group
            .mutate(group_mutation_command(
                &cmd.group_id,
                &cmd.caller_actor_id,
                GroupMutationKind::Delete {
                    reason: "group_deleted".to_string(),
                },
            ))
            .await?;
        // Group deletion and subscription shutdown are already committed.
        // Binding cleanup is idempotent and retried by the not-found path
        // above; it cannot roll back the committed deletion.
        if let Err(cleanup_error) = self
            .channel_binding_cleanup
            .delete_bindings_for_group(&cmd.group_id)
            .await
        {
            return Err(cleanup_error.into());
        }
        Ok(GroupDeleteResult {
            group_id: cmd.group_id,
            deleted: true,
        })
    }

    async fn terminate_group(
        &self,
        cmd: GroupTerminateCommand,
    ) -> Result<GroupDetailResult, GroupUseCaseError> {
        let existing = self
            .group
            .get(&cmd.group_id)
            .await
            .ok_or_else(|| ServiceError::GroupNotFound(cmd.group_id.clone()))?;
        if existing.group_kind == GroupKind::Dm {
            return Err(GroupUseCaseError::InvalidProposal(
                "DM groups cannot be terminated".to_string(),
            ));
        }
        if existing.driver_bot != cmd.caller_actor_id
            && existing.originator() != cmd.caller_actor_id
        {
            return Err(ServiceError::Unauthorized(format!(
                "Only the group coordinator can terminate Group '{}'",
                cmd.group_id
            ))
            .into());
        }
        let group = self
            .group
            .mutate(group_mutation_command(
                &cmd.group_id,
                &cmd.caller_actor_id,
                GroupMutationKind::UpdateStatus {
                    status: GroupStatus::Completed,
                    reason: "group_terminated".to_string(),
                },
            ))
            .await?;
        self.with_detail_catalog_labels(group_to_detail(group)).await
    }

    async fn update_label(
        &self,
        cmd: GroupUpdateLabelCommand,
    ) -> Result<GroupDetailResult, GroupUseCaseError> {
        let group = self
            .group
            .get(&cmd.group_id)
            .await
            .ok_or_else(|| ServiceError::GroupNotFound(cmd.group_id.clone()))?;
        self.ensure_group_coordinator(&group, &cmd.caller_actor_id, "update label")?;

        let updated = self
            .group
            .mutate(group_mutation_command(
                &cmd.group_id,
                &cmd.caller_actor_id,
                GroupMutationKind::PatchMutableFields(GroupMutableFieldsPatch {
                    label: cmd.label.clone(),
                    ..GroupMutableFieldsPatch::default()
                }),
            ))
            .await?;
        self.with_detail_catalog_labels(group_to_detail(updated)).await
    }

    async fn update_visibility(
        &self,
        cmd: GroupUpdateVisibilityCommand,
    ) -> Result<GroupDetailResult, GroupUseCaseError> {
        let visibility = cmd.visibility.as_str();
        if visibility != "public" && visibility != "private" {
            return Err(GroupUseCaseError::InvalidProposal(
                "Invalid visibility value: must be 'public' or 'private'".to_string(),
            ));
        }

        let group = self
            .group
            .get(&cmd.group_id)
            .await
            .ok_or_else(|| ServiceError::GroupNotFound(cmd.group_id.clone()))?;

        // Only coordinator (driver, originator, or the
        // Bot the caller CURRENTLY controls as the driver)
        // can change visibility: live `can_manage` on the
        // driver Bot (row 15).
        let is_coordinator = cmd.caller_actor_id == group.driver_bot
            || group.originator.as_deref() == Some(&cmd.caller_actor_id)
            || match cmd.caller_actor_id.strip_prefix("human_") {
                Some(staff_no) => {
                    self.human_controls_bot(staff_no, &group.driver_bot)
                        .await?
                }
                None => false,
            };
        if !is_coordinator {
            return Err(GroupUseCaseError::Forbidden(
                "Only the group coordinator can change visibility".to_string(),
            ));
        }

        if visibility == "public" {
            let actors = group.participants.iter().map(|p| p.bot_uuid.clone()).collect::<Vec<_>>();
            if self.registry.collaboration_owner(&actors).await?.is_some() {
                return Err(GroupUseCaseError::Forbidden("same_owner groups must remain private".into()));
            }
        }
        if visibility == "public" && group.visibility != "public" {
            if group.group_kind == GroupKind::Dm {
                return Err(GroupUseCaseError::InvalidProposal(
                    "DM groups cannot be set to public".to_string(),
                ));
            }
            // A real private→public transition newly admits every fixed Bot;
            // an already-public Group performs ZERO further reads.
            let bot_ids = group
                .participants
                .iter()
                .filter(|participant| participant.actor_kind == ActorKind::Bot)
                .map(|participant| participant.bot_uuid.clone())
                .collect::<Vec<_>>();
            self.ensure_bots_allowed_in_public_group(&bot_ids).await?;
        }

        let updated = self
            .group
            .mutate(group_mutation_command(
                &cmd.group_id,
                &cmd.caller_actor_id,
                GroupMutationKind::PatchMutableFields(GroupMutableFieldsPatch {
                    visibility: Some(visibility.to_string()),
                    ..GroupMutableFieldsPatch::default()
                }),
            ))
            .await?;
        self.with_detail_catalog_labels(group_to_detail(updated)).await
    }

    async fn update_routing_policy(
        &self,
        cmd: GroupRoutingPolicyCommand,
    ) -> Result<GroupRoutingPolicyResult, GroupUseCaseError> {
        let group = self
            .group
            .get(&cmd.group_id)
            .await
            .ok_or_else(|| ServiceError::GroupNotFound(cmd.group_id.clone()))?;
        let existing_policy = group.routing_policy.clone().unwrap_or_default();
        let new_policy = bcs_service_api::RoutingPolicy {
            mode: cmd.mode.unwrap_or(existing_policy.mode),
            default_bot_final_delivery: cmd
                .default_bot_final_delivery
                .unwrap_or(existing_policy.default_bot_final_delivery),
            sender_routes: cmd.sender_routes.unwrap_or(existing_policy.sender_routes),
        };

        if !new_policy.sender_routes.is_empty() {
            let participant_ids = group.participant_ids();
            validate_sender_routes(&new_policy.sender_routes, &participant_ids)
                .map_err(|error| GroupUseCaseError::InvalidProposal(error.to_string()))?;
        }

        self.group
            .mutate(group_mutation_command(
                &cmd.group_id,
                cmd.caller_actor_id.as_deref().unwrap_or("system"),
                GroupMutationKind::UpdateRoutingPolicy(new_policy.clone()),
            ))
            .await?;
        Ok(GroupRoutingPolicyResult {
            group_id: cmd.group_id,
            routing_policy: new_policy,
        })
    }

    async fn update_participant_mode(
        &self,
        cmd: GroupParticipantModeCommand,
    ) -> Result<GroupParticipantModeResult, GroupUseCaseError> {
        let target = self
            .registry
            .get(&cmd.actor_id)
            .await
            .ok_or_else(|| GroupUseCaseError::ActorNotFound(cmd.actor_id.clone()))?;
        if !cmd.mode.is_valid_for(target.actor_kind) {
            return Err(GroupUseCaseError::InvalidParticipantMode {
                mode: cmd.mode,
                actor_kind: target.actor_kind,
            });
        }
        if cmd
            .message_view_scope
            .is_some_and(|scope| !scope.is_valid_for(target.actor_kind))
        {
            return Err(GroupUseCaseError::InvalidProposal(
                "Bot participants must use full message_view_scope".to_string(),
            ));
        }

        let group = self
            .group
            .get(&cmd.group_id)
            .await
            .ok_or_else(|| ServiceError::GroupNotFound(cmd.group_id.clone()))?;
        let coordinator_scope_only = if let Err(self_error) = self
            .ensure_actor_self_or_creator(&cmd.caller_actor_id, &cmd.actor_id)
            .await
        {
            if cmd.message_view_scope.is_some() {
                self.ensure_group_coordinator(
                    &group,
                    &cmd.caller_actor_id,
                    "update participant message scope",
                )?;
                true
            } else {
                return Err(self_error);
            }
        } else {
            false
        };
        let existing_participant = group
            .participants
            .iter()
            .find(|participant| participant.bot_uuid == cmd.actor_id);
        if coordinator_scope_only && existing_participant.is_none() {
            return Err(ServiceError::ParticipantNotFound(cmd.actor_id.clone()).into());
        }
        let effective_mode = if coordinator_scope_only {
            existing_participant
                .and_then(|participant| participant.mode)
                .unwrap_or_else(|| ParticipantMode::default_for(target.actor_kind))
        } else {
            cmd.mode
        };
        let mutation = if existing_participant.is_some() && cmd.message_view_scope.is_some() {
            GroupMutationKind::UpdateParticipantMessageViewScope {
                actor_id: cmd.actor_id.clone(),
                message_view_scope: cmd.message_view_scope.expect("scope checked above"),
                mode: Some(effective_mode),
            }
        } else if existing_participant.is_some() {
            GroupMutationKind::UpdateParticipantMode {
                actor_id: cmd.actor_id.clone(),
                mode: effective_mode,
            }
        } else if target.actor_kind == ActorKind::Human {
            GroupMutationKind::AddParticipant {
                participant: Participant {
                    bot_uuid: cmd.actor_id.clone(),
                    bot_name: target.capabilities.name.clone(),
                    kind: None,
                    role: ParticipantRole::Observer,
                    actor_kind: ActorKind::Human,
                    mode: Some(effective_mode),
                    tags: Vec::new(),
                    message_view_scope: cmd.message_view_scope.unwrap_or(MessageViewScope::Full),
                },
                actor_is_public: true,
            }
        } else {
            return Err(ServiceError::ParticipantNotFound(cmd.actor_id.clone()).into());
        };
        let scope_change_lease = if existing_participant.is_some_and(|participant| {
            participant.actor_kind == ActorKind::Human
                && cmd.message_view_scope.is_some_and(|scope| {
                    scope != participant.message_view_scope
                })
        }) {
            Some(
                self.participant_view_bindings
                    .begin_scope_change(&cmd.group_id, &cmd.actor_id)
                    .await
                    .map_err(GroupUseCaseError::Service)?,
            )
        } else {
            None
        };
        let update_result = self
            .group
            .mutate(group_mutation_command(
                &cmd.group_id,
                &cmd.caller_actor_id,
                mutation,
            ))
            .await;
        let release_result = if let Some(lease) = scope_change_lease {
            self.participant_view_bindings
                .finish_scope_change(lease)
                .await
                .map_err(GroupUseCaseError::Service)
        } else {
            Ok(())
        };
        let updated_group = update_result?;
        release_result?;
        let message_view_scope = updated_group
            .participants
            .iter()
            .find(|participant| participant.bot_uuid == cmd.actor_id)
            .map(|participant| participant.message_view_scope)
            .ok_or_else(|| ServiceError::ParticipantNotFound(cmd.actor_id.clone()))?;

        Ok(GroupParticipantModeResult {
            group_id: cmd.group_id,
            actor_id: cmd.actor_id,
            mode: effective_mode,
            message_view_scope,
        })
    }

}
