// ------------------------------------------------------------------
// session subcommand parse tests
// ------------------------------------------------------------------

#[test]
fn test_session_create_parses_minimal_args() {
    let cli = Cli::try_parse_from(["bcs-cli", "session", "create", "--group", "g-1"]).unwrap();

    match cli.command {
        Commands::Session {
            command:
                SessionCommands::Create {
                    group,
                    title,
                    kind,
                    input,
                    meta,
                    group_context_delivery,
                },
            ..
        } => {
            assert_eq!(group, "g-1");
            assert!(title.is_none());
            assert!(kind.is_none());
            assert!(input.is_none());
            assert!(meta.is_none());
            assert!(group_context_delivery.is_none());
        }
        _ => panic!("expected session create command"),
    }
}

#[test]
fn test_session_create_accepts_group_context_delivery() {
    let cli = Cli::try_parse_from([
        "bcs-cli",
        "session",
        "create",
        "--group",
        "g-1",
        "--group-context-delivery",
        "inject",
    ])
    .unwrap();

    match cli.command {
        Commands::Session {
            command:
                SessionCommands::Create {
                    group_context_delivery,
                    ..
                },
            ..
        } => {
            assert_eq!(group_context_delivery.as_deref(), Some("inject"));
        }
        _ => panic!("expected session create command"),
    }
}

#[test]
fn test_session_create_rejects_invalid_group_context_delivery() {
    let err = match Cli::try_parse_from([
        "bcs-cli",
        "session",
        "create",
        "--group",
        "g-1",
        "--group-context-delivery",
        "silent",
    ]) {
        Ok(_) => panic!("expected invalid delivery mode to be rejected"),
        Err(err) => err,
    };

    assert_eq!(err.kind(), ErrorKind::InvalidValue);
    assert!(err.to_string().contains("send"));
    assert!(err.to_string().contains("inject"));
}

#[test]
fn test_session_list_accepts_filters() {
    let cli = Cli::try_parse_from([
        "bcs-cli",
        "session",
        "list",
        "--group",
        "g-1",
        "--status",
        "running",
        "-q",
        "tag",
        "--participant",
        "bot-a",
        "--offset",
        "10",
        "--limit",
        "50",
    ])
    .unwrap();

    match cli.command {
        Commands::Session {
            command:
                SessionCommands::List {
                    group,
                    status,
                    q,
                    participant,
                    offset,
                    limit,
                },
            ..
        } => {
            assert_eq!(group, "g-1");
            assert_eq!(status.as_deref(), Some("running"));
            assert_eq!(q.as_deref(), Some("tag"));
            assert_eq!(participant.as_deref(), Some("bot-a"));
            assert_eq!(offset, Some(10));
            assert_eq!(limit, Some(50));
        }
        _ => panic!("expected session list command"),
    }
}

#[test]
fn test_session_get_requires_sid() {
    // Missing positional sid should fail.
    let err = match Cli::try_parse_from(["bcs-cli", "session", "get"]) {
        Ok(_) => panic!("expected parse failure"),
        Err(err) => err,
    };
    assert_eq!(err.kind(), ErrorKind::MissingRequiredArgument);

    // Provided sid round-trips.
    let cli = Cli::try_parse_from(["bcs-cli", "session", "get", "g-1:abcdef01"]).unwrap();
    match cli.command {
        Commands::Session {
            command: SessionCommands::Get { session },
            ..
        } => assert_eq!(session, "g-1:abcdef01"),
        _ => panic!("expected session get command"),
    }
}

#[test]
fn test_session_chat_round_trips() {
    let cli = Cli::try_parse_from([
        "bcs-cli",
        "session",
        "chat",
        "--session",
        "g-1:00000001",
        "--message",
        "hello",
    ])
    .unwrap();

    match cli.command {
        Commands::Session {
            command: SessionCommands::Chat { session, message },
            ..
        } => {
            assert_eq!(session, "g-1:00000001");
            assert_eq!(message, "hello");
        }
        _ => panic!("expected session chat command"),
    }
}

#[test]
fn test_session_messages_accepts_view_bot_and_limit() {
    let cli = Cli::try_parse_from([
        "bcs-cli",
        "session",
        "messages",
        "g-1:abcdef01",
        "--view-bot",
        "bot-a",
        "--limit",
        "100",
        "--before",
        "1700000000000",
    ])
    .unwrap();

    match cli.command {
        Commands::Session {
            command:
                SessionCommands::Messages {
                    session,
                    view_bot,
                    limit,
                    before,
                },
            ..
        } => {
            assert_eq!(session, "g-1:abcdef01");
            assert_eq!(view_bot.as_deref(), Some("bot-a"));
            assert_eq!(limit, Some(100));
            assert_eq!(before, Some(1_700_000_000_000));
        }
        _ => panic!("expected session messages command"),
    }
}

#[test]
fn test_session_patch_parses_args() {
    let cli = Cli::try_parse_from([
        "bcs-cli",
        "session",
        "patch",
        "g-1:aabb0011",
        "--title",
        "new title",
    ])
    .unwrap();

    match cli.command {
        Commands::Session {
            command: SessionCommands::Patch { session, title },
            ..
        } => {
            assert_eq!(session, "g-1:aabb0011");
            assert_eq!(title, "new title");
        }
        _ => panic!("expected session patch command"),
    }
}

#[test]
fn test_session_complete_parses_args() {
    // with --output and --error
    let cli = Cli::try_parse_from([
        "bcs-cli",
        "session",
        "complete",
        "g-1:aabb0011",
        "--output",
        r#"{"summary":"ok"}"#,
        "--error",
        "timeout",
    ])
    .unwrap();

    match cli.command {
        Commands::Session {
            command:
                SessionCommands::Complete {
                    session,
                    output,
                    error,
                },
            ..
        } => {
            assert_eq!(session, "g-1:aabb0011");
            assert_eq!(output.as_deref(), Some(r#"{"summary":"ok"}"#));
            assert_eq!(error.as_deref(), Some("timeout"));
        }
        _ => panic!("expected session complete command"),
    }

    // minimal (no optional args)
    let cli2 = Cli::try_parse_from(["bcs-cli", "session", "complete", "g-1:aabb0011"]).unwrap();

    match cli2.command {
        Commands::Session {
            command: SessionCommands::Complete { output, error, .. },
            ..
        } => {
            assert!(output.is_none());
            assert!(error.is_none());
        }
        _ => panic!("expected session complete command"),
    }
}

#[test]
fn test_session_complete_output_parse_json_arg() {
    // parse_json_arg: JSON literal
    let val = parse_json_arg(r#"{"summary":"ok"}"#).unwrap();
    assert_eq!(val["summary"], "ok");

    // parse_json_arg: @file
    let dir = TempDir::new().unwrap();
    let file_path = dir.path().join("output.json");
    std::fs::write(&file_path, r#"{"result":42}"#).unwrap();
    let at_arg = format!("@{}", file_path.display());
    let val2 = parse_json_arg(&at_arg).unwrap();
    assert_eq!(val2["result"], 42);

    // parse_json_arg: bare @ is an error
    assert!(parse_json_arg("@").is_err());
}

#[test]
fn test_session_add_member_parses_args() {
    // with --role
    let cli = Cli::try_parse_from([
        "bcs-cli",
        "session",
        "add-member",
        "g-1:aabb0011",
        "--bot-uuid",
        "bot-dba",
        "--role",
        "consultant",
    ])
    .unwrap();

    match cli.command {
        Commands::Session {
            command:
                SessionCommands::AddMember {
                    session,
                    bot_uuid,
                    role,
                },
            ..
        } => {
            assert_eq!(session, "g-1:aabb0011");
            assert_eq!(bot_uuid, "bot-dba");
            assert_eq!(role.as_deref(), Some("consultant"));
        }
        _ => panic!("expected session add-member command"),
    }

    // without --role
    let cli2 = Cli::try_parse_from([
        "bcs-cli",
        "session",
        "add-member",
        "g-1:aabb0011",
        "--bot-uuid",
        "bot-dba",
    ])
    .unwrap();

    match cli2.command {
        Commands::Session {
            command: SessionCommands::AddMember { role, .. },
            ..
        } => {
            assert!(role.is_none());
        }
        _ => panic!("expected session add-member command"),
    }
}

#[test]
fn test_session_remove_member_parses_args() {
    let cli = Cli::try_parse_from([
        "bcs-cli",
        "session",
        "remove-member",
        "g-1:aabb0011",
        "bot-dba",
    ])
    .unwrap();

    match cli.command {
        Commands::Session {
            command: SessionCommands::RemoveMember { session, bot_uuid },
            ..
        } => {
            assert_eq!(session, "g-1:aabb0011");
            assert_eq!(bot_uuid, "bot-dba");
        }
        _ => panic!("expected session remove-member command"),
    }
}

#[test]
fn test_session_set_member_mode_parses_args() {
    let cli = Cli::try_parse_from([
        "bcs-cli",
        "session",
        "set-member-mode",
        "g-1:aabb0011",
        "bot-dba",
        "--mode",
        "muted",
    ])
    .unwrap();

    match cli.command {
        Commands::Session {
            command:
                SessionCommands::SetMemberMode {
                    session,
                    bot_uuid,
                    mode,
                },
            ..
        } => {
            assert_eq!(session, "g-1:aabb0011");
            assert_eq!(bot_uuid, "bot-dba");
            assert_eq!(mode, "muted");
        }
        _ => panic!("expected session set-member-mode command"),
    }
}

#[test]
fn test_session_invite_link_parses_args() {
    let cli = Cli::try_parse_from([
        "bcs-cli",
        "session",
        "invite-link",
        "g-1:aabb0011",
        "--ttl-seconds",
        "3600",
    ])
    .unwrap();

    match cli.command {
        Commands::Session {
            command:
                SessionCommands::InviteLink {
                    session,
                    ttl_seconds,
                },
            ..
        } => {
            assert_eq!(session, "g-1:aabb0011");
            assert_eq!(ttl_seconds, Some(3600));
        }
        _ => panic!("expected session invite-link command"),
    }
}

// ------------------------------------------------------------------
// service subcommand parse tests
// ------------------------------------------------------------------

#[test]
fn test_service_invoke_parses_minimal_args() {
    let cli = Cli::try_parse_from(["bcs-cli", "service", "invoke", "--group", "g-1"]).unwrap();

    match cli.command {
        Commands::Service {
            command:
                ServiceCommands::Invoke {
                    group,
                    input,
                    meta,
                    session_id,

                    caller_id,
                    title,
                    detach,
                    timeout_ms,
                },
            ..
        } => {
            assert_eq!(group, "g-1");
            assert!(input.is_none());
            assert!(meta.is_none());
            assert!(session_id.is_none());
            assert!(caller_id.is_none());
            assert!(title.is_none());
            assert!(!detach);
            assert!(timeout_ms.is_none());
        }
        _ => panic!("expected service invoke command"),
    }
}

#[test]
fn test_service_command_accepts_bot_token() {
    let cli = Cli::try_parse_from([
        "bcs-cli",
        "service",
        "--token",
        "bot-token",
        "invoke",
        "--group",
        "g-1",
    ])
    .unwrap();

    match cli.command {
        Commands::Service { token, .. } => {
            assert_eq!(token.as_deref(), Some("bot-token"));
        }
        _ => panic!("expected service command"),
    }
}

#[test]
fn test_service_invoke_parses_full_args() {
    let cli = Cli::try_parse_from([
        "bcs-cli",
        "service",
        "invoke",
        "--group",
        "g-1",
        "--input",
        r#"{"q":"hi"}"#,
        "--meta",
        r#"{"trace":"abc"}"#,
        "--session-id",
        "g-1:00000001",

        "--caller-id",
        "client-a",
        "--title",
        "demo",
        "--detach",
        "--timeout-ms",
        "60000",
    ])
    .unwrap();

    match cli.command {
        Commands::Service {
            command:
                ServiceCommands::Invoke {
                    group,
                    input,
                    meta,
                    session_id,

                    caller_id,
                    title,
                    detach,
                    timeout_ms,
                },
            ..
        } => {
            assert_eq!(group, "g-1");
            assert_eq!(input.as_deref(), Some(r#"{"q":"hi"}"#));
            assert_eq!(meta.as_deref(), Some(r#"{"trace":"abc"}"#));
            assert_eq!(session_id.as_deref(), Some("g-1:00000001"));
            assert_eq!(caller_id.as_deref(), Some("client-a"));
            assert_eq!(title.as_deref(), Some("demo"));
            assert!(detach);
            assert_eq!(timeout_ms, Some(60_000));
        }
        _ => panic!("expected service invoke command"),
    }
}

#[test]
fn test_service_invoke_rejects_zero_timeout_ms() {
    let err = match Cli::try_parse_from([
        "bcs-cli",
        "service",
        "invoke",
        "--group",
        "g-1",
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
fn test_service_status_parses_positional_sid() {
    let cli = Cli::try_parse_from(["bcs-cli", "service", "status", "g-1:abcdef01"]).unwrap();

    match cli.command {
        Commands::Service {
            command: ServiceCommands::Status { sid, group },
            ..
        } => {
            assert_eq!(sid, "g-1:abcdef01");
            assert!(group.is_none());
        }
        _ => panic!("expected service status command"),
    }
}

#[test]
fn test_service_status_accepts_group_override() {
    let cli = Cli::try_parse_from([
        "bcs-cli",
        "service",
        "status",
        "weird-sid",
        "--group",
        "g-explicit",
    ])
    .unwrap();

    match cli.command {
        Commands::Service {
            command: ServiceCommands::Status { sid, group },
            ..
        } => {
            assert_eq!(sid, "weird-sid");
            assert_eq!(group.as_deref(), Some("g-explicit"));
        }
        _ => panic!("expected service status command"),
    }
}

#[test]
fn test_service_wait_parses_positional_sid_and_timeout() {
    let cli = Cli::try_parse_from([
        "bcs-cli",
        "service",
        "wait",
        "g-1:abcdef01",
        "--timeout-ms",
        "120000",
    ])
    .unwrap();

    match cli.command {
        Commands::Service {
            command:
                ServiceCommands::Wait {
                    sid,
                    group,
                    timeout_ms,
                },
            ..
        } => {
            assert_eq!(sid, "g-1:abcdef01");
            assert!(group.is_none());
            assert_eq!(timeout_ms, Some(120_000));
        }
        _ => panic!("expected service wait command"),
    }
}

// ------------------------------------------------------------------
// service helper unit tests
// ------------------------------------------------------------------

#[test]
fn test_service_session_summary_lines_include_state_machine_run() {
    let session = serde_json::json!({
        "session_id": "g-1:abcdef01",
        "group_id": "g-1",
        "status": "running",
        "state_machine_run_id": "run-1",
        "state_machine_run": {
            "run": {
                "status": "running"
            }
        }
    });

    let lines = service_session_summary_lines(&session, "Invocation submitted");
    assert!(lines.iter().any(|line| line == "  StateRun: run-1"));
    assert!(lines.iter().any(|line| line == "  RunStatus: running"));
}

#[test]
fn test_split_service_sid_recovers_group_from_colon() {
    let (gid, sid) = split_service_sid("g-1:abcdef01", None).unwrap();
    assert_eq!(gid, "g-1");
    assert_eq!(sid, "g-1:abcdef01");
}

#[test]
fn test_split_service_sid_explicit_group_wins() {
    let (gid, sid) = split_service_sid("g-1:abcdef01", Some("g-other")).unwrap();
    assert_eq!(gid, "g-other");
    assert_eq!(sid, "g-1:abcdef01");
}

#[test]
fn test_split_service_sid_rejects_unparseable_sid_without_group() {
    let err = split_service_sid("nocolonhere", None).unwrap_err();
    let msg = err.to_string();
    assert!(msg.contains("Cannot infer group"), "got: {}", msg);
    assert!(msg.contains("--group"), "got: {}", msg);
}

#[test]
fn test_parse_json_arg_supports_literal() {
    let v = parse_json_arg(r#"{"k":"v","n":42}"#).unwrap();
    assert_eq!(v.get("k").and_then(|x| x.as_str()), Some("v"));
    assert_eq!(v.get("n").and_then(|x| x.as_i64()), Some(42));
}

#[test]
fn test_parse_json_arg_reads_file_with_at_prefix() {
    let dir = TempDir::new().unwrap();
    let path = dir.path().join("payload.json");
    std::fs::write(&path, r#"{"hello":"world"}"#).unwrap();

    let arg = format!("@{}", path.display());
    let v = parse_json_arg(&arg).unwrap();
    assert_eq!(v.get("hello").and_then(|x| x.as_str()), Some("world"));
}

#[test]
fn test_parse_json_arg_rejects_bare_at_sign() {
    let err = parse_json_arg("@").unwrap_err();
    assert!(err.to_string().contains("must be followed by a file path"));
}

#[test]
fn group_context_insert_optional_timestamp_converts_numeric_strings() {
    let mut body = serde_json::Map::new();
    group_context_insert_optional_timestamp(&mut body, "valid_from", Some("1791797768".into()));
    group_context_insert_optional_timestamp(
        &mut body,
        "valid_to",
        Some("2026-10-12T14:56:08+08:00".into()),
    );
    group_context_insert_optional_timestamp(&mut body, "missing", None);

    assert_eq!(body["valid_from"], serde_json::json!(1791797768i64));
    assert_eq!(
        body["valid_to"],
        serde_json::json!("2026-10-12T14:56:08+08:00")
    );
    assert!(!body.contains_key("missing"));
}

#[test]
fn group_context_add_body_sends_timestamps_as_numbers() {
    let body = group_context_add_body(
        "test".into(),
        "session".into(),
        "content".into(),
        r#"{"userIds":["bot1"]}"#.into(),
        Some(r#"{"userIds":["bot2"]}"#.to_string()),
        Some("1791797768".into()),
        Some("2026-10-12T14:56:08+08:00".into()),
    )
    .expect("build add body");

    assert_eq!(body["valid_from"], serde_json::json!(1791797768i64));
    assert_eq!(
        body["valid_to"],
        serde_json::json!("2026-10-12T14:56:08+08:00")
    );
}
