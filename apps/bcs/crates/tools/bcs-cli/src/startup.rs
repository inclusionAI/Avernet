use super::*;

fn is_structured_mode(cli: &Cli) -> bool {
    // Default is structured (JSON) mode. --no-json disables it.
    // --json flag kept for backward compatibility (OpenClaw already passes it).
    !cli.no_json
}

fn build_log_file_path() -> PathBuf {
    let dir = std::env::var("HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|_| PathBuf::from("."))
        .join(".bcs/logs");
    dir.join("bcs-cli.log")
}

pub(super) fn classify_auth_error_message(msg: &str) -> &'static str {
    if msg.contains("timed out locally") {
        "auth_timeout"
    } else if msg.contains("expired on server") || msg.contains("authorization expired") {
        "auth_expired"
    } else if msg.contains("auth URL")
        || msg.contains("NeedAuth")
        || msg.contains("authorization required")
    {
        "auth_required"
    } else if msg.contains("OAuth2") || msg.contains("OAuth") {
        "auth_failed"
    } else {
        "request_failed"
    }
}

/// Get current environment from `AGENTCLAW_ENV` or `env` variable.
/// Priority: `AGENTCLAW_ENV` > `env` > `SERVER_ENV` chain > "dev" (default)
fn get_current_env() -> String {
    std::env::var("AGENTCLAW_ENV")
        .or_else(|_| std::env::var("env"))
        .unwrap_or_else(|_| bcs_config::resolve_env_str())
}

/// Network environment for BCS CLI.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum NetworkEnv {
    /// Office network - requires OAuth2 authentication through company gateway.
    Office,
    /// Production network - uses bot token only (default).
    Prod,
}

/// Auto-detect network environment by probing the BCS URL.
///
/// Sends an unauthenticated GET to `$bcs_url/health`. If the Spanner gateway
/// intercepts with a login redirect (body contains "USER_NOT_LOGIN"),
/// we're on the office network and need OAuth2. Otherwise, assume prod.
/// Localhost URLs skip the probe entirely (always Prod).
pub(super) async fn detect_network_env(bcs_url: &str, structured_mode: bool) -> NetworkEnv {
    if is_localhost_url(bcs_url) {
        if !structured_mode {
            eprintln!("[network] localhost URL, skipping probe → Prod");
        }
        return NetworkEnv::Prod;
    }

    let url = format!("{}/health", bcs_url);
    if !structured_mode {
        eprintln!("[network] probing {} ...", url);
    }

    let client = reqwest::Client::builder()
        .timeout(std::time::Duration::from_secs(3))
        .redirect(reqwest::redirect::Policy::none())
        .build()
        .unwrap_or_default();

    match client.get(&url).send().await {
        Ok(resp) => {
            let status = resp.status();
            let headers = resp.headers().clone();
            let body = resp.text().await.unwrap_or_default();

            // Detect Spanner gateway interception:
            // 1. Body contains login error code (HTTP 200 with JSON error)
            // 2. HTTP 401 Unauthorized (gateway auth rejection)
            // 3. Redirect to login page (HTTP 302 with login URL)
            let is_gateway = body.contains("USER_NOT_LOGIN")
                || body.contains("buserviceErrorCode")
                || status == reqwest::StatusCode::UNAUTHORIZED
                || (status.is_redirection()
                    && headers
                        .get("location")
                        .and_then(|v| v.to_str().ok())
                        .map_or(false, |loc| loc.contains("Login") || loc.contains("login")));

            if is_gateway {
                if !structured_mode {
                    eprintln!(
                        "[network] gateway login required (HTTP {}) → Office",
                        status
                    );
                }
                NetworkEnv::Office
            } else {
                if !structured_mode {
                    eprintln!("[network] direct response (HTTP {}) → Prod", status);
                }
                NetworkEnv::Prod
            }
        }
        Err(e) => {
            if !structured_mode {
                eprintln!("[network] probe failed: {} → Prod", e);
            }
            NetworkEnv::Prod
        }
    }
}

/// Check if a URL points to localhost.
pub(super) fn is_localhost_url(url: &str) -> bool {
    let without_scheme = url
        .strip_prefix("https://")
        .or_else(|| url.strip_prefix("http://"))
        .unwrap_or(url);
    let host = without_scheme.split('/').next().unwrap_or("");
    let host = host.split(':').next().unwrap_or(host);
    host == "localhost" || host == "127.0.0.1" || host == "::1"
}

/// Create a BCS client with optional cookie and OAuth headers.
/// An empty `token` means no bot token is available; the client is built
/// without Bearer auth (cookie / OAuth headers, if any, still apply).
pub(super) fn create_client(
    bcs_url: &str,
    token: &str,
    cookie: Option<&str>,
    oauth_headers: Option<&HashMap<String, String>>,
) -> BcsClient {
    let mut client = if let Some(oauth_headers) = oauth_headers {
        let mut client = if token.is_empty() {
            let mut c = BcsClient::new(bcs_url);
            c.set_oauth_headers(oauth_headers.clone());
            c
        } else {
            BcsClient::with_token_and_oauth(bcs_url, token, oauth_headers.clone())
        };
        if let Some(cookie) = cookie {
            client.set_cookie(cookie);
        }
        client
    } else if token.is_empty() {
        let mut client = BcsClient::new(bcs_url);
        if let Some(cookie) = cookie {
            client.set_cookie(cookie);
        }
        client
    } else if let Some(cookie) = cookie {
        BcsClient::with_token_and_cookie(bcs_url, token, cookie)
    } else {
        BcsClient::with_token(bcs_url, token)
    };
    client.set_actor_id(bcs_cli::CallerContext::from_env_with_token(Some(token)).expect("validated caller context").actor_id()).expect("validated Actor");
    client.set_client_identity(format!("bcs-cli/{}", env!("CARGO_PKG_VERSION")));
    if let Ok(traceparent) = std::env::var("TRACEPARENT") {
        if let Err(error) = client.set_traceparent(traceparent.trim()) {
            warn!(error = %error, "Ignoring invalid TRACEPARENT from tool environment");
        }
    }
    client
}

/// Run the CLI.
///
/// Kept `pub` so an internal build can reuse this whole module (via `#[path]`)
/// and link an Ant-side OAuth provider — see the ocb overlay crate
/// `crates/tools/bcs-cli-internal`. The body is identical to the legacy
/// `#[tokio::main] async fn main`; only the entry is split out.
pub async fn run() -> Result<()> {
    let cli = Cli::parse();

    // The preview producer is intentionally dispatched before URL resolution,
    // network probing, authentication, logging setup, or service discovery.
    if let Commands::Collaboration {
        command:
            CollaborationCommands::Preview {
                file,
                title,
                document_id,
                parent_snapshot_id,
                snapshot_id,
            },
        ..
    } = &cli.command
    {
        let output = collaboration_snapshot::build_preview(
            collaboration_snapshot::PreviewOptions {
                file,
                title: title.as_deref(),
                document_id: document_id.as_deref(),
                parent_snapshot_id: parent_snapshot_id.as_deref(),
                snapshot_id: snapshot_id.as_deref(),
            },
        )?;
        // Unlike network/query commands, preview's primary stdout artifact is
        // the message itself. Structured output is therefore opt-in with
        // --json so bots can forward the default output verbatim.
        if cli.json && !cli.no_json {
            println!("{}", serde_json::to_string(&output)?);
        } else {
            println!("{}", output.message);
        }
        return Ok(());
    }

    // Setup logging
    let level = match cli.log_level.to_lowercase().as_str() {
        "trace" => Level::TRACE,
        "debug" => Level::DEBUG,
        "info" => Level::INFO,
        "warn" => Level::WARN,
        "error" => Level::ERROR,
        _ => Level::INFO,
    };
    let structured_mode = is_structured_mode(&cli);
    let log_file = build_log_file_path();

    // Signal structured mode to oauth.rs (which can't access the CLI struct)
    if structured_mode {
        oauth::set_structured_mode(true);
    }

    // Always write logs to file regardless of --no-json flag
    if let Some(parent) = log_file.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let file = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(&log_file)?;
    FmtSubscriber::builder()
        .with_max_level(level)
        .with_target(false)
        .with_writer(std::sync::Mutex::new(file))
        .compact()
        .init();

    bcs_cli::CallerContext::new(None, std::env::var("BCN_ACTOR_BOT_ID").ok().as_deref())?;

    // Get current environment (defaults to "dev")
    let env = get_current_env();

    // Determine BCS URL: CLI arg > env var > session.json > compiled default > local
    // Note: bcs_url resolution is deferred for commands that don't need it (e.g., --web mode).
    let bcs_url = resolve_bcs_url(&cli).unwrap_or_default();

    // Determine cookie: CLI arg > env var
    let bcs_cookie = cli.cookie.or_else(|| std::env::var("BCS_COOKIE").ok());

    // Debug mode: print all HTTP communications (only available in debug builds)
    #[cfg(debug_assertions)]
    let debug = cli.debug || std::env::var("BCS_DEBUG").is_ok_and(|v| v == "true");
    #[cfg(not(debug_assertions))]
    let debug = false;
    if debug {
        eprintln!(
            "\x1b[2m[→BCS] Environment: {} | BCS URL: {}\x1b[0m",
            env, bcs_url
        );
        if bcs_cookie.is_some() {
            eprintln!("\x1b[2m[→BCS] Cookie: (set)\x1b[0m");
        }
    }

    // Resolve network environment and OAuth headers.
    // Priority: tc_sdb_nenv env var > auto-detect via health probe.
    // Skip network probing when bcs_url is empty (e.g., --web mode doesn't need BCS API).
    let (_network_env, oauth_headers): (NetworkEnv, Option<HashMap<String, String>>) = if bcs_url
        .is_empty()
    {
        (NetworkEnv::Prod, None)
    } else {
        let env = match std::env::var("tc_sdb_nenv").ok().as_deref() {
            Some("production") => NetworkEnv::Prod,
            Some(_) => NetworkEnv::Office,
            None => detect_network_env(&bcs_url, structured_mode).await,
        };
        if debug {
            eprintln!("\x1b[2m[→BCS] Network: {:?}\x1b[0m", env);
        }

        let headers = if env == NetworkEnv::Office {
            if AUTH_VIA_AGENT_PASS {
                let err_msg = if let Ok(bot_data_dir) = std::env::var("BOT_DATA_DIR") {
                    let bot_data_path = Path::new(&bot_data_dir);

                    if let Ok(Some(session)) = load_optional_session_info() {
                        if let Some(ref bot_uuid) = session.bot_uuid {
                            if !session.token.is_empty() && !bot_uuid.is_empty() {
                                let summary = agentpass::load_bot_summary(bot_data_path);

                                info!("尝试 AgentPass 注册，bot_uuid: {}", bot_uuid);

                                match agentpass::try_register_and_auth(
                                    &session.token,
                                    bot_uuid,
                                    &summary,
                                    structured_mode,
                                )
                                .await
                                {
                                    Ok(()) => {
                                        info!("AgentPass 注册流程完成");
                                        None
                                    }
                                    Err(e) => Some(format!("AgentPass 注册失败: {}", e)),
                                }
                            } else {
                                Some(
                                    "AgentPass auth failed: token or bot_uuid is empty".to_string(),
                                )
                            }
                        } else {
                            Some("AgentPass auth failed: session has no bot_uuid".to_string())
                        }
                    } else {
                        Some("AgentPass auth failed: no session info found (check BOT_DATA_DIR/.bcs/session.json)".to_string())
                    }
                } else {
                    Some("AgentPass auth failed: BOT_DATA_DIR not set".to_string())
                };

                if let Some(msg) = err_msg {
                    if structured_mode {
                        emit_structured_result(&StructuredResult {
                            status: "agentpass_auth_failed".to_string(),
                            message: Some(msg),
                            network_env: Some("office".to_string()),
                            auth_url: None,
                            timeout_secs: None,
                            log_file: Some(log_file.display().to_string()),
                        });
                        return Ok(());
                    } else {
                        return Err(anyhow!(msg));
                    }
                }

                info!("auth_via_agent_pass enabled, skipping OAuth");
                None
            } else {
                info!("Office network detected, obtaining OAuth2 authentication...");
                let (client_id, client_secret) = resolve_oauth_credentials();
                let log_file_str = log_file.display().to_string();
                let on_auth_required: Option<oauth::AuthRequiredCallback> = if structured_mode {
                    Some(Box::new(move |auth_url: &str| {
                        emit_structured_result(&StructuredResult {
                            status: "auth_required".to_string(),
                            message: Some("OAuth2 authorization required. Waiting for browser authorization...".to_string()),
                            network_env: Some("office".to_string()),
                            auth_url: Some(auth_url.to_string()),
                            timeout_secs: Some(120),
                            log_file: Some(log_file_str),
                        });
                        use std::io::Write;
                        let _ = std::io::stdout().flush();
                    }))
                } else {
                    None
                };
                match oauth::try_get_oauth_headers(client_id, client_secret, on_auth_required).await
                {
                    Ok(headers) => Some(headers),
                    Err(e) => {
                        if structured_mode {
                            emit_structured_result(&StructuredResult {
                                status: classify_auth_error_message(&e.message).to_string(),
                                message: Some(e.message),
                                network_env: Some("office".to_string()),
                                auth_url: e.auth_url,
                                timeout_secs: Some(120),
                                log_file: Some(log_file.display().to_string()),
                            });
                            return Ok(());
                        }
                        return Err(e.into());
                    }
                }
            }
        } else {
            None
        };
        (env, headers)
    };

    let ctx = CliContext {
        bcs_url, bcs_cookie, oauth_headers, structured_mode, json: cli.json, debug,
    };
    dispatch::execute(ctx, cli.command).await
}
