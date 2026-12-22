use super::*;

#[derive(Debug, Serialize)]
struct GroupListOutput {
    items: Vec<serde_json::Value>,
    offset: u64,
    returned: u64,
    total: u64,
    has_more: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    next_offset: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    next_command: Option<String>,
}

#[derive(Subcommand)]
pub(super) enum GroupContextCommands {
    /// Add a new active context.
    Add {
        #[arg(long)]
        group_id: Option<String>,
        #[arg(long)]
        session_id: Option<String>,
        #[arg(long)]
        round_id: Option<String>,
        #[arg(long)]
        name: String,
        #[arg(long)]
        scope_level: String,
        #[arg(long)]
        content: String,
        #[arg(long, default_value = r#"{"userIds":[]}"#)]
        visible_to: String,
        #[arg(long)]
        collect_from: Option<String>,
        #[arg(long)]
        valid_from: Option<String>,
        #[arg(long)]
        valid_to: Option<String>,
    },
    /// Supersede the active context version.
    Update {
        #[arg(long)]
        group_id: Option<String>,
        #[arg(long)]
        session_id: Option<String>,
        #[arg(long)]
        round_id: Option<String>,
        #[arg(long)]
        name: String,
        #[arg(long)]
        scope_level: String,
        #[arg(long)]
        content: Option<String>,
        #[arg(long)]
        visible_to: Option<String>,
        #[arg(long)]
        collect_from: Option<String>,
        /// Owner actor ids transferred to the new active version.
        #[arg(long)]
        owners: Option<String>,
        #[arg(long)]
        valid_from: Option<String>,
        #[arg(long)]
        valid_to: Option<String>,
        #[arg(long)]
        change_reason: String,
    },
    /// List visible or writable active contexts.
    List {
        #[arg(long)]
        group_id: Option<String>,
        #[arg(long)]
        session_id: Option<String>,
        #[arg(long)]
        round_id: Option<String>,
        /// Scope level filter. Repeat to pass multiple levels.
        #[arg(long = "scope-level")]
        scope_level: Vec<String>,
        /// Scope level filters as a comma-separated list, e.g. group,session.
        #[arg(long = "scope-levels", value_delimiter = ',')]
        scope_levels: Vec<String>,
    },
    /// Get visible active contexts ordered round/session/group.
    Get {
        #[arg(long)]
        group_id: Option<String>,
        #[arg(long)]
        session_id: Option<String>,
        #[arg(long)]
        round_id: Option<String>,
        #[arg(long)]
        name: String,
        /// Scope level filter. Repeat to pass multiple levels.
        #[arg(long = "scope-level")]
        scope_level: Vec<String>,
        /// Scope level filters as a comma-separated list, e.g. group,session.
        #[arg(long = "scope-levels", value_delimiter = ',')]
        scope_levels: Vec<String>,
        #[arg(long, default_value_t = 3)]
        limit: u32,
    },
}

pub(super) fn apply_group_participant_tags(
    participants: &mut Vec<bcs_protocol::ParticipantInfo>,
    lead_bot: &str,
    lead_role: Option<&str>,
    values: &[String],
) -> Result<()> {
    for value in values {
        let (raw_bot_id, raw_tag) = value.split_once('=').ok_or_else(|| {
            anyhow!(
                "Invalid --participant-tag '{}'; expected BOT_UUID=TAG",
                value
            )
        })?;
        let bot_id = raw_bot_id.trim();
        let tag = raw_tag.trim();
        if bot_id.is_empty() || tag.is_empty() {
            return Err(anyhow!(
                "Invalid --participant-tag '{}'; bot UUID and tag must not be empty",
                value
            ));
        }
        if bot_id == lead_bot
            && !participants
                .iter()
                .any(|participant| participant.bot_uuid == lead_bot)
        {
            participants.insert(
                0,
                bcs_protocol::ParticipantInfo {
                    bot_uuid: lead_bot.to_string(),
                    role: lead_role.map(str::to_string),
                    tags: Vec::new(),
                    message_view_scope: None,
                },
            );
        }
        let participant = participants
            .iter_mut()
            .find(|participant| participant.bot_uuid == bot_id)
            .ok_or_else(|| {
                anyhow!(
                    "Invalid --participant-tag '{}'; bot '{}' is not a group participant",
                    value,
                    bot_id
                )
            })?;
        participant.tags.push(tag.to_string());
    }
    Ok(())
}

pub(super) fn parse_group_context_policy(raw: &str, flag: &str) -> Result<serde_json::Value> {
    let value: serde_json::Value =
        serde_json::from_str(raw).map_err(|error| anyhow!("Invalid --{} JSON: {}", flag, error))?;
    if !value.is_object() {
        return Err(anyhow!("--{} must be a JSON object", flag));
    }
    Ok(value)
}

pub(super) fn parse_group_context_owners(raw: &str) -> Result<serde_json::Value> {
    let value = parse_group_context_policy(raw, "owners")?;
    let invalid_shape =
        || anyhow!("--owners must be a JSON object containing a non-empty userIds array");
    let user_ids = value
        .get("userIds")
        .and_then(serde_json::Value::as_array)
        .ok_or_else(invalid_shape)?;
    if user_ids.is_empty() {
        return Err(anyhow!("--owners.userIds must not be empty"));
    }
    if user_ids
        .iter()
        .any(|user_id| user_id.as_str().is_none_or(|value| value.trim().is_empty()))
    {
        return Err(anyhow!(
            "--owners.userIds must contain non-empty string actor ids"
        ));
    }
    Ok(value)
}

pub(super) fn group_context_query(
    group_id: Option<&str>,
    session_id: Option<&str>,
    round_id: Option<&str>,
) -> Vec<(String, String)> {
    let mut query = Vec::new();
    if let Some(value) = group_id {
        if !value.is_empty() {
            query.push(("groupId".to_string(), value.to_string()));
        }
    }
    if let Some(value) = session_id {
        query.push(("sessionId".to_string(), value.to_string()));
    }
    if let Some(value) = round_id {
        query.push(("roundId".to_string(), value.to_string()));
    }
    query
}

pub(super) fn group_context_insert_optional_string(
    body: &mut serde_json::Map<String, serde_json::Value>,
    key: &str,
    value: Option<String>,
) {
    if let Some(value) = value {
        body.insert(key.to_string(), serde_json::Value::String(value));
    }
}

pub(super) fn group_context_insert_optional_timestamp(
    body: &mut serde_json::Map<String, serde_json::Value>,
    key: &str,
    value: Option<String>,
) {
    if let Some(value) = value {
        if let Ok(n) = value.parse::<i64>() {
            body.insert(
                key.to_string(),
                serde_json::Value::Number(serde_json::value::Number::from(n)),
            );
        } else {
            body.insert(key.to_string(), serde_json::Value::String(value));
        }
    }
}

pub(super) fn resolve_group_context_scope_levels(
    scope_level: Vec<String>,
    scope_levels: Vec<String>,
) -> Result<Vec<String>> {
    if !scope_level.is_empty() && !scope_levels.is_empty() {
        return Err(anyhow!(
            "--scope-level and --scope-levels cannot be used together"
        ));
    }
    if scope_levels.is_empty() {
        Ok(scope_level)
    } else {
        Ok(scope_levels)
    }
}

pub(super) fn group_context_add_body(
    name: String,
    scope_level: String,
    content: String,
    visible_to: String,
    collect_from: Option<String>,
    valid_from: Option<String>,
    valid_to: Option<String>,
) -> Result<serde_json::Value> {
    let mut body = serde_json::Map::new();
    body.insert("name".to_string(), serde_json::Value::String(name));
    body.insert(
        "scope_level".to_string(),
        serde_json::Value::String(scope_level),
    );
    body.insert("content".to_string(), serde_json::Value::String(content));
    body.insert(
        "visible_to".to_string(),
        parse_group_context_policy(&visible_to, "visible-to")?,
    );
    if let Some(collect_from) = collect_from {
        body.insert(
            "collect_from".to_string(),
            parse_group_context_policy(&collect_from, "collect-from")?,
        );
    }
    group_context_insert_optional_timestamp(&mut body, "valid_from", valid_from);
    group_context_insert_optional_timestamp(&mut body, "valid_to", valid_to);
    Ok(serde_json::Value::Object(body))
}

pub(super) fn group_context_update_body(
    name: String,
    scope_level: String,
    content: Option<String>,
    visible_to: Option<String>,
    collect_from: Option<String>,
    owners: Option<String>,
    valid_from: Option<String>,
    valid_to: Option<String>,
    change_reason: Option<String>,
) -> Result<serde_json::Value> {
    let mut body = serde_json::Map::new();
    body.insert("name".to_string(), serde_json::Value::String(name));
    body.insert(
        "scope_level".to_string(),
        serde_json::Value::String(scope_level),
    );
    group_context_insert_optional_string(&mut body, "content", content);
    if let Some(visible_to) = visible_to {
        body.insert(
            "visible_to".to_string(),
            parse_group_context_policy(&visible_to, "visible-to")?,
        );
    }
    if let Some(collect_from) = collect_from {
        body.insert(
            "collect_from".to_string(),
            parse_group_context_policy(&collect_from, "collect-from")?,
        );
    }
    if let Some(owners) = owners {
        body.insert("owners".to_string(), parse_group_context_owners(&owners)?);
    }
    group_context_insert_optional_timestamp(&mut body, "valid_from", valid_from);
    group_context_insert_optional_timestamp(&mut body, "valid_to", valid_to);
    group_context_insert_optional_string(&mut body, "change_reason", change_reason);
    Ok(serde_json::Value::Object(body))
}

impl CliContext {
    pub(super) async fn group_context(&self, auth: Option<String>, command: GroupContextCommands) -> Result<()> {
        let client = self.client(auth.as_deref())?;
        let (operation, group_id, session_id, round_id, body) = match command {
            GroupContextCommands::Add {
                group_id,
                session_id,
                round_id,
                name,
                scope_level,
                content,
                visible_to,
                collect_from,
                valid_from,
                valid_to,
            } => (
                "add",
                group_id,
                session_id,
                round_id,
                group_context_add_body(
                    name,
                    scope_level,
                    content,
                    visible_to,
                    collect_from,
                    valid_from,
                    valid_to,
                )?,
            ),
            GroupContextCommands::Update {
                group_id,
                session_id,
                round_id,
                name,
                scope_level,
                content,
                visible_to,
                collect_from,
                owners,
                valid_from,
                valid_to,
                change_reason,
            } => (
                "update",
                group_id,
                session_id,
                round_id,
                group_context_update_body(
                    name,
                    scope_level,
                    content,
                    visible_to,
                    collect_from,
                    owners,
                    valid_from,
                    valid_to,
                    Some(change_reason),
                )?,
            ),
            GroupContextCommands::List {
                group_id,
                session_id,
                round_id,
                scope_level,
                scope_levels,
            } => {
                let resolved_scope_levels =
                    resolve_group_context_scope_levels(scope_level, scope_levels)?;
                (
                    "list",
                    group_id,
                    session_id,
                    round_id,
                    json!({"scope_levels": if resolved_scope_levels.is_empty() { json!(null) } else { json!(resolved_scope_levels) }}),
                )
            }
            GroupContextCommands::Get {
                group_id,
                session_id,
                round_id,
                name,
                scope_level,
                scope_levels,
                limit,
            } => {
                let resolved_scope_levels =
                    resolve_group_context_scope_levels(scope_level, scope_levels)?;
                (
                    "get",
                    group_id,
                    session_id,
                    round_id,
                    json!({"name": name, "scope_levels": if resolved_scope_levels.is_empty() { json!(null) } else { json!(resolved_scope_levels) }, "limit": limit}),
                )
            }
        };
        let query = group_context_query(
            group_id.as_deref(),
            session_id.as_deref(),
            round_id.as_deref(),
        );
        let query_refs = query
            .iter()
            .map(|(key, value)| (key.as_str(), value.as_str()))
            .collect::<Vec<_>>();
        let result = client
            .group_context_request(operation, &query_refs, body)
            .await?;
        println!("{}", serde_json::to_string(&result)?);
        Ok(())
    }
}

impl CliContext {
    pub(super) async fn get_group(&self, token_arg: Option<String>, id: String) -> Result<()> {
        let debug = self.debug;
        let client = self.client(token_arg.as_deref())?;
        debug_request!(debug, "GET", &format!("/groups/{}", &id), json!({}));
        let group = client.get_group(&id).await?;
        debug_response!(debug, "200", &group);
        if self.json {
            println!("{}", serde_json::to_string(&group)?);
        } else {
            println!("Group: {}", serde_json::to_string_pretty(&group)?);
        }
        Ok(())
    }
}

impl CliContext {
    pub(super) async fn fuse(&self, token_arg: Option<String>, group: String, question: String, participants: String, focus: Option<String>) -> Result<()> {
        let debug = self.debug;
        let client = self.client(token_arg.as_deref())?;
        let participants: Vec<String> = participants
            .split(',')
            .map(|s| s.trim().to_string())
            .collect();
        debug_request!(
            debug,
            "POST",
            &format!("/groups/{}/fuse", &group),
            json!({
                "question": &question,
                "participants": &participants,
                "focus": &focus
            })
        );
        let result = client
            .fuse_context_with_focus(&group, &question, participants, focus.as_deref())
            .await?;
        debug_response!(
            debug,
            "200",
            json!({
                "perspectives": &result.perspectives.len(),
                "conflicts": &result.conflicts.len(),
                "recommendation": &result.recommendation
            })
        );
        println!("Fusion result:");
        println!("{}", serde_json::to_string_pretty(&result)?);
        Ok(())
    }
}

impl CliContext {
    pub(super) async fn list_groups(&self, token_arg: Option<String>, batch_size: u64, start_offset: u64, all: bool) -> Result<()> {
        let debug = self.debug;
        let structured_mode = self.structured_mode;
        let client = self.client(token_arg.as_deref())?;
        if batch_size == 0 {
            return Err(anyhow!("Batch size must be greater than 0"));
        }
        let mut offset = start_offset;
        let mut groups = Vec::new();
        let mut actor_id = None;
        let (next_offset, total) = loop {
            debug_request!(
                debug,
                "GET",
                "/groups/my",
                json!({
                    "offset": offset,
                    "limit": batch_size,
                })
            );
            let page = client.list_my_groups(offset, batch_size).await?;
            if page.offset != offset {
                return Err(anyhow!(
                    "Invalid current actor groups pagination response: requested offset={}, received offset={}",
                    offset,
                    page.offset
                ));
            }
            if page.actor_id.trim().is_empty() {
                return Err(anyhow!(
                    "Current actor groups response did not identify the authenticated actor"
                ));
            }
            if let Some(current_actor_id) = actor_id.as_deref() {
                if current_actor_id != page.actor_id {
                    return Err(anyhow!(
                        "Current actor changed during pagination: expected {}, received {}",
                        current_actor_id,
                        page.actor_id
                    ));
                }
            } else {
                actor_id = Some(page.actor_id.clone());
            }
            let page_groups = page.items;
            let total = page.total;
            let page_returned = page_groups.len() as u64;
            if page_returned == 0 && offset < total {
                return Err(anyhow!(
                    "Current actor groups pagination made no progress at offset {} while total is {}",
                    offset,
                    total
                ));
            }
            groups.extend(page_groups);
            let next_offset = offset.saturating_add(page_returned);
            if !all || page_returned == 0 || next_offset >= total {
                break (next_offset, total);
            }
            offset = next_offset;
        };
        let actor_id = actor_id.ok_or_else(|| {
            anyhow!("Current actor groups response did not identify the authenticated actor")
        })?;
        let returned = groups.len() as u64;
        let has_more = !all && returned > 0 && next_offset < total;
        let next_offset = if has_more { Some(next_offset) } else { None };
        let next_command = next_offset.map(|next_offset| {
            format!(
                "bcs-cli list-groups --offset {} --batch-size {}",
                next_offset, batch_size
            )
        });
        let output = GroupListOutput {
            items: groups,
            offset: start_offset,
            returned,
            total,
            has_more,
            next_offset,
            next_command,
        };
        debug_response!(debug, "200", &output);
        if structured_mode {
            println!("{}", serde_json::to_string(&output)?);
        } else {
            println!(
                "Groups for current actor {} ({}/{}):",
                actor_id, returned, total
            );
            for group in &output.items {
                let id = group
                    .get("id")
                    .or_else(|| group.get("group_id"))
                    .and_then(|v| v.as_str())
                    .unwrap_or("unknown");
                let mode = group
                    .get("mode")
                    .or_else(|| group.get("group_strategy"))
                    .or_else(|| group.get("group_kind"))
                    .and_then(|v| v.as_str())
                    .unwrap_or("unknown");
                let driver = group
                    .get("driver_bot")
                    .or_else(|| group.get("coordinator_bot"))
                    .and_then(|v| v.as_str())
                    .unwrap_or("unknown");
                println!("  - {} [{}] driver={}", id, mode, driver);
            }
            println!("Has more: {}", output.has_more);
            if let Some(next_command) = output.next_command.as_deref() {
                println!("Next: {}", next_command);
            }
        }
        Ok(())
    }
}

impl CliContext {
    pub(super) async fn add_member(&self, token_arg: Option<String>, group: String, bot_uuid: String) -> Result<()> {
        let debug = self.debug;
        let client = self.client(token_arg.as_deref())?;
        debug_request!(
            debug,
            "POST",
            &format!("/groups/{}/members", &group),
            json!({
                "bot_uuid": &bot_uuid,
            })
        );
        let result = client.add_group_member(&group, &bot_uuid).await?;
        debug_response!(debug, "200", &result);
        println!("✓ Member added to group:");
        println!("  Group: {}", group);
        println!("  Bot: {}", bot_uuid);
        if let Some(role) = result
            .get("member")
            .and_then(|member| member.get("role"))
            .and_then(|role| role.as_str())
        {
            println!("  Role: {}", role);
        }
        Ok(())
    }
}
