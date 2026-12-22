use super::*;

#[derive(Subcommand)]
pub(super) enum FriendCommands {
    /// Send a friend request to another bot
    Request {
        /// Target bot UUID to send friend request to
        #[arg(long)]
        bot_uuid: String,
    },

    /// Accept a friend request
    Accept {
        /// Friend request ID to accept
        #[arg(long)]
        request_id: String,
    },

    /// Reject a friend request
    Reject {
        /// Friend request ID to reject
        #[arg(long)]
        request_id: String,
    },

    /// List friends of the current bot (auto-resolves from session if not specified)
    List {
        /// Bot UUID (optional, auto-resolved from session if not provided)
        #[arg(long)]
        bot_uuid: Option<String>,
    },

    /// List friend requests (received, sent, or all)
    Requests {
        /// Direction: received (default), sent, all
        #[arg(short, long, default_value = "received")]
        direction: String,

        /// Filter by status: pending, accepted, rejected
        #[arg(short, long)]
        status: Option<String>,
    },
}

#[derive(Subcommand)]
pub(super) enum VisibilityCommands {
    /// Get current bot's visibility (auto-resolves from session if not specified)
    Get {
        /// Bot UUID (optional, auto-resolved from session if not provided)
        #[arg(long)]
        bot_uuid: Option<String>,
    },

    /// Set current bot's visibility (auto-resolves from session if not specified)
    Set {
        /// Visibility value (public, protected, or private)
        #[arg(long)]
        value: String,

        /// Bot UUID (optional, auto-resolved from session if not provided)
        #[arg(long)]
        bot_uuid: Option<String>,
    },
}

#[derive(Subcommand)]
pub(super) enum ChannelCommands {
    /// Bind a DingTalk robot to a group or bot target
    Bind {
        /// DingTalk robot account_ref
        #[arg(long)]
        account: String,

        /// Target kind: group or bot
        #[arg(long, default_value = "group")]
        target_kind: String,

        /// Target group_id or bot_id
        #[arg(long)]
        target_id: String,

        /// DingTalk group scope: conversation_shared or per_sender
        #[arg(long)]
        group_chat_scope: Option<String>,

        /// Outbound visibility: full_transcript or lead_only
        #[arg(long, default_value = "lead_only")]
        visibility: String,

        /// Runtime environment label
        #[arg(long, default_value = "dev")]
        env: String,

        /// DingTalk robotCode
        #[arg(long)]
        robot_code: String,

        /// DingTalk client id
        #[arg(long)]
        client_id: String,

        /// DingTalk client secret
        #[arg(long)]
        client_secret: String,

        /// DingTalk send mode: normal or streaming_card
        #[arg(long, default_value = "normal")]
        send_mode: String,

        /// Required when --send-mode=streaming_card
        #[arg(long)]
        card_template_id: Option<String>,

        /// Message type: markdown or text
        #[arg(long, default_value = "markdown")]
        message_type: String,
    },

    /// List channel bindings
    List,

    /// Find DingTalk conversation IDs by BCS session ID
    ConversationId {
        /// BCS session id
        #[arg(long)]
        session: String,
    },

    /// Delete a channel binding
    Unbind {
        /// Binding id
        #[arg(long)]
        id: String,
    },
}

pub(super) fn build_channel_bind_payload(command: &ChannelCommands) -> Result<serde_json::Value> {
    let ChannelCommands::Bind {
        account,
        target_kind,
        target_id,
        group_chat_scope,
        visibility,
        env,
        robot_code,
        client_id,
        client_secret,
        send_mode,
        card_template_id,
        message_type,
    } = command
    else {
        return Err(anyhow!("channel bind payload requires bind command"));
    };

    let target = match target_kind.as_str() {
        "group" => json!({ "group": { "group_id": target_id } }),
        "bot" => json!({ "bot": { "bot_id": target_id } }),
        other => {
            return Err(anyhow!(
                "unsupported target-kind {}; expected group or bot",
                other
            ));
        }
    };

    let send_mode = match send_mode.as_str() {
        "normal" => json!({
            "mode": "normal",
            "message_type": message_type,
        }),
        "streaming_card" => {
            let Some(card_template_id) = card_template_id.as_deref() else {
                return Err(anyhow!(
                    "--card-template-id is required when --send-mode=streaming_card"
                ));
            };
            json!({
                "mode": "streaming_card",
                "card_template_id": card_template_id,
                "fallback_message_type": message_type,
            })
        }
        other => {
            return Err(anyhow!(
                "unsupported send-mode {}; expected normal or streaming_card",
                other
            ));
        }
    };

    // channel_type MUST be the registry spelling "dingtalk": bcs-http routes,
    // the bcs-channel inbound join (find_active_by_account), and bcs-cli's own
    // ConversationId by-session queries all key on that exact string.
    // ChannelType is a plain String with no aliasing, so any other spelling
    // stores a binding that inbound messages can never hit (BindingNotFound)
    // and that our own channel conversation listing cannot see.
    let mut payload = json!({
        "channel_type": "dingtalk",
        "account_ref": account,
        "target": target,
        "outbound_visibility": visibility,
        "env": env,
        "config": {
            "channel_type": "dingtalk",
            "robot_code": robot_code,
            "client_id": client_id,
            "client_secret": client_secret,
            "send_mode": send_mode,
        }
    });

    if let Some(group_chat_scope) = group_chat_scope {
        payload["group_chat_scope"] = json!(group_chat_scope);
    }

    Ok(payload)
}

pub(super) fn redact_channel_bind_debug_payload(payload: &serde_json::Value) -> serde_json::Value {
    let mut redacted = payload.clone();
    if let Some(config) = redacted
        .get_mut("config")
        .and_then(|value| value.as_object_mut())
    {
        if config.contains_key("client_secret") {
            config.insert("client_secret".to_string(), json!("<redacted>"));
        }
    }
    redacted
}

impl CliContext {
    pub(super) async fn friend(&self, token_arg: Option<String>, command: FriendCommands) -> Result<()> {
        let debug = self.debug;
        let client = self.client(token_arg.as_deref())?;

        match command {
            FriendCommands::Request { bot_uuid } => {
                debug_request!(
                    debug,
                    "POST",
                    "/friends/request",
                    json!({ "to_bot": &bot_uuid })
                );

                let result = client.send_friend_request(None, &bot_uuid).await?;

                if self.json {
                    println!(
                        "{}",
                        serde_json::to_string(&json!({
                            "success": result.success,
                            "data": result.data,
                            "message": result.message,
                        }))?
                    );
                } else if result.success {
                    if let Some(ref msg) = result.message {
                        println!("✓ {}", msg);
                    } else {
                        println!("✓ Friend request sent to {}", bot_uuid);
                        if let Some(ref data) = result.data {
                            if let Some(id) = data.get("id").and_then(|v| v.as_str()) {
                                println!("  Request ID: {}", id);
                            }
                        }
                    }
                } else {
                    println!("✗ Failed: {}", result.error.unwrap_or_default());
                }
            }

            FriendCommands::Accept { request_id } => {
                debug_request!(
                    debug,
                    "POST",
                    &format!("/friends/requests/{}/accept", &request_id),
                    json!({})
                );

                let result = client.accept_friend_request(&request_id).await?;

                if self.json {
                    println!(
                        "{}",
                        serde_json::to_string(&json!({ "success": result.success }))?
                    );
                } else if result.success {
                    println!("✓ Friend request accepted");
                } else {
                    println!("✗ Failed: {}", result.error.unwrap_or_default());
                }
            }

            FriendCommands::Reject { request_id } => {
                debug_request!(
                    debug,
                    "POST",
                    &format!("/friends/requests/{}/reject", &request_id),
                    json!({})
                );

                let result = client.reject_friend_request(&request_id).await?;

                if self.json {
                    println!(
                        "{}",
                        serde_json::to_string(&json!({ "success": result.success }))?
                    );
                } else if result.success {
                    println!("✓ Friend request rejected");
                } else {
                    println!("✗ Failed: {}", result.error.unwrap_or_default());
                }
            }

            FriendCommands::List { bot_uuid } => {
                let my_bot_uuid = match bot_uuid {
                    Some(id) => id,
                    None => resolve_my_bot_uuid(&client).await?,
                };

                debug_request!(
                    debug,
                    "GET",
                    &format!("/bots/{}/friends", &my_bot_uuid),
                    json!({})
                );

                let result = client.list_friends(&my_bot_uuid).await?;

                if self.json {
                    println!("{}", serde_json::to_string(&result.data)?);
                } else if let Some(data) = result.data {
                    if let Some(friends) = data.as_array() {
                        println!("Friends ({}):", friends.len());
                        for friend in friends {
                            let uuid = friend
                                .get("bot_uuid")
                                .and_then(|v| v.as_str())
                                .unwrap_or("?");
                            let name = friend
                                .get("name")
                                .and_then(|v| v.as_str())
                                .unwrap_or("unnamed");
                            let online = friend
                                .get("is_online")
                                .and_then(|v| v.as_bool())
                                .unwrap_or(false);
                            let status_icon = if online { "🟢" } else { "⚪" };
                            println!("  {} {} ({})", status_icon, name, uuid);
                        }
                    } else {
                        println!("No friends found.");
                    }
                }
            }

            FriendCommands::Requests { direction, status } => {
                debug_request!(
                    debug,
                    "GET",
                    "/friends/requests",
                    json!({
                        "direction": &direction,
                        "status": &status
                    })
                );

                let result = client
                    .list_friend_requests(None, Some(&direction), status.as_deref())
                    .await?;

                if self.json {
                    println!("{}", serde_json::to_string(&result.data)?);
                } else if let Some(data) = result.data {
                    if let Some(requests) = data.as_array() {
                        println!("Friend requests ({}):", requests.len());
                        for req in requests {
                            let id = req.get("id").and_then(|v| v.as_str()).unwrap_or("?");
                            let from =
                                req.get("from_bot").and_then(|v| v.as_str()).unwrap_or("?");
                            let to = req.get("to_bot").and_then(|v| v.as_str()).unwrap_or("?");
                            let req_status =
                                req.get("status").and_then(|v| v.as_str()).unwrap_or("?");
                            println!("  {} → {} [{}] (id: {})", from, to, req_status, id);
                        }
                    } else {
                        println!("No friend requests found.");
                    }
                }
            }
        }
        Ok(())
    }
}

impl CliContext {
    pub(super) async fn channel(&self, token_arg: Option<String>, command: ChannelCommands) -> Result<()> {
        let debug = self.debug;
        let client = self.client(token_arg.as_deref())?;

        match &command {
            ChannelCommands::Bind { .. } => {
                let payload = build_channel_bind_payload(&command)?;
                debug_request!(
                    debug,
                    "POST",
                    "/channels/bindings",
                    redact_channel_bind_debug_payload(&payload)
                );

                let result = client.create_channel_binding(&payload).await?;

                debug_response!(debug, "200", &result);

                if self.json {
                    println!("{}", serde_json::to_string(&result)?);
                } else {
                    println!("✓ Channel binding created");
                    if let Some(id) = result.get("id").and_then(|value| value.as_str()) {
                        println!("  ID: {}", id);
                    }
                    if let Some(account) =
                        result.get("account_ref").and_then(|value| value.as_str())
                    {
                        println!("  Account: {}", account);
                    }
                }
            }

            ChannelCommands::List => {
                debug_request!(debug, "GET", "/channels/bindings", json!({}));

                let result = client.list_channel_bindings().await?;

                debug_response!(debug, "200", &result);

                if self.json {
                    println!("{}", serde_json::to_string(&result)?);
                } else if let Some(items) =
                    result.get("items").and_then(|value| value.as_array())
                {
                    println!("Channel bindings ({}):", items.len());
                    for item in items {
                        let id = item
                            .get("id")
                            .and_then(|value| value.as_str())
                            .unwrap_or("?");
                        let account = item
                            .get("account_ref")
                            .and_then(|value| value.as_str())
                            .unwrap_or("?");
                        let status = item
                            .get("status")
                            .and_then(|value| value.as_str())
                            .unwrap_or("?");
                        println!("  {} {} [{}]", id, account, status);
                    }
                } else {
                    println!("{}", serde_json::to_string_pretty(&result)?);
                }
            }

            ChannelCommands::ConversationId { session } => {
                debug_request!(
                    debug,
                    "GET",
                    "/channels/conversations/by-session",
                    json!({
                        "bcs_session_id": session,
                        "channel_type": "dingtalk"
                    })
                );

                let result = client
                    .list_channel_conversations_by_session(session, "dingtalk")
                    .await?;

                debug_response!(debug, "200", &result);

                if self.json {
                    println!("{}", serde_json::to_string(&result)?);
                } else if let Some(items) =
                    result.get("items").and_then(|value| value.as_array())
                {
                    println!(
                        "DingTalk conversations for session {} ({}):",
                        session,
                        items.len()
                    );
                    for item in items {
                        let conversation_id = item
                            .get("conversation_id")
                            .and_then(|value| value.as_str())
                            .unwrap_or("?");
                        let binding_id = item
                            .get("binding_id")
                            .and_then(|value| value.as_str())
                            .unwrap_or("?");
                        let session_scope = item
                            .get("session_scope")
                            .and_then(|value| value.as_str())
                            .unwrap_or("?");
                        println!(
                            "  {} (binding: {}, scope: {})",
                            conversation_id, binding_id, session_scope
                        );
                    }
                } else {
                    println!("{}", serde_json::to_string_pretty(&result)?);
                }
            }

            ChannelCommands::Unbind { id } => {
                debug_request!(
                    debug,
                    "DELETE",
                    &format!("/channels/bindings/{}", id),
                    json!({})
                );

                let result = client.delete_channel_binding(id).await?;

                debug_response!(debug, "200", &result);

                if self.json {
                    println!("{}", serde_json::to_string(&result)?);
                } else {
                    println!("✓ Channel binding deleted: {}", id);
                }
            }
        }
        Ok(())
    }
}

impl CliContext {
    pub(super) async fn visibility(&self, token_arg: Option<String>, command: VisibilityCommands) -> Result<()> {
        let debug = self.debug;
        let client = self.client(token_arg.as_deref())?;

        match command {
            VisibilityCommands::Get { bot_uuid } => {
                let my_bot_uuid = match bot_uuid {
                    Some(id) => id,
                    None => resolve_my_bot_uuid(&client).await?,
                };

                debug_request!(
                    debug,
                    "GET",
                    &format!("/bots/{}/visibility", &my_bot_uuid),
                    json!({})
                );

                let result = client.get_visibility(&my_bot_uuid).await?;

                if self.json {
                    println!(
                        "{}",
                        serde_json::to_string(&json!({
                            "success": result.success,
                            "data": result.data,
                        }))?
                    );
                } else if let Some(data) = result.data {
                    let vis = data
                        .get("visibility")
                        .and_then(|v| v.as_str())
                        .unwrap_or("unknown");
                    println!("Visibility: {}", vis);
                } else {
                    println!("✗ Failed: {}", result.error.unwrap_or_default());
                }
            }

            VisibilityCommands::Set { value, bot_uuid } => {
                let my_bot_uuid = match bot_uuid {
                    Some(id) => id,
                    None => resolve_my_bot_uuid(&client).await?,
                };

                debug_request!(
                    debug,
                    "PUT",
                    &format!("/bots/{}/visibility", &my_bot_uuid),
                    json!({
                        "visibility": &value
                    })
                );

                let result = client.set_visibility(&my_bot_uuid, &value).await?;

                if self.json {
                    println!(
                        "{}",
                        serde_json::to_string(&json!({
                            "success": result.success,
                            "data": result.data,
                        }))?
                    );
                } else if result.success {
                    println!("✓ Visibility set to '{}'", value);
                } else {
                    println!("✗ Failed: {}", result.error.unwrap_or_default());
                }
            }
        }
        Ok(())
    }
}
