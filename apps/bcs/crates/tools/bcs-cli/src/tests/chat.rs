#[test]
fn test_leave_command_is_not_available() {
    let err = match Cli::try_parse_from(["bcs-cli", "leave"]) {
        Ok(_) => panic!("expected leave command to be unavailable"),
        Err(err) => err,
    };

    assert_eq!(err.kind(), ErrorKind::InvalidSubcommand);
}

#[test]
fn test_channel_bind_command_parses_defaults() {
    let cli = Cli::try_parse_from([
        "bcs-cli",
        "channel",
        "bind",
        "--account",
        "robot_1",
        "--target-id",
        "group_1",
        "--robot-code",
        "robot_1",
        "--client-id",
        "client_id",
        "--client-secret",
        "secret",
    ])
    .unwrap();

    match cli.command {
        Commands::Channel {
            command:
                ChannelCommands::Bind {
                    account,
                    target_kind,
                    target_id,
                    group_chat_scope,
                    visibility,
                    env,
                    send_mode,
                    message_type,
                    ..
                },
            ..
        } => {
            assert_eq!(account, "robot_1");
            assert_eq!(target_kind, "group");
            assert_eq!(target_id, "group_1");
            assert_eq!(group_chat_scope, None);
            assert_eq!(visibility, "lead_only");
            assert_eq!(env, "dev");
            assert_eq!(send_mode, "normal");
            assert_eq!(message_type, "markdown");
        }
        _ => panic!("expected channel bind command"),
    }
}

#[test]
fn test_channel_bind_payload_builds_group_dingtalk_normal() {
    let command = ChannelCommands::Bind {
        account: "robot_1".to_string(),
        target_kind: "group".to_string(),
        target_id: "group_1".to_string(),
        group_chat_scope: Some("conversation_shared".to_string()),
        visibility: "full_transcript".to_string(),
        env: "pre".to_string(),
        robot_code: "robot_1".to_string(),
        client_id: "client_id".to_string(),
        client_secret: "secret".to_string(),
        send_mode: "normal".to_string(),
        card_template_id: None,
        message_type: "text".to_string(),
    };

    let payload = build_channel_bind_payload(&command).unwrap();

    assert_eq!(
        payload,
        json!({
            "channel_type": "dingtalk",
            "account_ref": "robot_1",
            "target": { "group": { "group_id": "group_1" } },
            "group_chat_scope": "conversation_shared",
            "outbound_visibility": "full_transcript",
            "env": "pre",
            "config": {
                "channel_type": "dingtalk",
                "robot_code": "robot_1",
                "client_id": "client_id",
                "client_secret": "secret",
                "send_mode": {
                    "mode": "normal",
                    "message_type": "text"
                }
            }
        })
    );
}

#[test]
fn test_channel_bind_payload_builds_bot_streaming_card() {
    let command = ChannelCommands::Bind {
        account: "robot_1".to_string(),
        target_kind: "bot".to_string(),
        target_id: "bot_1".to_string(),
        group_chat_scope: Some("per_sender".to_string()),
        visibility: "lead_only".to_string(),
        env: "dev".to_string(),
        robot_code: "robot_1".to_string(),
        client_id: "client_id".to_string(),
        client_secret: "secret".to_string(),
        send_mode: "streaming_card".to_string(),
        card_template_id: Some("card_tpl".to_string()),
        message_type: "markdown".to_string(),
    };

    let payload = build_channel_bind_payload(&command).unwrap();

    assert_eq!(payload["target"], json!({ "bot": { "bot_id": "bot_1" } }));
    assert_eq!(payload["group_chat_scope"], "per_sender");
    assert_eq!(
        payload["config"]["send_mode"],
        json!({
            "mode": "streaming_card",
            "card_template_id": "card_tpl",
            "fallback_message_type": "markdown"
        })
    );
}

#[test]
fn test_channel_bind_payload_requires_card_template_for_streaming_card() {
    let command = ChannelCommands::Bind {
        account: "robot_1".to_string(),
        target_kind: "group".to_string(),
        target_id: "group_1".to_string(),
        group_chat_scope: None,
        visibility: "lead_only".to_string(),
        env: "dev".to_string(),
        robot_code: "robot_1".to_string(),
        client_id: "client_id".to_string(),
        client_secret: "secret".to_string(),
        send_mode: "streaming_card".to_string(),
        card_template_id: None,
        message_type: "markdown".to_string(),
    };

    let err = build_channel_bind_payload(&command).unwrap_err();
    assert!(err.to_string().contains("card-template-id"));
}

#[test]
fn test_channel_bind_debug_payload_redacts_client_secret() {
    let command = ChannelCommands::Bind {
        account: "robot_1".to_string(),
        target_kind: "group".to_string(),
        target_id: "group_1".to_string(),
        group_chat_scope: None,
        visibility: "lead_only".to_string(),
        env: "dev".to_string(),
        robot_code: "robot_1".to_string(),
        client_id: "client_id".to_string(),
        client_secret: "secret".to_string(),
        send_mode: "normal".to_string(),
        card_template_id: None,
        message_type: "markdown".to_string(),
    };
    let payload = build_channel_bind_payload(&command).unwrap();

    let redacted = redact_channel_bind_debug_payload(&payload);

    assert_eq!(payload["config"]["client_secret"], "secret");
    assert_eq!(redacted["config"]["client_secret"], "<redacted>");
}

#[test]
fn test_channel_list_command_parses() {
    let cli = Cli::try_parse_from(["bcs-cli", "channel", "list"]).unwrap();

    match cli.command {
        Commands::Channel {
            command: ChannelCommands::List,
            ..
        } => {}
        _ => panic!("expected channel list command"),
    }
}

#[test]
fn test_channel_conversation_id_command_parses_session() {
    let cli = Cli::try_parse_from([
        "bcs-cli",
        "channel",
        "conversation-id",
        "--session",
        "group_1:session_1",
    ])
    .unwrap();

    match cli.command {
        Commands::Channel {
            command: ChannelCommands::ConversationId { session },
            ..
        } => {
            assert_eq!(session, "group_1:session_1");
        }
        _ => panic!("expected channel conversation-id command"),
    }
}

#[test]
fn test_channel_unbind_command_parses_id() {
    let cli =
        Cli::try_parse_from(["bcs-cli", "channel", "unbind", "--id", "binding_1"]).unwrap();

    match cli.command {
        Commands::Channel {
            command: ChannelCommands::Unbind { id },
            ..
        } => {
            assert_eq!(id, "binding_1");
        }
        _ => panic!("expected channel unbind command"),
    }
}

#[test]
fn test_chat_command_timeout_ms_unset_by_default() {
    let cli = Cli::try_parse_from([
        "bcs-cli",
        "chat",
        "--bot-uuid",
        "bot-123",
        "--message",
        "hello",
    ])
    .unwrap();

    match cli.command {
        Commands::Chat {
            timeout_ms, detach, ..
        } => {
            assert_eq!(timeout_ms, None, "timeout_ms should be unset by default");
            assert!(!detach, "detach should default to false");
        }
        _ => panic!("expected chat command"),
    }
}

#[test]
fn test_chat_command_defaults_to_after_last_tool_call_response_mode() {
    let cli = Cli::try_parse_from([
        "bcs-cli",
        "chat",
        "--bot-uuid",
        "bot-123",
        "--message",
        "hello",
    ])
    .unwrap();

    match cli.command {
        Commands::Chat { response_mode, .. } => {
            assert_eq!(response_mode.as_deref(), Some("after-last-tool-call"));
        }
        _ => panic!("expected chat command"),
    }
}

#[test]
fn test_discover_command_accepts_organization_scope() {
    let cli = Cli::try_parse_from([
        "bcs-cli",
        "discover",
        "--organization-code",
        "promo-2026",
        "--role",
        "traffic_analyst",
    ])
    .unwrap();

    match cli.command {
        Commands::Discover {
            organization_code,
            role,
            ..
        } => {
            assert_eq!(organization_code.as_deref(), Some("promo-2026"));
            assert_eq!(role.as_deref(), Some("traffic_analyst"));
        }
        _ => panic!("expected discover command"),
    }
}

#[test]
fn test_discover_command_accepts_repeated_skill_filters() {
    let cli = Cli::try_parse_from([
        "bcs-cli",
        "discover",
        "-q",
        "deployment",
        "--skill",
        "code_review",
        "--skill",
        "sql",
    ])
    .unwrap();

    match cli.command {
        Commands::Discover { query, skills, .. } => {
            assert_eq!(query.as_deref(), Some("deployment"));
            assert_eq!(skills, vec!["code_review".to_string(), "sql".to_string()]);
        }
        _ => panic!("expected discover command"),
    }
}

#[test]
fn test_discover_command_rejects_legacy_plural_skills_filter() {
    let error = Cli::try_parse_from(["bcs-cli", "discover", "--skills", "sql"])
        .err()
        .expect("legacy --skills must be rejected");

    assert_eq!(error.kind(), ErrorKind::UnknownArgument);
}

#[test]
fn test_chat_command_accepts_organization_code() {
    let cli = Cli::try_parse_from([
        "bcs-cli",
        "chat",
        "--bot-uuid",
        "bot-b",
        "--message",
        "hello",
        "--organization-code",
        "promo-2026",
    ])
    .unwrap();

    match cli.command {
        Commands::Chat {
            organization_code, ..
        } => {
            assert_eq!(organization_code.as_deref(), Some("promo-2026"));
        }
        _ => panic!("expected chat command"),
    }
}

#[test]
fn test_chat_command_accepts_detach_flag() {
    let cli = Cli::try_parse_from([
        "bcs-cli",
        "chat",
        "--bot-uuid",
        "bot-123",
        "--message",
        "hello",
        "--detach",
    ])
    .unwrap();

    match cli.command {
        Commands::Chat { detach, .. } => assert!(detach),
        _ => panic!("expected chat command"),
    }
}

#[test]
fn test_chat_command_accepts_explicit_timeout_ms() {
    let cli = Cli::try_parse_from([
        "bcs-cli",
        "chat",
        "--bot-uuid",
        "bot-123",
        "--message",
        "hello",
        "--timeout-ms",
        "1200",
    ])
    .unwrap();

    match cli.command {
        Commands::Chat { timeout_ms, .. } => assert_eq!(timeout_ms, Some(1_200)),
        _ => panic!("expected chat command"),
    }
}

#[test]
fn test_chat_command_accepts_repeated_tags() {
    let cli = Cli::try_parse_from([
        "bcs-cli",
        "chat",
        "--bot-uuid",
        "bot-123",
        "--message",
        "hello",
        "--tag",
        "tag1",
        "--tag",
        "tag2",
    ])
    .unwrap();

    match cli.command {
        Commands::Chat { tags, .. } => assert_eq!(tags, vec!["tag1", "tag2"]),
        _ => panic!("expected chat command"),
    }
}

#[test]
fn test_chat_command_accepts_after_last_tool_call_response_mode() {
    let cli = Cli::try_parse_from([
        "bcs-cli",
        "chat",
        "--bot-uuid",
        "bot-123",
        "--message",
        "hello",
        "--response-mode",
        "after-last-tool-call",
    ])
    .unwrap();

    match cli.command {
        Commands::Chat { response_mode, .. } => {
            assert_eq!(response_mode.as_deref(), Some("after-last-tool-call"));
        }
        _ => panic!("expected chat command"),
    }
}

#[test]
fn test_chat_command_rejects_zero_timeout_ms() {
    let err = match Cli::try_parse_from([
        "bcs-cli",
        "chat",
        "--bot-uuid",
        "bot-123",
        "--message",
        "hello",
        "--timeout-ms",
        "0",
    ]) {
        Ok(_) => panic!("expected parse failure"),
        Err(err) => err,
    };

    assert_eq!(err.kind(), ErrorKind::ValueValidation);
    let rendered = err.to_string();
    assert!(rendered.contains("--timeout-ms"));
    assert!(rendered.contains("86400000"));
}

#[test]
fn test_chat_command_rejects_timeout_ms_over_limit() {
    let err = match Cli::try_parse_from([
        "bcs-cli",
        "chat",
        "--bot-uuid",
        "bot-123",
        "--message",
        "hello",
        "--timeout-ms",
        "86400001",
    ]) {
        Ok(_) => panic!("expected parse failure"),
        Err(err) => err,
    };

    assert_eq!(err.kind(), ErrorKind::ValueValidation);
    let rendered = err.to_string();
    assert!(rendered.contains("--timeout-ms"));
    assert!(rendered.contains("86400000"));
}
