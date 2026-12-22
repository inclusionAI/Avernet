use super::*;

pub(super) fn render_discover_result(
    result: &bcs_protocol::DiscoverBotsExtendedResponse,
    json_output: bool,
) -> Result<String> {
    if json_output {
        return Ok(serde_json::to_string_pretty(result)?);
    }

    let mut lines = vec![format!("Discovered {} bots:", result.count)];
    for bot in &result.bots {
        let name = bot.capabilities.name.as_deref().unwrap_or("unnamed");
        let vis = &bot.visibility;
        let friend_tag = match bot.is_friend {
            Some(true) => " ★friend",
            Some(false) | None => "",
        };
        let provider_tag = bot
            .provider_info
            .as_ref()
            .map(|provider| {
                format!(
                    " provider={}/{}",
                    provider.provider_name, provider.provider_id
                )
            })
            .unwrap_or_default();
        let agent_code_tag = bot
            .agent_code
            .as_ref()
            .map(|agent_code| format!(" agent_code={agent_code}"))
            .unwrap_or_default();
        lines.push(format!(
            "  - {} ({}) [{}]{}{}{}",
            bot.bot_uuid, name, vis, friend_tag, provider_tag, agent_code_tag
        ));
    }

    Ok(lines.join("\n"))
}

/// Parse skills input - supports JSON object array, JSON string array, and comma-separated format.
///
/// Examples:
/// - `[{"name":"sql","description":"SQL analysis"}]` → structured Skill objects
/// - `["sql","debug"]` → Skill objects with name only
/// - `"sql, debug"` → Skill objects with name only
pub(super) fn parse_skills_input(input: &str) -> Vec<bcs_protocol::Skill> {
    if let Ok(value) = serde_json::from_str::<serde_json::Value>(input) {
        if let Some(arr) = value.as_array() {
            let skills: Vec<bcs_protocol::Skill> = arr
                .iter()
                .filter_map(|v| match v {
                    serde_json::Value::String(s) => Some(bcs_protocol::Skill::new(s)),
                    serde_json::Value::Object(_) => serde_json::from_value(v.clone()).ok(),
                    _ => None,
                })
                .collect();
            if !skills.is_empty() {
                return skills;
            }
        }
    }
    input
        .split(',')
        .map(|s| bcs_protocol::Skill::new(s.trim()))
        .filter(|s| !s.name.is_empty())
        .collect()
}

impl CliContext {
    pub(super) async fn health(&self) -> Result<()> {
        let structured_mode = self.structured_mode;
        let bcs_url = &self.bcs_url;
        let bcs_cookie = &self.bcs_cookie;
        let oauth_headers = &self.oauth_headers;
        let mut client = BcsClient::new(bcs_url);
        if let Some(cookie) = bcs_cookie {
            client.set_cookie(cookie);
        }
        if let Some(headers) = oauth_headers {
            client.set_oauth_headers(headers.clone());
        }
        let healthy = match client.health_check().await {
            Ok(h) => h,
            Err(e) => {
                // Under structured_mode, a network/connection error must
                // surface as a structured JSON result (honoring the output
                // contract), not a raw traceback on stderr. Human mode
                // propagates the error unchanged.
                if structured_mode {
                    let result = StructuredResult {
                        status: "unhealthy".to_string(),
                        message: Some(format!("BCS health check failed: {}", e)),
                        ..Default::default()
                    };
                    emit_structured_result(&result);
                    std::process::exit(1);
                } else {
                    return Err(e);
                }
            }
        };
        if structured_mode {
            let result = StructuredResult {
                status: if healthy {
                    "healthy".to_string()
                } else {
                    "unhealthy".to_string()
                },
                message: Some(format!(
                    "BCS is {} at {}",
                    if healthy { "healthy" } else { "unhealthy" },
                    bcs_url
                )),
                ..Default::default()
            };
            emit_structured_result(&result);
            if !healthy {
                std::process::exit(1);
            }
        } else {
            if healthy {
                println!("✓ BCS is healthy at {}", bcs_url);
            } else {
                println!("✗ BCS health check failed");
                std::process::exit(1);
            }
        }
        Ok(())
    }

    pub(super) async fn connect(&self, token: Option<String>, bot_id: Option<String>) -> Result<()> {
        let debug = self.debug;
        let structured_mode = self.structured_mode;
        let bcs_url = &self.bcs_url;
        let bcs_cookie = &self.bcs_cookie;
        let oauth_headers = &self.oauth_headers;
        let mut client = BcsClient::new(bcs_url);
        if let Some(cookie) = bcs_cookie {
            client.set_cookie(cookie);
        }
        if let Some(headers) = oauth_headers {
            client.set_oauth_headers(headers.clone());
        }

        let caller = bcs_cli::CallerContext::from_env_with_token(token.as_deref())?;
        if caller.actor_id().is_some_and(|actor| bot_id.as_deref().is_some_and(|id| id != actor)) {
            anyhow::bail!("--bot-id must match BCN_ACTOR_BOT_ID when connecting");
        }
        client.set_actor_id(caller.actor_id())?;
        let selected = get_token(token.as_deref())?;
        let resolved_token = (!selected.is_empty()).then_some(selected);
        if let Some(token) = &resolved_token { client.set_token(token); }
        let bot_id = bot_id.or_else(|| caller.actor_id().map(str::to_owned));

        // If we found a session token and no bot_id override, warn the user
        // that this bot is already registered (will reconnect instead of creating new).
        let already_registered = resolved_token.is_some() && bot_id.is_none();

        let params = BotConnectParams {
            token: resolved_token,
            bot_id,
            protocol_version: Some(BCS_PROTOCOL_VERSION),
            client_kind: None,
        };

        debug_request!(
            debug,
            "POST",
            "/bots/connect",
            json!({
                "token": params.token.as_ref().map(|_| "***"),
                "bot_id": &params.bot_id
            })
        );

        let result = client.connect(params).await?;

        // Actor-scoped execution must not overwrite a shared session file.
        if caller.actor_id().is_none() {
            let session_bcs_url =
                normalize_bcs_ws_url(bcs_url).unwrap_or_else(|| bcs_url.clone());
            let session = SessionInfo {
                bot_uuid: Some(result.bot_uuid.clone()),
                token: result.token.clone(),
                bcs_url: Some(session_bcs_url),
                api_base_url: Some(bcs_url.clone()),
            };
            let session_path = get_optional_session_file_path();
            if let Some(path) = session_path {
                if let Some(parent) = path.parent() {
                    let _ = std::fs::create_dir_all(parent);
                }
                if let Err(e) = std::fs::write(
                    &path,
                    serde_json::to_string_pretty(&session).unwrap_or_default(),
                ) {
                    eprintln!("Warning: failed to save session to {:?}: {}", path, e);
                } else {
                    debug!("Session saved to {:?}", path);
                }
            }
        }

        debug_response!(
            debug,
            "200",
            json!({
                "is_new": result.is_new,
                "bot_uuid": &result.bot_uuid
            })
        );

        if structured_mode {
            println!("{}", serde_json::to_string(&result)?);
        } else {
            if already_registered && !result.is_new {
                println!("ℹ Bot already registered, reconnecting:");
            } else if result.is_new {
                println!("✓ New bot connected to BCS network:");
            } else {
                println!("✓ Bot reconnected to BCS network:");
            }
            println!("  Bot UUID: {}", result.bot_uuid);
            println!("  Token: {}...", &result.token[..8.min(result.token.len())]);
            if result.is_new {
                println!("\n  Save this token for reconnection!");
            }
        }
        Ok(())
    }
}
