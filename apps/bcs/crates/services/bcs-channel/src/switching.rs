//! Explicit group routes borrow a running chat. The original mapping remains
//! the sole lifecycle owner and is restored by removing the override.
use super::*;

const DENIED: &str = "无法切换，请检查会话状态、成员身份和切换权限。";
const BUSY: &str = "会话正在处理任务或重置，请稍后重试。";
const INVALID: &str = "当前路由不可用，请联系管理员或使用 /switch default。";

pub(super) enum Selection {
    Default,
    Reply(String),
    Borrowed { session_id: String, group_id: String, collaboration: bool },
}

fn present(session: &Session, actor: &str) -> bool {
    session.participants.iter().any(|p| p.is_human() && p.bot_uuid == actor
        && p.effective_mode() == ParticipantMode::Present)
}

fn key(binding: &ChannelBinding, msg: &InboundMessage, now: u64) -> ConversationSessionMap {
    let personal = binding.group_chat_scope != Some(GroupChatScope::ConversationShared);
    ConversationSessionMap {
        binding_id: binding.id.clone(),
        im_conversation_id: msg.im_conversation_id.clone(),
        im_conversation_type: msg.conversation_type.clone(),
        session_scope: if personal { SessionScope::PerSender } else { SessionScope::Conversation },
        im_user_id: personal.then(|| msg.im_user_id.clone()),
        bcs_session_id: String::new(),
        last_active_at: now,
    }
}

// Reconstruct the controlling user on every read. Shared mappings deliberately
// carry no sender, so only the authenticated Binding creator can manage them.
fn route_operator<'a>(binding: &'a ChannelBinding, map: &'a ConversationSessionMap) -> Option<&'a str> {
    match (map.session_scope, map.im_user_id.as_deref()) {
        (SessionScope::Conversation, None) => binding.created_by.as_deref(),
        (SessionScope::PerSender, Some(sender)) => Some(sender),
        _ => None,
    }.filter(|id| !id.trim().is_empty())
}

impl BcsChannelService {
    pub(super) async fn route_still_current(
        &self, binding: &ChannelBinding, msg: &InboundMessage, expected: Option<&str>,
    ) -> Result<bool, ChannelUseCaseError> {
        let map = key(binding, msg, 0);
        let active = self.conversations.route(&map).await?;
        Ok(active.as_ref().map(|m| m.bcs_session_id.as_str()) == expected)
    }

    // Recheck the operator, Session and live Group on ingress and delivery.
    pub(super) fn route_allowed(
        &self, binding: &ChannelBinding, map: &ConversationSessionMap,
        session: &Session, group: &Group,
    ) -> Result<bool, ChannelUseCaseError> {
        let BindingTarget::Bot { bot_id } = &binding.target else { return Ok(false) };
        if binding.env != self.env || binding.status != BindingStatus::Active
            || map.binding_id != binding.id || map.im_conversation_type != "2"
            || map.bcs_session_id != session.id || session.group_id != group.id
            || (binding.group_chat_scope == Some(GroupChatScope::ConversationShared))
                != (map.session_scope == SessionScope::Conversation)
            || session.env.as_deref().is_some_and(|e| e != self.env)
            || session.status != SessionStatus::Running || session.session_kind != SessionKind::Chat
            || group.status != bcs_domain::GroupStatus::Active || group.group_kind != GroupKind::Normal
            || group.group_strategy == GroupStrategy::StateMachine
            || binding.config.get(GROUP_CHAT_NEW_SESSION_CONFIG).and_then(|v| v.as_bool()) == Some(true)
            || self.provider_for(&binding.channel_type)?.requires_caller_execution(&binding.config).map_err(provider_error)?
        {
            return Ok(false);
        }
        let member = |p: &Participant| p.is_bot() && p.bot_uuid == *bot_id;
        if !group.participants.iter().any(member) || !session.participants.iter().any(member) {
            return Ok(false);
        }
        let Some(operator) = route_operator(binding, map) else { return Ok(false) };
        let actor = human_actor_id(operator);
        if !present(session, &actor) { return Ok(false); }
        if let Some(channel) = session.meta.as_ref().and_then(|m| m.get("channel")) {
            let Some(source) = self.channel_route_from_session_meta(session) else { return Ok(false) };
            let principal = match &map.im_user_id {
                Some(user) => format!("{}:{}:{}", binding.channel_type, map.im_conversation_id, user),
                None => format!("{}:{}", binding.channel_type, map.im_conversation_id),
            };
            if channel["source"] != binding.channel_type || source.binding_id != map.binding_id
                || source.im_conversation_id != map.im_conversation_id || source.im_conversation_type != "2"
                || source.session_scope != map.session_scope || source.im_user_id != map.im_user_id
                || session.caller_principal.as_deref() != Some(principal.as_str())
                || (group.id != channel_owned_group_id(&binding.channel_type, GroupKind::Normal, &binding.id)?
                    && group.id != legacy_channel_owned_group_id(&binding.channel_type, &binding.id))
            {
                return Ok(false);
            }
            return Ok(true);
        }
        // A collaboration must have been created by the operator personally.
        Ok(session.created_by.as_ref() == Some(&actor)
            && session.caller_principal.as_ref() == Some(&actor))
    }

    async fn load_route(
        &self, binding: &ChannelBinding, map: &ConversationSessionMap,
    ) -> Result<Option<Session>, ChannelUseCaseError> {
        let Some(session) = self.sessions.try_get(&map.bcs_session_id).await? else { return Ok(None) };
        let Some(group) = self.groups.try_get(&session.group_id).await? else { return Ok(None) };
        if !self.route_allowed(binding, map, &session, &group)? { return Ok(None); }
        if self.channel_route_from_session_meta(&session).is_none() {
            // web_send projects the Session's members before checking Caller.
            // Collaboration routes cannot carry a single Bot's Caller identity.
            let mut bots: Vec<_> = session.participants.iter().filter(|p| p.is_bot())
                .map(|p| p.bot_uuid.clone()).collect();
            if !bots.contains(&group.driver_bot) { bots.push(group.driver_bot.clone()); }
            if !self.message_flow.supports_channel_collaboration(&bots).await? {
                return Ok(None);
            }
        }
        Ok(Some(session))
    }

    pub(super) async fn select_route(
        &self, binding: &ChannelBinding, msg: &InboundMessage, verified: bool,
    ) -> Result<Selection, ChannelUseCaseError> {
        use Selection::*;
        if msg.conversation_type != "2" {
            return Ok(Default);
        }
        let mut parts = msg.text.split_whitespace();
        let verb = parts.next().unwrap_or("");
        let command = matches!(verb, "/switch" | "/session");
        if !matches!(binding.target, BindingTarget::Bot { .. }) {
            return Ok(if command { Reply("仅直连机器人的群聊支持切换。".into()) } else { Default });
        }
        let mut map = key(binding, msg, (self.now_ms)());
        let current = self.conversations.route(&map).await?;
        if !command && current.is_none() { return Ok(Default); }
        if !verified || !msg.is_at_bot { return Ok(Reply(DENIED.into())); }
        let user = msg.im_user_id.as_str();
        if !command {
            if commands::parse_channel_command(&msg.text).is_some() {
                return Ok(Reply("请先使用 /switch default 恢复默认会话再执行此命令。".into()));
            }
            let Some(route) = current else { return Ok(Default) };
            let Some(session) = self.load_route(binding, &route).await? else {
                return Ok(Reply(INVALID.into()));
            };
            if !present(&session, &human_actor_id(user)) { return Ok(Reply(DENIED.into())); }
            return Ok(Borrowed {
                collaboration: self.channel_route_from_session_meta(&session).is_none(),
                session_id: session.id, group_id: session.group_id,
            });
        }
        let original = self.conversations.get(&binding.id, &map.im_conversation_id,
            map.session_scope, map.im_user_id.as_deref()).await?;
        let previous = current.as_ref().map(|m| m.bcs_session_id.as_str());
        let active = previous.or_else(|| original.as_ref().map(|m| m.bcs_session_id.as_str()));
        let arg = parts.next();
        if verb == "/session" && arg.is_none() {
            if let Some(route) = &current {
                let Some(session) = self.load_route(binding, route).await? else {
                    return Ok(Reply(INVALID.into()));
                };
                if !present(&session, &human_actor_id(user)) { return Ok(Reply(DENIED.into())); }
                return Ok(Reply(format!("当前指定会话 {}（{}）", session.id, session.group_id)));
            }
            let id = match active {
                Some(id) if self.sessions.try_get(id).await?.is_some_and(|s| s.status == SessionStatus::Running) => id,
                _ => "尚未建立",
            };
            return Ok(Reply(format!("默认机器人会话 {id}")));
        }
        let Some(id) = arg.filter(|id| verb == "/switch" && parts.next().is_none() && id.len() <= 128) else {
            return Ok(Reply("用法 /session、/switch <session_id> 或 /switch default".into()));
        };
        if route_operator(binding, &map) != Some(user) {
            return Ok(Reply(DENIED.into()));
        }
        // The owned Session is already represented by the default mapping.
        let target = (id != "default" && original.as_ref().is_none_or(|m| m.bcs_session_id != id)).then_some(id);
        if let Some(id) = target {
            map.bcs_session_id = id.into();
            if self.load_route(binding, &map).await?.is_none()
                || !self.conversations.list_by_bcs_session(id).await?.is_empty()
            {
                return Ok(Reply(DENIED.into()));
            }
        }
        if previous == target { return Ok(Reply("当前已使用该路由。".into())); }
        let reset_key = commands::reset_conversation_key(&binding.id, &map.im_conversation_id,
            map.session_scope, map.im_user_id.as_deref());
        if self.session_reset_tracker.has_pending(&reset_key).await { return Ok(Reply(BUSY.into())); }
        let next = target.or_else(|| original.as_ref().map(|m| m.bcs_session_id.as_str()));
        for session_id in active.into_iter().chain(next) {
            if !self.session_reset_tracker.active_run_ids(session_id).await.is_empty() {
                return Ok(Reply(BUSY.into()));
            }
        }
        if !self.conversations.switch_route(&map, previous, target).await? {
            return Ok(Reply("路由已变化或会话已被占用，请重新查询。".into()));
        }
        info!(binding_id = %binding.id, conversation = %map.im_conversation_id,
            message_id = %msg.msg_id, ?previous, ?target, "channel session switched");
        Ok(Reply(match target {
            Some(id) => format!("已切换至会话 {id}"),
            None => "已恢复默认机器人会话。".into(),
        }))
    }
}
