//! BCS CLI - Command-line tools for Bot Coordination Service.
//!
//! This binary provides CLI commands for:
//! - Bot lifecycle (onboard)
//! - Bot discovery (list, discover)
//! - Group collaboration (request, confirm, create)
//! - Cross-bot communication (chat)
//!
//! # Configuration
//!
//! BCS CLI can be configured via:
//! 1. `--url` (highest priority)
//! 2. `BCS_API_BASE_URL`
//! 3. `MOLTIS_BCS_URL`
//! 4. Session file: `$BOT_DATA_DIR/.bcs/session.json`
//! 5. Runtime-selected compiled distribution default
//! 6. Default local URL (lowest priority)
//!
//! # Environment-Based Configuration
//!
//! Distribution builds may compile both pre and production defaults into one
//! binary. Runtime environment priority is `AGENTCLAW_ENV`, `env`, then the
//! server environment chain. `pre`/`prepub` selects pre; every other value
//! selects production. Public builds omit both compiled defaults.
//!
//! # Token Discovery
//!
//! Token is discovered in the following order:
//! 1. `--token` CLI argument
//! 2. `BCN_BOT_TOKEN` environment variable (set by BCN plugin)
//! 3. `$BOT_DATA_DIR/.bcs/session.json` file (written by BCN plugin)
//!
//! Note: bcs-cli is stateless - it only READS session files, never writes.
//! Session persistence is handled by the BCN plugin (moltis-bcn crate).
//!
//! # Usage
//!
//! ```bash
//! # Token auto-discovered from env var or session file
//! bcs-cli onboard --name "My Bot" --summary "An assistant bot"
//!
//! # Or specify token explicitly
//! bcs-cli onboard --token <token> --name "My Bot" --summary "An assistant bot"
//!
//! # Use pre-production environment
//! env=pre bcs-cli health
//! ```

// `agentpass` is a bin-local module (dead code here: `AUTH_VIA_AGENT_PASS = false`).
// It stays as `src/agentpass.rs` so the internal `#[path]` reuse of this file
// resolves it identically.
mod collaboration_output;
mod agentpass;
mod collaboration_snapshot;
// `oauth` is now a `pub mod` on the `bcs_cli` library (public extension point,
// resolved via `inventory`). Public builds link no provider and fall back to a
// stub; internal builds link an Ant provider that performs the real flow.
use bcs_cli::oauth;

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::path::{Path, PathBuf};

use anyhow::{Result, anyhow};
#[cfg(debug_assertions)]
use clap::ArgAction;
use clap::{Parser, Subcommand};
use serde::{Deserialize, Serialize};
use serde_json::json;
use tracing::{Level, debug, info, warn};
use tracing_subscriber::FmtSubscriber;

use bcs_cli::{
    BcsClient, ChatAsyncError, ChatRunOutcome, CreateCustomGroupOptions,
    RunSessionCollaborationOptions,
};
use bcs_protocol::{BCS_PROTOCOL_VERSION, BotConnectParams};

// disable agentpass, agentpass token should be auto injected into the http headers
const AUTH_VIA_AGENT_PASS: bool = false;
const DEFAULT_GROUP_BATCH_SIZE: u64 = 20;

#[derive(Debug, Serialize, Default)]
struct StructuredResult {
    status: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    message: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    network_env: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    auth_url: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    timeout_secs: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    log_file: Option<String>,
}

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

fn emit_structured_result(result: &StructuredResult) {
    println!(
        "{}",
        serde_json::to_string(result)
            .unwrap_or_else(|_| "{\"status\":\"request_failed\"}".to_string())
    );
}

fn classify_auth_error_message(msg: &str) -> &'static str {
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

/// Resolve OAuth2 client credentials: env var override > compiled-in defaults.
fn resolve_oauth_credentials() -> (String, String) {
    let client_id = std::env::var("BCS_OAUTH_CLIENT_ID")
        .unwrap_or_else(|_| oauth::default_oauth_client_id().to_string());
    let client_secret = std::env::var("BCS_OAUTH_CLIENT_SECRET")
        .unwrap_or_else(|_| oauth::default_oauth_client_secret().to_string());
    (client_id, client_secret)
}

/// Get current environment from `AGENTCLAW_ENV` or `env` variable.
/// Priority: `AGENTCLAW_ENV` > `env` > `SERVER_ENV` chain > "dev" (default)
fn get_current_env() -> String {
    std::env::var("AGENTCLAW_ENV")
        .or_else(|_| std::env::var("env"))
        .unwrap_or_else(|_| bcs_config::resolve_env_str())
}

// ============================================================================
// Token Discovery
// ============================================================================

/// Session info saved by BCN plugin (read-only for bcs-cli).
#[derive(Debug, Clone, Serialize, Deserialize)]
struct SessionInfo {
    #[serde(default)]
    pub bot_uuid: Option<String>,
    pub token: String,
    #[serde(default)]
    pub bcs_url: Option<String>,
    #[serde(default)]
    pub api_base_url: Option<String>,
}

/// Network environment for BCS CLI.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum NetworkEnv {
    /// Office network - requires OAuth2 authentication through company gateway.
    Office,
    /// Production network - uses bot token only (default).
    Prod,
}

fn session_file_path(data_dir: impl AsRef<Path>) -> PathBuf {
    data_dir.as_ref().join(".bcs").join("session.json")
}

fn get_optional_session_file_path() -> Option<PathBuf> {
    std::env::var("BOT_DATA_DIR").ok().map(session_file_path)
}

fn load_session_info_from_path(session_file: &Path) -> Result<Option<SessionInfo>> {
    if !session_file.exists() {
        return Ok(None);
    }

    let content = std::fs::read_to_string(session_file)
        .map_err(|e| anyhow!("Failed to read session file {:?}: {}", session_file, e))?;

    let session: SessionInfo = serde_json::from_str(&content)
        .map_err(|e| anyhow!("Failed to parse session file {:?}: {}", session_file, e))?;

    Ok(Some(session))
}

fn load_optional_session_info() -> Result<Option<SessionInfo>> {
    let Some(session_file) = get_optional_session_file_path() else {
        return Ok(None);
    };
    load_session_info_from_path(&session_file)
}

fn normalize_bcs_api_url(raw: &str) -> Option<String> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return None;
    }

    let mut url = reqwest::Url::parse(trimmed).ok()?;
    match url.scheme() {
        "ws" => url.set_scheme("http").ok()?,
        "wss" => url.set_scheme("https").ok()?,
        "http" | "https" => {}
        _ => return None,
    }

    url.set_query(None);
    url.set_fragment(None);

    let normalized_path = match url.path() {
        "/" | "" => "/".to_string(),
        path if path.ends_with("/ws/bot") => {
            let stripped = path.trim_end_matches("/ws/bot").trim_end_matches('/');
            if stripped.is_empty() {
                "/".to_string()
            } else {
                stripped.to_string()
            }
        }
        path => path.trim_end_matches('/').to_string(),
    };
    url.set_path(&normalized_path);

    Some(url.as_str().trim_end_matches('/').to_string())
}

fn normalize_bcs_ws_url(raw: &str) -> Option<String> {
    let normalized_api_url = normalize_bcs_api_url(raw)?;
    let mut url = reqwest::Url::parse(&normalized_api_url).ok()?;
    match url.scheme() {
        "http" => url.set_scheme("ws").ok()?,
        "https" => url.set_scheme("wss").ok()?,
        "ws" | "wss" => {}
        _ => return None,
    }

    let ws_path = match url.path() {
        "/" | "" => "/ws/bot".to_string(),
        path => format!("{}/ws/bot", path.trim_end_matches('/')),
    };
    url.set_path(&ws_path);

    Some(url.to_string())
}

fn normalize_url_from_source(raw: String, source: &str) -> Result<String> {
    normalize_bcs_api_url(&raw)
        .ok_or_else(|| anyhow!("Invalid BCS API URL from {}: {}", source, raw))
}

fn resolve_env_bcs_url() -> Result<Option<String>> {
    if let Ok(url) = std::env::var("BCS_API_BASE_URL") {
        return normalize_url_from_source(url, "BCS_API_BASE_URL").map(Some);
    }

    if let Ok(url) = std::env::var("MOLTIS_BCS_URL") {
        return normalize_url_from_source(url, "MOLTIS_BCS_URL").map(Some);
    }

    Ok(None)
}

fn resolve_session_bcs_url() -> Result<Option<String>> {
    let Some(session) = load_optional_session_info()? else {
        return Ok(None);
    };

    let Some(raw_url) = session
        .api_base_url
        .as_deref()
        .or(session.bcs_url.as_deref())
    else {
        return Ok(None);
    };

    normalize_url_from_source(raw_url.to_string(), "$BOT_DATA_DIR/.bcs/session.json").map(Some)
}

fn resolve_bcs_url(cli: &Cli) -> Result<String> {
    if let Some(url) = cli.url.as_ref() {
        return normalize_url_from_source(url.clone(), "--url");
    }

    if let Some(url) = resolve_env_bcs_url()? {
        return Ok(url);
    }

    if let Some(url) = resolve_session_bcs_url()? {
        return Ok(url);
    }

    if let Some(url) = bcs_cli::resolve_compiled_distribution_default_url()? {
        return Ok(url);
    }

    let default_url = "http://127.0.0.1:21000";
    info!(
        "No BCS URL configured, defaulting to local BCS: {}",
        default_url
    );
    normalize_url_from_source(default_url.to_string(), "default (local)")
}

/// Discover authentication token from various sources.
///
/// Priority:
/// 1. Explicit token argument (--token)
/// 2. BCN_BOT_TOKEN environment variable (set by BCN plugin for child processes)
/// 3. $BOT_DATA_DIR/.bcs/session.json file (written by BCN plugin)
///
/// Returns an empty string when no token source is available, allowing the CLI
/// to proceed without authentication (the server will reject if auth is required).
///
/// Note: bcs-cli is stateless - it only READS session files, never writes.
fn discover_token(explicit_token: Option<&str>) -> Result<String> {
    let caller = bcs_cli::CallerContext::from_env_with_token(explicit_token)?;
    if std::env::var("BCN_AUTH_MODE").ok().as_deref() == Some("agentpass-subbots") {
        return Ok(caller.select_token(explicit_token, None, None).unwrap_or_default().to_string());
    }
    // 1. Use explicit token if provided
    if let Some(token) = explicit_token {
        if !token.is_empty() {
            return Ok(token.to_string());
        }
    }

    // 2. Check BCN_BOT_TOKEN environment variable (set by BCN plugin for child processes)
    if let Ok(token) = std::env::var("BCN_BOT_TOKEN") {
        if !token.is_empty() {
            debug!("Using BCN_BOT_TOKEN from environment");
            return Ok(token);
        }
    }

    // 3. Check session file in BOT_DATA_DIR (optional — missing dir or file is not an error)
    if let Some(session_file) = get_optional_session_file_path() {
        if let Some(session) = load_session_info_from_path(&session_file)? {
            if !session.token.is_empty() {
                debug!("Using token from session file");
                return Ok(session.token);
            }
        }
    }

    // No token found — return empty to allow unauthenticated requests.
    debug!("No token found, proceeding without authentication");
    Ok(String::new())
}

/// Get optional token from CLI argument.
fn get_token(token_arg: Option<&str>) -> Result<String> {
    discover_token(token_arg)
}

/// Resolve the current bot's UUID from session file.
///
/// Priority:
/// 1. $BOT_DATA_DIR/.bcs/session.json `bot_uuid` field
///
/// This is used by friend/visibility commands that operate on "my" bot
/// without requiring the user to specify their own bot_uuid.
async fn resolve_my_bot_uuid(client: &BcsClient) -> Result<String> {
    if let Some(actor) = bcs_cli::CallerContext::from_env_with_token(client.token())?.actor_id() { return Ok(actor.into()); }
    if let Ok(Some(session)) = load_optional_session_info() {
        if client.token().is_some_and(|token| !token.is_empty() && token == session.token) {
            if let Some(uuid) = session.bot_uuid.filter(|uuid| !uuid.is_empty()) { return Ok(uuid); }
        }
    }
    client.current_bot_uuid().await
}

/// Parse a `--input` / `--meta` style argument: a `@file.json` reference is
/// loaded from disk; anything else is parsed directly as JSON. The leading
/// `@` is *only* a file marker when followed by a non-empty path.
fn parse_json_arg(raw: &str) -> Result<serde_json::Value> {
    if let Some(path) = raw.strip_prefix('@') {
        if path.is_empty() {
            return Err(anyhow!("'@' must be followed by a file path"));
        }
        let content =
            std::fs::read_to_string(path).map_err(|e| anyhow!("Failed to read {}: {}", path, e))?;
        serde_json::from_str(&content).map_err(|e| anyhow!("Invalid JSON in {}: {}", path, e))
    } else {
        serde_json::from_str(raw).map_err(|e| anyhow!("Invalid JSON literal: {}", e))
    }
}

/// Auto-detect network environment by probing the BCS URL.
///
/// Sends an unauthenticated GET to `$bcs_url/health`. If the Spanner gateway
/// intercepts with a login redirect (body contains "USER_NOT_LOGIN"),
/// we're on the office network and need OAuth2. Otherwise, assume prod.
/// Localhost URLs skip the probe entirely (always Prod).
async fn detect_network_env(bcs_url: &str, structured_mode: bool) -> NetworkEnv {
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
fn is_localhost_url(url: &str) -> bool {
    let without_scheme = url
        .strip_prefix("https://")
        .or_else(|| url.strip_prefix("http://"))
        .unwrap_or(url);
    let host = without_scheme.split('/').next().unwrap_or("");
    let host = host.split(':').next().unwrap_or(host);
    host == "localhost" || host == "127.0.0.1" || host == "::1"
}

const BCS_CLI_VERSION: &str = concat!(
    env!("CARGO_PKG_VERSION"),
    " (",
    env!("GIT_COMMIT_HASH"),
    " ",
    env!("BUILD_DATE"),
    ")",
);

/// CLI tools for Bot Coordination Service.
#[derive(Parser)]
#[command(name = "bcs-cli")]
#[command(version = BCS_CLI_VERSION)]
#[command(about = "CLI tools for Bot Coordination Service", long_about = None)]
struct Cli {
    /// BCS API base URL (also reads BCS_API_BASE_URL/MOLTIS_BCS_URL)
    #[arg(short, long, env = "MOLTIS_BCS_URL")]
    url: Option<String>,

    /// Cookie header for authentication (also reads BCS_COOKIE)
    #[arg(short, long, env = "BCS_COOKIE")]
    cookie: Option<String>,

    /// Log level
    #[arg(short, long, default_value = "info")]
    log_level: String,

    /// Output in JSON format (default: enabled). Use --no-json for interactive/human mode.
    #[arg(short, long)]
    json: bool,

    /// Disable JSON output for interactive/human use
    #[arg(long)]
    no_json: bool,

    /// Debug mode - print HTTP request/response details
    #[cfg(debug_assertions)]
    #[arg(short = 'D', long, env = "BCS_DEBUG", action = ArgAction::SetTrue)]
    debug: bool,

    #[command(subcommand)]
    command: Commands,
}

/// Print HTTP request in debug mode
macro_rules! debug_request {
    ($debug:expr, $method:expr, $endpoint:expr, $body:expr) => {
        if $debug {
            eprintln!("\x1b[2m[→BCS] {} {}", $method, $endpoint);
            if !$body.is_null() {
                eprintln!(
                    "    Body: {}",
                    serde_json::to_string(&$body).unwrap_or_default()
                );
            }
            eprintln!("\x1b[0m");
        }
    };
}

/// Print HTTP response in debug mode
macro_rules! debug_response {
    ($debug:expr, $status:expr, $body:expr) => {
        if $debug {
            eprintln!("\x1b[2m[←BCS] Status: {}", $status);
            eprintln!(
                "    {}",
                serde_json::to_string_pretty(&$body).unwrap_or_default()
            );
            eprintln!("\x1b[0m");
        }
    };
}

mod bot;
mod collaboration;
mod commands;
mod dispatch;
mod groups;
mod service;
mod session;
mod social;

use bot::*;
use collaboration::*;
use commands::*;
use groups::*;
use service::*;
use session::*;
use social::*;

struct CliContext {
    bcs_url: String,
    bcs_cookie: Option<String>,
    oauth_headers: Option<HashMap<String, String>>,
    structured_mode: bool,
    json: bool,
    debug: bool,
}

impl CliContext {
    fn client(&self, token: Option<&str>) -> Result<BcsClient> {
        Ok(create_client(
            &self.bcs_url,
            &get_token(token)?,
            self.bcs_cookie.as_deref(),
            self.oauth_headers.as_ref(),
        ))
    }
}

/// Create a BCS client with optional cookie and OAuth headers.
/// An empty `token` means no bot token is available; the client is built
/// without Bearer auth (cookie / OAuth headers, if any, still apply).
fn create_client(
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

/// Binary entry. Delegates to [`run`] so the internal overlay can reuse this
/// module (`#[path]`) and call `run()` directly under its own runtime.
fn main() -> Result<()> {
    let runtime = tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()?;
    runtime.block_on(run())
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

// ============================================================================
// Tests
// ============================================================================

#[cfg(test)]
mod tests {
    use super::*;
    use clap::{Parser, error::ErrorKind};
    use serial_test::serial;
    use std::io::Write;
    use tempfile::TempDir;

    // Helper to safely set env var
    #[allow(unsafe_code)]
    fn safe_set_var(key: &str, value: impl AsRef<std::ffi::OsStr>) {
        unsafe {
            std::env::set_var(key, value);
        }
    }

    // Helper to safely remove env var
    #[allow(unsafe_code)]
    fn safe_remove_var(key: &str) {
        unsafe {
            std::env::remove_var(key);
        }
    }

    fn write_session_file(temp_dir: &TempDir, value: serde_json::Value) {
        let session_dir = temp_dir.path().join(".bcs");
        std::fs::create_dir_all(&session_dir).unwrap();
        let session_file = session_dir.join("session.json");
        let mut file = std::fs::File::create(session_file).unwrap();
        file.write_all(serde_json::to_string_pretty(&value).unwrap().as_bytes())
            .unwrap();
    }

    include!("tests/group_context.rs");
    include!("tests/collaboration.rs");
    include!("tests/configuration.rs");
    include!("tests/chat.rs");
    include!("tests/session.rs");
}

#[cfg(test)]
mod retired_service_policy_tests {
    use super::*;
    #[test]
    fn service_invoke_rejects_retired_callback_flag() {
        assert!(Cli::try_parse_from(["bcs-cli", "service", "invoke", "--group", "g", "--baas-session-id", "old-target"]).is_err());
    }
}
