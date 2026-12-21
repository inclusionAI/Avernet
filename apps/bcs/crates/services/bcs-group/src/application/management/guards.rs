//! Caller authorization and Group guards for the legacy Group service.

use super::*;

/// The friendship leg of target reachability after every independent
/// admission check has already run (identity, hidden status, same-owner
/// scope, public visibility).
pub(crate) enum FriendCheck {
    /// An independent leg already admits the target; no friend read at all.
    NotNeeded,
    /// Only friendship can admit the target; holds the exact rejection to
    /// emit when the live-edge read says no (protected → Forbidden,
    /// private/other → BotNotFound, per policy).
    DeniedWithoutFriend(GroupUseCaseError),
}

impl GroupManagement {
    pub(crate) async fn authorize_originator(
        &self,
        caller_actor_id: Option<&str>,
        originator: &str,
    ) -> Result<(), GroupUseCaseError> {
        let caller = caller_actor_id
            .filter(|caller| !caller.is_empty())
            .ok_or_else(|| GroupUseCaseError::Unauthorized("caller is required".to_string()))?;
        if caller == originator {
            return Ok(());
        }

        // Human callers can designate any bot or human as originator.
        if caller.starts_with("human_") {
            return Ok(());
        }

        Err(GroupUseCaseError::Forbidden(format!(
            "Not authorized to create group as '{}'",
            originator
        )))
    }

    pub(crate) fn ensure_member_limit(&self, count: usize) -> Result<(), GroupUseCaseError> {
        if count > self.config.max_group_members {
            return Err(GroupUseCaseError::InvalidProposal(format!(
                "Group would have {} members, exceeding the limit of {}",
                count, self.config.max_group_members
            )));
        }
        Ok(())
    }

    pub(crate) async fn ensure_limits(
        &self,
        driver_bot_id: &str,
        participant_ids: &[String],
    ) -> Result<(), GroupUseCaseError> {
        self.ensure_member_limit(participant_ids.len())?;

        let driver_active_count = self
            .groups_for_quota(driver_bot_id)
            .await?
            .into_iter()
            .filter(|group| {
                group.driver_bot == driver_bot_id && group.status == GroupStatus::Active
            })
            .count();
        if driver_active_count >= self.config.max_groups_as_driver {
            return Err(GroupUseCaseError::InvalidProposal(format!(
                "Bot '{}' already drives {} active group(s) (max {})",
                driver_bot_id, driver_active_count, self.config.max_groups_as_driver
            )));
        }

        for bot_id in participant_ids {
            let active_count = self
                .groups_for_quota(bot_id)
                .await?
                .into_iter()
                .filter(|group| group.status == GroupStatus::Active)
                .count();
            if active_count >= self.config.max_groups_as_member {
                return Err(GroupUseCaseError::InvalidProposal(format!(
                    "Bot '{}' is already in {} active group(s) (max {})",
                    bot_id, active_count, self.config.max_groups_as_member
                )));
            }
        }

        Ok(())
    }

    pub(crate) async fn groups_for_quota(
        &self,
        actor_id: &str,
    ) -> Result<Vec<DomainGroup>, GroupUseCaseError> {
        if self.v1_openapi_create_policy {
            return Ok(self.group.try_find_by_participant(actor_id).await?);
        }
        Ok(self.group.find_by_participant(actor_id).await)
    }

    pub(crate) async fn ensure_reachable(
        &self,
        driver_bot_id: &str,
        target_bot_id: &str,
    ) -> Result<(), GroupUseCaseError> {
        let target = self
            .registry
            .get(target_bot_id)
            .await
            .ok_or_else(|| ServiceError::BotNotFound(target_bot_id.to_string()))?;
        // Membership retains legacy reachability even on a V1 creation instance.
        match self.assess_reachability(driver_bot_id, &target, false).await? {
            FriendCheck::NotNeeded => Ok(()),
            FriendCheck::DeniedWithoutFriend(error) => {
                if self.has_friend_edge(driver_bot_id, target_bot_id).await? {
                    Ok(())
                } else {
                    Err(error)
                }
            }
        }
    }

    pub(crate) async fn ensure_v1_reachable(
        &self,
        driver_bot_id: &str,
        target: &RegisteredBot,
    ) -> Result<(), GroupUseCaseError> {
        match self
            .assess_reachability(driver_bot_id, target, self.v1_openapi_create_policy)
            .await?
        {
            FriendCheck::NotNeeded => Ok(()),
            FriendCheck::DeniedWithoutFriend(error) => {
                if self.has_friend_edge(driver_bot_id, &target.bot_uuid).await? {
                    Ok(())
                } else {
                    Err(error)
                }
            }
        }
    }

    /// Every admission leg EXCEPT friendship, in the original order: hidden
    /// status, the same-owner collaboration scope, then public visibility.
    /// When only friendship remains, the outcome is [`FriendCheck`]:
    /// `NotNeeded` for admitted Bots, `DeniedWithoutFriend(error)` carrying
    /// the exact rejection to emit if the live-edge pair read says no.
    /// Legacy policy admits ANY visibility via friendship
    /// (`_ if is_friend`); the V1 policy friend-gates only `protected` and
    /// hides the rest outright. Select that creation-only policy explicitly
    /// so it cannot leak into membership mutations on a V1 instance.
    pub(crate) async fn assess_reachability(
        &self,
        anchor_bot_id: &str,
        target: &RegisteredBot,
        v1_create_policy: bool,
    ) -> Result<FriendCheck, GroupUseCaseError> {
        if target.status == ActorStatus::Hidden {
            return Err(GroupUseCaseError::Forbidden(format!(
                "Bot '{}' is hidden (offline) and cannot be invited into a group",
                target.bot_uuid
            )));
        }

        if self.registry.collaboration_owner(&[anchor_bot_id.into(), target.bot_uuid.clone()]).await?.is_some() {
            return Ok(FriendCheck::NotNeeded);
        }

        Ok(match target.capabilities.visibility.as_str() {
            "public" => FriendCheck::NotNeeded,
            "protected" => FriendCheck::DeniedWithoutFriend(GroupUseCaseError::Forbidden(format!(
                "Bot '{}' is not friends with '{}'",
                anchor_bot_id, target.bot_uuid
            ))),
            _ if v1_create_policy => {
                return Err(ServiceError::BotNotFound(target.bot_uuid.clone()).into());
            }
            _ => FriendCheck::DeniedWithoutFriend(ServiceError::BotNotFound(target.bot_uuid.clone()).into()),
        })
    }

    /// The friendship branch is the live default-profile edge pair read,
    /// fallible by contract: a failed read is an error, never `false`.
    pub(crate) async fn has_friend_edge(
        &self,
        anchor_bot_id: &str,
        target_bot_id: &str,
    ) -> Result<bool, GroupUseCaseError> {
        Ok(self
            .edge_grants
            .has_friend_edge(anchor_bot_id, target_bot_id, &self.config.relation_env)
            .await?)
    }

    pub(crate) async fn try_write_subscription_edge(&self, requester_bot_id: &str, target: &RegisteredBot) {
        if target.capabilities.visibility != "public" {
            return;
        }

        let env = &self.config.relation_env;
        match self
            .relation
            .get_edge(requester_bot_id, &target.bot_uuid, env)
            .await
        {
            Ok(Some(_)) => {}
            Ok(None) => {
                if let Err(error) = self
                    .relation
                    .add_relation_edge(requester_bot_id, &target.bot_uuid, env)
                    .await
                {
                    warn!(
                        requester = %requester_bot_id,
                        target = %target.bot_uuid,
                        env = %env,
                        error = %error,
                        "subscription edge write failed; group membership remains the source of truth"
                    );
                }
            }
            Err(error) => {
                warn!(
                    requester = %requester_bot_id,
                    target = %target.bot_uuid,
                    env = %env,
                    error = %error,
                    "relation.get_edge failed before subscription edge write; skipping"
                );
            }
        }
    }

    pub(crate) async fn ensure_manager_worker_accepts_participants(
        &self,
        _strategy: GroupStrategy,
        _participants: &[Participant],
    ) -> Result<(), GroupUseCaseError> {
        Ok(())
    }

    /// Batched public-Group admission pre-check over the Owner-controlled
    /// `bot_policy`. Bot visibility is never consulted here: the stored
    /// policy alone decides eligibility, and a missing policy fact blocks.
    ///
    /// An empty check target performs ZERO reads. A required check with no
    /// wired policy service fails closed instead of degrading to `public`.
    pub(crate) async fn ensure_bots_allowed_in_public_group(
        &self,
        bot_ids: &[String],
    ) -> Result<(), GroupUseCaseError> {
        // The participant row predates the actor-kind discriminator and may
        // deserialize a Human as Bot. Resolve the registry actor kind before
        // consulting bot_policy so legacy Human members keep the existing
        // publish exemption; absent registry rows likewise remain outside the
        // Bot admission set.
        let mut physical_bots = Vec::new();
        let mut legacy_human_present = false;
        for bot_id in bot_ids {
            if let Some(actor) = self.registry.try_get(bot_id).await? {
                match actor.actor_kind {
                    ActorKind::Bot => {
                        physical_bots.push((bot_id.clone(), actor.capabilities.name.clone()));
                    }
                    ActorKind::Human => legacy_human_present = true,
                }
            }
        }
        if physical_bots.is_empty() {
            return Ok(());
        }
        let policy = self.bot_policy.as_ref().ok_or_else(|| {
            ServiceError::InternalError("public group policy unavailable".into())
        })?;
        let physical_bot_ids = physical_bots
            .iter()
            .map(|(id, _)| id.clone())
            .collect::<Vec<_>>();
        let denied = policy.blocking(&physical_bot_ids).await?;
        if denied.is_empty() {
            Ok(())
        } else {
            Err(GroupUseCaseError::Service(
                ServiceError::ExistNonPublicBots {
                    bots: denied
                        .into_iter()
                        .map(|id| {
                            let name = legacy_human_present.then(|| {
                                physical_bots
                                    .iter()
                                    .find(|(candidate, _)| candidate == &id)
                                    .and_then(|(_, name)| name.clone())
                            }).flatten();
                            (id, name)
                        })
                        .collect(),
                },
            ))
        }
    }

    pub(crate) async fn ensure_human_can_dm_bot(
        &self,
        human_actor_id: &str,
        target: &RegisteredBot,
    ) -> Result<(), GroupUseCaseError> {
        let staff_no = human_actor_id.strip_prefix("human_").ok_or_else(|| {
            GroupUseCaseError::InvalidProposal("caller actor_id must use human_ prefix".to_string())
        })?;

        // Row 14 DM leg (spec §8.1): the Human sponsorship of
        // the Bot goes through its CURRENT `can_manage`
        // edge; the historical `created_by` and the legacy
        // creator relation edge no longer sponsor.
        if self.human_controls_bot(staff_no, &target.bot_uuid).await? {
            return Ok(());
        }

        // Friendship, when it remains the only leg, is the live Human→Bot
        // default-profile edge ONLY. Bidirectional `bcs_actor_relations`,
        // Rules edges and legacy table rows never authorize; a failed read
        // propagates, never swallows into a denial.
        if target.capabilities.visibility == "public" {
            return Ok(());
        }
        let candidates = vec![target.bot_uuid.clone()];
        let friend = self
            .edge_grants
            .find_human_friend_bots(human_actor_id, &self.config.relation_env, &candidates)
            .await?
            .contains(&target.bot_uuid);
        match target.capabilities.visibility.as_str() {
            "protected" if friend => Ok(()),
            "protected" => Err(GroupUseCaseError::Forbidden(format!(
                "Human '{}' is not related to protected bot '{}'",
                human_actor_id, target.bot_uuid
            ))),
            "private" if friend => Ok(()),
            _ => Err(ServiceError::BotNotFound(target.bot_uuid.clone()).into()),
        }
    }

    pub(crate) fn is_human_bot_dm(
        group: &bcs_service_api::types::authorization_snapshot::GroupAuthorizationSnapshot,
    ) -> bool {
        group.group_kind == GroupKind::Dm
            && group
                .participants
                .iter()
                .any(|participant| participant.actor_kind == ActorKind::Human)
            && group
                .participants
                .iter()
                .any(|participant| participant.actor_kind == ActorKind::Bot)
    }

    pub(crate) async fn authorize_human_owner(
        &self,
        human_actor_id: Option<&str>,
        bot_id: &str,
    ) -> Result<(), GroupUseCaseError> {
        let Some(human_actor_id) = human_actor_id else {
            return Ok(()); // bot 自主操作，由后续 ensure_group_coordinator 接管
        };
        let staff_no = human_actor_id
            .strip_prefix("human_")
            .unwrap_or(human_actor_id);
        let bot = self
            .registry
            .get(bot_id)
            .await
            .ok_or_else(|| {
                GroupUseCaseError::Forbidden(format!(
                    "Not authorized as bot '{}'",
                    bot_id
                ))
            })?;
        if bot.actor_kind != ActorKind::Bot {
            // A Human actor authorization is their own
            // self; the group coordinator check takes
            // over from there.
            return Ok(());
        }
        // Row 14: the acting THROUGH-a-controlled-Bot leg
        // requires the CURRENT `can_manage` edge; the
        // historical `created_by` (and its `None` legacy
        // auto-claim) no longer authorizes.
        if self.human_controls_bot(staff_no, bot_id).await? {
            return Ok(());
        }

        Err(GroupUseCaseError::Forbidden(format!(
            "Not authorized as bot '{}'",
            bot_id
        )))
    }

    pub(crate) fn ensure_group_coordinator(
        &self,
        group: &DomainGroup,
        caller_actor_id: &str,
        action: &str,
    ) -> Result<(), GroupUseCaseError> {
        if group.originator() == caller_actor_id || group.driver_bot == caller_actor_id {
            return Ok(());
        }
        if group.group_strategy == GroupStrategy::ManagerWorker
            && group.participants.iter().any(|participant| {
                participant.bot_uuid == caller_actor_id
                    && participant.role == ParticipantRole::Manager
            })
        {
            return Ok(());
        }

        Err(GroupUseCaseError::Forbidden(format!(
            "Only the group coordinator (originator: {} or driver: {}) can {}, not '{}'",
            group.originator(),
            group.driver_bot,
            action,
            caller_actor_id
        )))
    }

    pub(crate) async fn authorize_add_member(
        &self,
        cmd: &GroupAddMemberCommand,
    ) -> Result<(String, DomainGroup), GroupUseCaseError> {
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
                "DM groups cannot add members".to_string(),
            ));
        }
        self.authorize_human_owner(cmd.human_actor_id.as_deref(), caller)
            .await?;
        self.ensure_group_coordinator(&group, caller, "add members")?;
        Ok((caller.to_string(), group))
    }

    pub(crate) async fn ensure_actor_self_or_creator(
        &self,
        caller_actor_id: &str,
        actor_id: &str,
    ) -> Result<(), GroupUseCaseError> {
        if caller_actor_id == actor_id {
            return Ok(());
        }

        // Row 14: act-for-another-actor through the CURRENT
        // `can_manage` edge; the legacy creator relation
        // edge no longer authorizes (spec §3.2).
        if let Some(staff_no) = caller_actor_id.strip_prefix("human_") {
            if self.human_controls_bot(staff_no, actor_id).await? {
                return Ok(());
            }
        }
        Err(GroupUseCaseError::Forbidden(format!(
            "Caller '{}' is not the actor itself nor a creator of '{}'",
            caller_actor_id, actor_id
        )))
    }

    pub(crate) async fn authorize_workbench_group_access(
        &self,
        group: &bcs_service_api::types::authorization_snapshot::GroupAuthorizationSnapshot,
        bound_actor_id: Option<&str>,
    ) -> Result<WorkbenchAuthorizedHuman, WorkbenchUseCaseError> {
        let actor_id = bound_actor_id.ok_or(WorkbenchUseCaseError::Unauthorized)?;
        let staff_no = staff_no_from_bound_actor(Some(actor_id))?;

        let mut actors = group.participants.iter().map(|p| p.actor_id.clone()).collect::<Vec<_>>();
        actors.push(actor_id.into());
        self.registry.collaboration_owner(&actors).await
            .map_err(|error| match error { ServiceError::Forbidden(_) => WorkbenchUseCaseError::ForbiddenCollaborationScope, other => WorkbenchUseCaseError::Service(other) })?;

        if human_has_group_access(self, group, actor_id, staff_no)
            .await
            .map_err(WorkbenchUseCaseError::Group)?
        {
            return Ok(WorkbenchAuthorizedHuman {
                actor_id: actor_id.to_string(),
                staff_no: staff_no.to_string(),
            });
        }

        Err(WorkbenchUseCaseError::ForbiddenGroupAccess)
    }

    pub(crate) async fn authorize_workbench_sender(
        &self,
        group: &bcs_service_api::types::authorization_snapshot::GroupAuthorizationSnapshot,
        from_actor_id: &str,
        auth: &WorkbenchAuthorizedHuman,
    ) -> Result<(), WorkbenchUseCaseError> {
        if from_actor_id == auth.actor_id {
            return Ok(());
        }

        if Self::is_human_bot_dm(group) {
            return Err(WorkbenchUseCaseError::ForbiddenSender);
        }

        let Some(bot) = self.registry.get(from_actor_id).await else {
            return Err(WorkbenchUseCaseError::ForbiddenSender);
        };
        if bot.actor_kind != ActorKind::Bot {
            return Err(WorkbenchUseCaseError::ForbiddenSender);
        }
        if self
            .human_controls_bot(&auth.staff_no, from_actor_id)
            .await
            .map_err(WorkbenchUseCaseError::Group)?
        {
            return Ok(());
        }

        Err(WorkbenchUseCaseError::ForbiddenSender)
    }
}
