use std::sync::Arc;

use async_trait::async_trait;
use futures::stream::FuturesOrdered;
use futures::StreamExt;

use bcs_service_api::{
    ActorKind, BotDeliveryPort, BotDeliveryTarget, BotRegistryCoreService,
    CallerContext, Group, GroupHistoryBotRequestPort, GroupHistoryCommand, GroupHistoryResult, GroupMessage,
    GroupMessageHistoryService, GroupCoreService, GroupUseCaseError, HumanActor,
    Participant, ServiceError,
    SessionHistoryCommand, SessionHistoryResult,
    backfill_bot_names,
};
use bcs_service_api::types::authorization_snapshot::{
    GroupAuthorizationSnapshot, ParticipantAuthorizationSnapshot,
};
use serde_json::Value;

const HISTORY_TIMEOUT_MS: u64 = 30_000;
const BOT_HISTORY_LIMIT_CAP: u64 = 1_000;
const UNBOUNDED_HISTORY_LIMIT: u64 = u64::MAX;

mod projection;
use projection::{convert_bot_history_messages, normalize_group_store_messages};

pub struct BcsGroupMessageHistory {
    group: Arc<dyn GroupCoreService>,
    registry: Arc<dyn BotRegistryCoreService>,
    bot_delivery: Arc<dyn BotDeliveryPort>,
    bot_request: Arc<dyn GroupHistoryBotRequestPort>,
    /// Narrow bot-authority hook for Human→Bot control
    /// judgments (bot-authority plan Task 6.5); unwired
    /// instances fail closed at those judgments.
    bot_authority: Option<Arc<dyn bcs_service_api::port::bot_authority::BotAuthorityPort>>,
}

impl BcsGroupMessageHistory {
    pub fn new(
        group: Arc<dyn GroupCoreService>,
        registry: Arc<dyn BotRegistryCoreService>,
        bot_delivery: Arc<dyn BotDeliveryPort>,
        bot_request: Arc<dyn GroupHistoryBotRequestPort>,
    ) -> Self {
        Self {
            group,
            registry,
            bot_delivery,
            bot_request,
            bot_authority: None,
        }
    }

    /// Wire the narrow bot-authority hook (Task 6.5). A
    /// history service without one fails closed at its
    /// Human→Bot control judgments instead of consulting
    /// legacy `created_by` data.
    pub fn with_bot_authority_hook(
        mut self,
        hook: Option<Arc<dyn bcs_service_api::port::bot_authority::BotAuthorityPort>>,
    ) -> Self {
        self.bot_authority = hook;
        self
    }

    fn authority(
        &self,
    ) -> Result<&dyn bcs_service_api::port::bot_authority::BotAuthorityPort, GroupUseCaseError> {
        use bcs_service_api::ServiceError;
        self.bot_authority
            .as_deref()
            .ok_or_else(|| {
                GroupUseCaseError::from(ServiceError::InternalError(
                    "bot authority hook is not wired".into(),
                ))
            })
    }

    /// Live Human→Bot control judgment (spec §8).
    async fn human_controls_bot(
        &self,
        staff_no: &str,
        bot_id: &str,
    ) -> Result<bool, GroupUseCaseError> {
        match self.authority()?.can_manage(staff_no, bot_id).await {
            Ok(controlled) => Ok(controlled),
            Err(error) => Err(GroupUseCaseError::from(ServiceError::InternalError(
                format!("bot authority lookup failed: {error}"),
            ))),
        }
    }

    /// Live group access for a Human caller over the STRICT
    /// authorization snapshot's participants (never the display
    /// cache): self-participation counts directly; a controlled
    /// participant Bot counts through the authority hook. The
    /// legacy `created_by` / owner-suffix probes are gone.
    async fn human_has_group_access(
        &self,
        participants: &[ParticipantAuthorizationSnapshot],
        actor_id: &str,
        staff_no: &str,
    ) -> Result<bool, GroupUseCaseError> {
        if participants
            .iter()
            .any(|participant| participant.actor_id == actor_id)
        {
            return Ok(true);
        }

        for participant in participants
            .iter()
            .filter(|participant| participant.actor_kind == ActorKind::Bot)
        {
            if self
                .human_controls_bot(staff_no, &participant.actor_id)
                .await?
            {
                return Ok(true);
            }
        }

        Ok(false)
    }
}

#[async_trait]
impl GroupMessageHistoryService for BcsGroupMessageHistory {
    async fn get_history(
        &self,
        cmd: GroupHistoryCommand,
    ) -> Result<GroupHistoryResult, GroupUseCaseError> {
        if cmd.limit == 0 {
            return Err(GroupUseCaseError::InvalidHistoryLimit(cmd.limit));
        }

        let mut group = self
            .group
            .get(&cmd.group_id)
            .await
            .ok_or_else(|| ServiceError::GroupNotFound(cmd.group_id.clone()))?;

        // Access decisions read the STRICT authorization
        // snapshot — master-source, cache-poison-proof (spec
        // §8.3). The display `group` above feeds content
        // assembly only; its cached participant set must
        // never decide access, or a member already removed
        // from the master data would keep reading history.
        let snapshot = self
            .group
            .read_authorization_snapshot(&cmd.group_id)
            .await?
            .ok_or_else(|| ServiceError::GroupNotFound(cmd.group_id.clone()))?;

        let viewer_human_uuid = match &cmd.caller {
            CallerContext::Human(human) => {
                self.verify_human_group_access(&snapshot, human).await?;
                if let Some(view_bot_id) = cmd.view_bot_id.as_deref() {
                    self.verify_view_actor_ownership(view_bot_id, human)
                        .await?;
                }
                Some(human.actor_id.as_str())
            }
            CallerContext::Bot(bot_actor) => {
                if !snapshot
                    .participants
                    .iter()
                    .any(|p| p.actor_id == bot_actor.bot_uuid)
                {
                    return Err(GroupUseCaseError::Forbidden(format!(
                        "bot '{}' is not a participant in group '{}'",
                        bot_actor.bot_uuid, group.id
                    )));
                }
                None
            }
            _ => {
                return Err(GroupUseCaseError::Unauthorized(
                    "valid Human or Bot caller is required for this group message request"
                        .to_string(),
                ));
            }
        };

        backfill_bot_names(self.registry.as_ref(), &mut group).await;
        let source_bots = resolve_history_source_bots(&group, cmd.view_bot_id.as_deref())?;

        let mut stream = FuturesOrdered::new();
        let view_bot_id = cmd.view_bot_id.clone();
        for (idx, &source_bot) in source_bots.iter().enumerate() {
            let group_clone = group.clone();
            let vid = view_bot_id.clone();
            stream.push_back(async move {
                let result = self.fetch_history_from_bot(
                    &group_clone,
                    source_bot,
                    cmd.limit,
                    cmd.before,
                    vid.as_deref(),
                    viewer_human_uuid,
                ).await;
                (idx, source_bot, result)
            });
        }

        while let Some((_idx, source_bot, res)) = stream.next().await {
            match res {
                Ok(messages) => {
                    let messages = apply_window(messages, cmd.limit, cmd.before);
                    if messages.is_empty() && cmd.before.is_some() {
                        tracing::warn!(
                            group_id = %group.id,
                            requested_view_bot = ?cmd.view_bot_id,
                            selected_source_bot = %source_bot,
                            before = ?cmd.before,
                            "group_history: selected source had no messages before cursor"
                        );
                        continue;
                    }
                    let next_before = next_before_from_messages(&messages);
                    return Ok(GroupHistoryResult {
                        group_id: cmd.group_id,
                        messages,
                        limit: cmd.limit,
                        before: cmd.before,
                        next_before,
                    });
                }
                Err(reason) => {
                    tracing::warn!(
                        group_id = %group.id,
                        requested_view_bot = ?cmd.view_bot_id,
                        selected_source_bot = %source_bot,
                        fallback_reason = %reason,
                        "group_history: falling back to next history source"
                    );
                }
            }
        }
        drop(stream);

        let messages = apply_window(
            normalize_group_store_messages(&group.participants, group.messages),
            cmd.limit,
            cmd.before,
        );
        let next_before = next_before_from_messages(&messages);
        Ok(GroupHistoryResult {
            group_id: cmd.group_id,
            messages,
            limit: cmd.limit,
            before: cmd.before,
            next_before,
        })
    }

    async fn get_session_history(
        &self,
        cmd: SessionHistoryCommand,
    ) -> Result<SessionHistoryResult, GroupUseCaseError> {
        if cmd.limit == 0 {
            return Err(GroupUseCaseError::InvalidHistoryLimit(cmd.limit));
        }

        let mut group = self
            .group
            .get(&cmd.group_id)
            .await
            .ok_or_else(|| ServiceError::GroupNotFound(cmd.group_id.clone()))?;

        let viewer_human_uuid = match &cmd.caller {
            CallerContext::Human(human) => {
                self.verify_human_session_access(&group, &cmd.session_participants, human).await?;
                if let Some(view_bot_id) = cmd.view_bot_id.as_deref() {
                    self.verify_view_actor_ownership(view_bot_id, human)
                        .await?;
                }
                Some(human.actor_id.as_str())
            }
            CallerContext::Bot(bot_actor) => {
                if !cmd
                    .session_participants
                    .iter()
                    .any(|p| p.bot_uuid == bot_actor.bot_uuid)
                {
                    return Err(GroupUseCaseError::Forbidden(format!(
                        "bot '{}' is not a participant in session '{}'",
                        bot_actor.bot_uuid, cmd.session_id
                    )));
                }
                None
            }
            CallerContext::Public => {
                return Err(GroupUseCaseError::Unauthorized(
                    "valid Human identity or Bot token is required for session history".to_string(),
                ));
            }
            CallerContext::Integration(_) | CallerContext::Admin(_) => None,
        };

        backfill_bot_names(self.registry.as_ref(), &mut group).await;
        let mut session_group = group.clone();
        session_group.participants = cmd.session_participants.clone();
        backfill_bot_names(self.registry.as_ref(), &mut session_group).await;
        let session_participants = session_group.participants;

        let source_bots = resolve_session_history_source_bots(
            &group,
            cmd.view_bot_id.as_deref(),
            &session_participants,
        )?;

        for source_bot in &source_bots {
            match self
                .fetch_session_history_from_bot(
                    &group,
                    &cmd.session_id,
                    source_bot,
                    &session_participants,
                    cmd.limit,
                    cmd.before,
                    cmd.view_bot_id.as_deref(),
                    viewer_human_uuid,
                )
                .await
            {
                Ok(messages) => {
                    let messages = apply_window(messages, cmd.limit, cmd.before);
                    if messages.is_empty() && cmd.before.is_some() {
                        continue;
                    }
                    let next_before = next_before_from_messages(&messages);
                    tracing::info!(
                        session_id = %cmd.session_id,
                        group_id = %cmd.group_id,
                        requested_view_bot = ?cmd.view_bot_id,
                        selected_source_bot = %source_bot,
                        "session_history: returning bot session history"
                    );
                    return Ok(SessionHistoryResult {
                        session_id: cmd.session_id,
                        messages,
                        limit: cmd.limit,
                        before: cmd.before,
                        next_before,
                    });
                }
                Err(reason) => {
                    tracing::warn!(
                        session_id = %cmd.session_id,
                        group_id = %cmd.group_id,
                        requested_view_bot = ?cmd.view_bot_id,
                        selected_source_bot = %source_bot,
                        fallback_reason = %reason,
                        "session_history: falling back to next history source"
                    );
                }
            }
        }

        Ok(SessionHistoryResult {
            session_id: cmd.session_id,
            messages: vec![],
            limit: cmd.limit,
            before: cmd.before,
            next_before: None,
        })
    }
}

impl BcsGroupMessageHistory {
    async fn verify_human_group_access(
        &self,
        snapshot: &GroupAuthorizationSnapshot,
        caller: &HumanActor,
    ) -> Result<(), GroupUseCaseError> {
        if self
            .human_has_group_access(&snapshot.participants, &caller.actor_id, &caller.staff_no)
            .await?
        {
            return Ok(());
        }

        Err(GroupUseCaseError::Forbidden(format!(
            "current Human '{}' is not a participant and owns no Bot in group '{}'",
            caller.actor_id, snapshot.id
        )))
    }

    async fn verify_human_session_access(
        &self,
        group: &Group,
        session_participants: &[Participant],
        caller: &HumanActor,
    ) -> Result<(), GroupUseCaseError> {
        if session_participants
            .iter()
            .any(|participant| participant.bot_uuid == caller.actor_id)
        {
            return Ok(());
        }

        // A human may control a Bot that was pulled into this
        // session without being a group participant (e.g. a
        // driver Bot dispatching to the human's Bot). Such a
        // session is visible in the Bot tab, so reading its
        // messages must be allowed — the SAME live-edge rule as
        // the group-level check (spec §8; the legacy
        // `created_by` probe is gone).
        for participant in session_participants
            .iter()
            .filter(|participant| participant.is_bot())
        {
            if self
                .human_controls_bot(&caller.staff_no, &participant.bot_uuid)
                .await?
            {
                return Ok(());
            }
        }

        Err(GroupUseCaseError::Forbidden(format!(
            "current Human '{}' is not a session participant and owns no Bot in session '{}'",
            caller.actor_id, group.id
        )))
    }

    async fn verify_view_actor_ownership(
        &self,
        view_bot_id: &str,
        caller: &HumanActor,
    ) -> Result<(), GroupUseCaseError> {
        if view_bot_id == caller.actor_id {
            return Ok(());
        }

        if let Some(actor) = self.registry.get(view_bot_id).await {
            if actor.actor_kind == ActorKind::Bot
                && self
                    .human_controls_bot(&caller.staff_no, view_bot_id)
                    .await?
            {
                return Ok(());
            }
        }

        Err(GroupUseCaseError::Forbidden(format!(
            "view_bot_id '{}' must be the current Human '{}' or a Bot controlled by them",
            view_bot_id, caller.actor_id
        )))
    }

    async fn fetch_history_from_bot(
        &self,
        group: &Group,
        source_bot: &str,
        limit: u64,
        before: Option<u64>,
        requested_view_bot: Option<&str>,
        viewer_human_uuid: Option<&str>,
    ) -> Result<Vec<GroupMessage>, String> {
        let target = self
            .registry
            .resolve_delivery_target(source_bot)
            .await
            .map_err(|error| format!("target_resolution_failed: {error}"))?;
        if !self.bot_delivery.is_available(&target).await {
            return Err("bot_target_unavailable".to_string());
        }

        let params = history_request_params(group, limit, before);
        let started = tokio::time::Instant::now();
        let payload = self
            .bot_request
            .send_history_request(
                target.clone(),
                "chat.history",
                params.clone(),
                HISTORY_TIMEOUT_MS,
            )
            .await
            .map_err(|error| format!("request_failed: {error}"))?;

        self.visible_history_page(&target, params, payload, started, |rows| {
            convert_bot_history_messages(group, &[], source_bot, rows, requested_view_bot, viewer_human_uuid)
        }).await?.ok_or_else(|| "empty_messages".to_string())
    }

    async fn fetch_session_history_from_bot(
        &self,
        group: &Group,
        session_id: &str,
        source_bot: &str,
        session_participants: &[Participant],
        limit: u64,
        before: Option<u64>,
        requested_view_bot: Option<&str>,
        viewer_human_uuid: Option<&str>,
    ) -> Result<Vec<GroupMessage>, String> {
        let target = self
            .registry
            .resolve_delivery_target(source_bot)
            .await
            .map_err(|error| format!("target_resolution_failed: {error}"))?;
        if !self.bot_delivery.is_available(&target).await {
            return Err("bot_target_unavailable".to_string());
        }

        let is_legacy_session = session_id.ends_with(":00000000");
        let protocol_version = self.registry.get_protocol_version(source_bot).await;

        let params_list = session_history_request_params(
            session_id,
            &group.id,
            is_legacy_session,
            protocol_version,
            limit,
            before,
        );

        for params in params_list {
            let started = tokio::time::Instant::now();
            let payload = match self
                .bot_request
                .send_history_request(target.clone(), "chat.history", params.clone(), HISTORY_TIMEOUT_MS)
                .await
            {
                Ok(payload) => payload,
                Err(error) => {
                    tracing::warn!(
                        group_id = %group.id,
                        session_id = %session_id,
                        source_bot = %source_bot,
                        error = %error,
                        "session_history: chat.history request failed, trying next params"
                    );
                    continue;
                }
            };

            if let Some(messages) = self.visible_history_page(&target, params, payload, started, |rows| {
                convert_bot_history_messages(group, session_participants, source_bot, rows,
                    requested_view_bot, viewer_human_uuid)
            }).await? {
                return Ok(messages);
            }
        }

        Err("empty_messages".to_string())
    }

    // A private notice can consume the entire Provider window. Keep its timestamp
    // internal and look for a public cursor on the same source and wire session.
    // None means the original wire session was empty, so v3 fallback still applies.
    async fn visible_history_page(
        &self,
        target: &BotDeliveryTarget,
        mut params: Value,
        mut payload: Value,
        started: tokio::time::Instant,
        project: impl Fn(&[Value]) -> (Vec<GroupMessage>, bool),
    ) -> Result<Option<Vec<GroupMessage>>, String> {
        const MAX_REFILLS: usize = 2;
        let limit = params["limit"].as_u64().filter(|n| (1..=BOT_HISTORY_LIMIT_CAP).contains(n))
            .ok_or_else(|| "invalid_history_request_limit".to_string())?;
        let mut size = limit;
        let deadline = started + std::time::Duration::from_millis(HISTORY_TIMEOUT_MS);
        let mut previous_boundary = None;
        for refill in 0..=MAX_REFILLS {
            let raw = payload["messages"].as_array().ok_or_else(|| "invalid_payload_missing_messages".to_string())?;
            if raw.is_empty() {
                return Ok((refill > 0).then(Vec::new));
            }
            let before = params["before"].as_u64();
            let (mut messages, hidden) = project(raw);
            messages.retain(|m| before.is_none_or(|at| m.timestamp < at));
            if !messages.is_empty() {
                if refill > 0 && messages.len() > limit as usize {
                    // The expanded window can be ascending or descending. Select
                    // the nearest public rows, then restore the Provider's order.
                    let mut ordered: Vec<_> = messages.into_iter().enumerate().collect();
                    ordered.sort_by_key(|(_, m)| std::cmp::Reverse(m.timestamp));
                    ordered.truncate(limit as usize);
                    ordered.sort_unstable_by_key(|(index, _)| *index);
                    messages = ordered.into_iter().map(|(_, m)| m).collect();
                }
                return Ok(Some(messages));
            }
            if !hidden || refill == MAX_REFILLS || payload["has_more"] == false { break; }
            let Some(oldest) = raw.iter().filter_map(|row| row["timestamp"].as_u64()).min() else { break; };
            if before.is_some_and(|at| oldest >= at) { break; }
            // Overlap the boundary once to retain public rows sharing its
            // timestamp. A repeated boundary must advance strictly on retry.
            let overlap = size < BOT_HISTORY_LIMIT_CAP && previous_boundary != Some(oldest);
            let next = oldest.saturating_add(u64::from(overlap));
            if next == 0 { break; }
            previous_boundary = Some(oldest);
            params["before"] = next.into();
            size = (size * 2).clamp(32, BOT_HISTORY_LIMIT_CAP);
            params["limit"] = size.into();
            let remaining = HISTORY_TIMEOUT_MS.saturating_sub(started.elapsed().as_millis() as u64);
            if remaining == 0 { break; }
            let request = self.bot_request.send_history_request(target.clone(), "chat.history", params.clone(), remaining);
            payload = tokio::time::timeout_at(deadline, request).await
                .map_err(|_| "history_refill_timeout".to_string())?
                .map_err(|error| format!("request_failed: {error}"))?;
        }
        Ok(Some(Vec::new()))
    }
}

fn history_request_params(
    group: &Group,
    limit: u64,
    before: Option<u64>,
) -> Value {
    let mut params = serde_json::Map::new();
    params.insert("session_key".to_string(), Value::String(group.id.clone()));
    params.insert("bcs_group_id".to_string(), Value::String(group.id.clone()));
    let outbound_limit = if limit == UNBOUNDED_HISTORY_LIMIT {
        BOT_HISTORY_LIMIT_CAP
    } else {
        limit.min(BOT_HISTORY_LIMIT_CAP)
    };
    params.insert(
        "limit".to_string(),
        Value::Number(serde_json::Number::from(outbound_limit)),
    );
    if let Some(before) = before {
        params.insert(
            "before".to_string(),
            Value::Number(serde_json::Number::from(before)),
        );
    }
    Value::Object(params)
}

fn resolve_history_source_bots<'a>(
    group: &'a Group,
    requested_view_bot: Option<&'a str>,
) -> Result<Vec<&'a str>, GroupUseCaseError> {
    let Some(view_bot_id) = requested_view_bot else {
        return Ok(vec![group.driver_bot.as_str()]);
    };

    let Some(participant) = group.get_participant(view_bot_id) else {
        return Err(GroupUseCaseError::Service(ServiceError::InvalidOperation {
            message: format!(
                "view_bot_id '{}' is not a participant in group '{}'",
                view_bot_id, group.id
            ),
            request_id: None,
        }));
    };

    if !participant.is_bot() {
        return Ok(vec![group.driver_bot.as_str()]);
    }

    let mut sources = vec![view_bot_id];
    if view_bot_id != group.driver_bot {
        sources.push(group.driver_bot.as_str());
    }
    Ok(sources)
}

/// Resolve which bots to query for session message history.
/// Unlike group history, session history considers session participants
/// in addition to group participants for source bot selection.
fn resolve_session_history_source_bots<'a>(
    group: &'a Group,
    requested_view_bot: Option<&'a str>,
    session_participants: &'a [Participant],
) -> Result<Vec<&'a str>, GroupUseCaseError> {
    fn push_unique<'a>(sources: &mut Vec<&'a str>, bot_id: &'a str) {
        if !sources.contains(&bot_id) {
            sources.push(bot_id);
        }
    }

    fn append_bot_sources<'a>(sources: &mut Vec<&'a str>, participants: &'a [Participant]) {
        for p in participants {
            if p.is_bot() {
                push_unique(sources, &p.bot_uuid);
            }
        }
    }

    let lead = session_participants
        .iter()
        .find(|p| p.is_bot() && p.role == group.group_strategy.lead_role())
        .or_else(|| session_participants.iter().find(|p| p.is_bot()))
        .or_else(|| {
            group
                .participants
                .iter()
                .find(|p| p.is_bot() && p.role == group.group_strategy.lead_role())
        })
        .map(|p| p.bot_uuid.as_str())
        .unwrap_or(group.driver_bot.as_str());

    let Some(view_bot_id) = requested_view_bot else {
        let mut sources = Vec::new();
        push_unique(&mut sources, lead);
        append_bot_sources(&mut sources, session_participants);
        append_bot_sources(&mut sources, &group.participants);
        return Ok(sources);
    };

    // View bot must be a participant in the group or session
    let participant = group.get_participant(view_bot_id).or_else(|| {
        session_participants
            .iter()
            .find(|p| p.bot_uuid == view_bot_id)
    });

    let Some(participant) = participant else {
        // Human viewers may not be listed as participants; fall back to all bot sources.
        if view_bot_id.starts_with("human_") {
            let mut sources = Vec::new();
            push_unique(&mut sources, lead);
            append_bot_sources(&mut sources, session_participants);
            append_bot_sources(&mut sources, &group.participants);
            return Ok(sources);
        }
        return Err(GroupUseCaseError::Service(ServiceError::InvalidOperation {
            message: format!(
                "view_bot_id '{}' is not a participant in group '{}'",
                view_bot_id, group.id
            ),
            request_id: None,
        }));
    };

    if !participant.is_bot() {
        let mut sources = Vec::new();
        push_unique(&mut sources, lead);
        append_bot_sources(&mut sources, session_participants);
        append_bot_sources(&mut sources, &group.participants);
        return Ok(sources);
    }

    let mut sources = Vec::new();
    push_unique(&mut sources, view_bot_id);
    if view_bot_id != lead {
        push_unique(&mut sources, lead);
    }
    append_bot_sources(&mut sources, session_participants);
    append_bot_sources(&mut sources, &group.participants);
    Ok(sources)
}

/// Build session-specific request params for `chat.history`.
/// Unlike group history (which always uses group_id as session_key),
/// session history uses protocol-version-aware wire keys:
/// - Legacy sessions (`{group_id}:00000000`): use `group_id` as session_key
/// - Protocol v3+: try `group_id` + `bcs_session_id` first, then fall back to `session_id`
/// - Protocol v2: use `session_id` as session_key
fn session_history_request_params(
    session_id: &str,
    group_id: &str,
    is_legacy_session: bool,
    protocol_version: u32,
    limit: u64,
    before: Option<u64>,
) -> Vec<Value> {
    let outbound_limit = if limit == UNBOUNDED_HISTORY_LIMIT {
        BOT_HISTORY_LIMIT_CAP
    } else {
        limit.min(BOT_HISTORY_LIMIT_CAP)
    };

    let build_params = |session_key: &str, bcs_session_id: Option<&str>| -> Value {
        let mut map = serde_json::Map::new();
        map.insert("session_key".to_string(), Value::String(session_key.to_string()));
        map.insert("bcs_group_id".to_string(), Value::String(group_id.to_string()));
        if let Some(sid) = bcs_session_id {
            map.insert("bcs_session_id".to_string(), Value::String(sid.to_string()));
        }
        map.insert(
            "limit".to_string(),
            Value::Number(serde_json::Number::from(outbound_limit)),
        );
        if let Some(before) = before {
            map.insert(
                "before".to_string(),
                Value::Number(serde_json::Number::from(before)),
            );
        }
        Value::Object(map)
    };

    if is_legacy_session {
        return vec![build_params(group_id, None)];
    }

    if protocol_version >= 3 {
        return vec![
            build_params(group_id, Some(session_id)),
            build_params(session_id, None),
        ];
    }

    vec![build_params(session_id, None)]
}

fn apply_window(messages: Vec<GroupMessage>, limit: u64, before: Option<u64>) -> Vec<GroupMessage> {
    messages
        .into_iter()
        .filter(|message| before.map_or(true, |before| message.timestamp < before))
        .take(limit as usize)
        .collect()
}

fn next_before_from_messages(messages: &[GroupMessage]) -> Option<u64> {
    messages.iter().map(|message| message.timestamp).min()
}

#[cfg(test)]
mod tests {
    use super::*;

    // --- Session history request params tests ---

    #[test]
    fn session_history_request_params_for_v2_uses_session_id_as_wire_key() {
        let params = session_history_request_params(
            "group-1:abcdef12",
            "group-1",
            false,
            2,
            100,
            None,
        );
        assert_eq!(params.len(), 1);
        assert_eq!(params[0]["session_key"], "group-1:abcdef12");
    }

    #[test]
    fn session_history_request_params_for_v3_sends_explicit_session_and_fallback_key() {
        let params = session_history_request_params(
            "group-1:abcdef12",
            "group-1",
            false,
            3,
            100,
            None,
        );
        assert_eq!(params.len(), 2);
        assert_eq!(params[0]["session_key"], "group-1");
        assert_eq!(params[0]["bcs_session_id"], "group-1:abcdef12");
        assert_eq!(params[1]["session_key"], "group-1:abcdef12");
    }

    #[test]
    fn session_history_request_params_for_legacy_session_uses_group_id_only() {
        let params = session_history_request_params(
            "group-1:00000000",
            "group-1",
            true,
            3,
            100,
            None,
        );
        assert_eq!(params.len(), 1);
        assert_eq!(params[0]["session_key"], "group-1");
        assert!(params[0].get("bcs_session_id").is_none());
    }

    #[test]
    fn session_history_request_params_includes_limit_and_before() {
        let params = session_history_request_params(
            "group-1:abcdef12",
            "group-1",
            false,
            2,
            50,
            Some(12345),
        );
        assert_eq!(params[0]["limit"], 50);
        assert_eq!(params[0]["before"], 12345);
    }
}
