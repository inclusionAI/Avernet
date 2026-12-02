//! V1 Group detail/summary projections for the BCN OpenAPI v1 facade.

use super::*;

impl GroupServiceImpl {
    pub(crate) async fn project_detail_with_state_machine(
        &self,
        group: DomainGroup,
        state_machine_override: Option<StateMachineConfiguration>,
    ) -> Result<GroupDetail, ApplicationError> {
        let snapshot = self.detail_snapshot(group).await?;
        self.project_detail_with_labels(snapshot.group, state_machine_override, snapshot.catalog_labels).await
    }

    pub(crate) async fn detail_snapshot(
        &self, group: DomainGroup,
    ) -> Result<bcs_service_api::types::GroupMutationSnapshot, ApplicationError> {
        if group.group_kind == GroupKind::Normal
            && matches!(group.group_strategy, GroupStrategy::ManagerWorker | GroupStrategy::StateMachine)
        {
            return self.groups.read_detail_snapshot(&group.id).await.map_err(map_service_error)?
                .ok_or_else(|| ApplicationError::not_found("group_not_found", "Group was removed during detail read"));
        }
        Ok(bcs_service_api::types::GroupMutationSnapshot { group, catalog_labels: Default::default() })
    }

    pub(crate) async fn project_detail_with_labels(
        &self,
        mut group: DomainGroup,
        state_machine_override: Option<StateMachineConfiguration>,
        catalog_labels: bcs_service_api::types::catalog_labels::CatalogLabels,
    ) -> Result<GroupDetail, ApplicationError> {
        bcs_service_api::backfill_bot_names(self.registry.as_ref(), &mut group).await;
        let mut participants = group
            .participants
            .iter()
            .map(project_participant)
            .collect::<Vec<_>>();
        // Detail keeps every control field and gains the avatar column from
        // one batched display-profile read for this Group (design §5.3);
        // read failures surface as service errors.
        let avatars = self
            .avatar_map_for_ids(avatar::detail_bot_ids(&participants))
            .await?;
        avatar::apply_participant_avatars(&mut participants, &avatars);
        let common = DetailCommon {
            group_id: group.id.clone(),
            version: group.version,
            name: group.label.clone(),
            status: project_status(group.status),
            visibility: project_visibility(&group.visibility)?,
            context: group.context.clone(),
            originator_actor_id: group.originator().to_string(),
            participants,
            human_mention_notify_mode: group.human_mention_notify_mode,
            created_at: group.created_at,
            updated_at: group.updated_at,
        };

        if group.group_kind == GroupKind::Dm {
            if common.participants.len() != 2 {
                return Err(ApplicationError::internal(format!(
                    "DM Group '{}' does not contain exactly two participants",
                    group.id
                )));
            }
            return Ok(GroupDetail::DirectMessage(DirectMessageGroupDetail {
                catalog_labels,
                group_id: common.group_id,
                version: common.version,
                name: common.name,
                status: common.status,
                visibility: common.visibility,
                context: common.context,
                originator_actor_id: common.originator_actor_id,
                participants: common.participants,
                human_mention_notify_mode: common.human_mention_notify_mode,
                created_at: common.created_at,
                updated_at: common.updated_at,
            }));
        }

        let collaboration = match group.group_strategy {
            GroupStrategy::Chat => CollaborationConfiguration::Chat(ChatConfiguration {
                delivery_policy: bcs_service_api::application::v1::GroupDeliveryPolicy {
                    bot_final_delivery: project_delivery(
                        group
                            .routing_policy
                            .as_ref()
                            .map(|policy| policy.default_bot_final_delivery)
                            .unwrap_or_default(),
                    ),
                },
            }),
            GroupStrategy::ManagerWorker => {
                CollaborationConfiguration::ManagerWorker(ManagerWorkerConfiguration::default())
            }
            GroupStrategy::StateMachine => {
                let configuration = match state_machine_override {
                    Some(configuration) => configuration,
                    None => self.load_state_machine_configuration(&group.id).await?,
                };
                CollaborationConfiguration::StateMachine(configuration)
            }
        };

        let (driver_bot_owner, driver_bot_owner_name) =
            self.resolve_driver_bot_owner(&group.driver_bot).await;
        Ok(GroupDetail::Collaboration(CollaborationGroupDetail {
            catalog_labels,
            group_id: common.group_id,
            version: common.version,
            name: common.name,
            status: common.status,
            visibility: common.visibility,
            context: common.context,
            opening_message: group.opening_message,
            originator_actor_id: common.originator_actor_id,
            participants: common.participants,
            driver_bot_uuid: group.driver_bot,
            driver_bot_owner,
            driver_bot_owner_name,
            collaboration,
            // The switch is read from the same authoritative Group
            // detail/commit snapshot this projection is built from (spec §3).
            support_a2a: group.support_a2a,
            human_mention_notify_mode: common.human_mention_notify_mode,
            created_at: common.created_at,
            updated_at: common.updated_at,
        }))
    }

    // Best-effort display metadata, matching the legacy detail response. These
    // lookups do not authorize the caller or change the Group's persisted owner.
    // Owner display (row 9) prefers the CURRENT ownership view from the
    // authority Core (a transfer moves the owner without touching
    // `created_by`); an unwired Core or an uninitialized (version-0)
    // Bot falls back to the historical `created_by` display.
    async fn resolve_driver_bot_owner(&self, driver_bot_id: &str) -> (Option<String>, Option<String>) {
        if driver_bot_id.is_empty() {
            return (None, None);
        }
        if let Some(core) = self.bot_authority_core.as_deref() {
            if let Ok(view) = core.ownership(driver_bot_id).await {
                let human_id = view.owner_actor_id;
                let owner_name = self
                    .registry
                    .get(&human_id)
                    .await
                    .and_then(|human| human.capabilities.name);
                return (Some(human_id), owner_name);
            }
        }
        let Some(driver) = self.registry.get(driver_bot_id).await else {
            return (None, None);
        };
        let Some(owner) = driver.created_by.filter(|owner| !owner.is_empty()) else {
            return (None, None);
        };
        let human_id = format!("human_{owner}");
        let owner_name = self
            .registry
            .get(&human_id)
            .await
            .and_then(|human| human.capabilities.name);
        (Some(human_id), owner_name)
    }

    pub(crate) async fn project_detail(&self, group: DomainGroup) -> Result<GroupDetail, ApplicationError> {
        self.project_detail_with_state_machine(group, None).await
    }

    pub(crate) async fn load_state_machine_configuration(
        &self,
        group_id: &str,
    ) -> Result<StateMachineConfiguration, ApplicationError> {
        let runtime = self.collaboration_runtime.as_ref().ok_or_else(|| {
            ApplicationError::internal(
                "StateMachine Group projection requires CollaborationRuntimeService",
            )
        })?;
        let view = runtime
            .get_group_collaboration_definition(group_id)
            .await
            .map_err(map_runtime_error)?;
        let definition = view.default_definition.ok_or_else(|| {
            ApplicationError::conflict(
                "state_machine_definition_missing",
                "StateMachine Group has no default definition",
            )
        })?;
        let participant_bindings = view
            .participant_bindings
            .into_iter()
            .map(|(binding, value)| StateMachineParticipantBinding {
                binding,
                actor_ids: value.bot_ids,
            })
            .collect();
        Ok(StateMachineConfiguration {
            definition: StateMachineDefinition::Reference(StateMachineDefinitionReference {
                definition_id: definition.id,
                version: definition.version,
            }),
            participant_bindings,
        })
    }

    pub(crate) async fn project_summary(
        &self,
        mut group: DomainGroup,
        target_bot_uuid: &str,
        membership: Membership,
        last_activity_at: Option<u64>,
    ) -> Result<GroupSummary, ApplicationError> {
        // Design §5.2/§5.3: the lightweight rows' names are the stored
        // membership snapshots (null allowed), so they must be extracted
        // BEFORE the driver/peer name backfill mutates the member copies.
        // The avatar column stays null here; the page orchestration fills it
        // from one batched display-profile read.
        let participants = avatar::participant_summaries(&group);
        bcs_service_api::backfill_bot_names(self.registry.as_ref(), &mut group).await;
        let status = project_status(group.status);
        let visibility = project_visibility(&group.visibility)?;
        let originator_actor_id = group.originator().to_string();
        if group.group_kind == GroupKind::Dm {
            // Mirror the detail projection's invariant (they share the
            // exactly-2 DM membership contract): corrupted store rows must
            // fail the read loudly instead of serializing a
            // contract-violating summary page (bot-avatar plan Task 8).
            if group.participants.len() != 2 {
                return Err(ApplicationError::internal(format!(
                    "DM Group '{}' does not contain exactly two participants",
                    group.id
                )));
            }
            let peer_actor = group
                .participants
                .iter()
                .any(|participant| participant.bot_uuid == target_bot_uuid)
                .then(|| {
                    group
                        .participants
                        .iter()
                        .find(|participant| participant.bot_uuid != target_bot_uuid)
                        .map(|participant| Actor {
                            actor_id: participant.bot_uuid.clone(),
                            actor_kind: participant.actor_kind,
                            name: participant.bot_name.clone(),
                            avatar_url: None,
                        })
                })
                .flatten();
            return Ok(GroupSummary::DirectMessage(DirectMessageGroupSummary {
                group_id: group.id,
                version: group.version,
                name: group.label,
                context: group.context,
                status,
                visibility,
                membership,
                originator_actor_id,
                participant_count: group.participants.len(),
                peer_actor,
                participants,
                human_mention_notify_mode: group.human_mention_notify_mode,
                created_at: group.created_at,
                updated_at: group.updated_at,
                last_activity_at,
            }));
        }

        let driver_bot_name = group
            .participants
            .iter()
            .find(|participant| {
                !group.driver_bot.is_empty() && participant.bot_uuid == group.driver_bot
            })
            .and_then(|participant| participant.bot_name.clone());
        Ok(GroupSummary::Normal(NormalGroupSummary {
            group_id: group.id,
            version: group.version,
            name: group.label,
            context: group.context,
            status,
            visibility,
            membership,
            originator_actor_id,
            participant_count: group.participants.len(),
            driver_bot_uuid: group.driver_bot,
            driver_bot_name,
            strategy: project_strategy(group.group_strategy),
            participants,
            human_mention_notify_mode: group.human_mention_notify_mode,
            created_at: group.created_at,
            updated_at: group.updated_at,
            last_activity_at,
        }))
    }
}
