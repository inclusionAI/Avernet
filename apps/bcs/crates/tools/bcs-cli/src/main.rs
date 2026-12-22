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

fn emit_structured_result(result: &StructuredResult) {
    println!(
        "{}",
        serde_json::to_string(result)
            .unwrap_or_else(|_| "{\"status\":\"request_failed\"}".to_string())
    );
}

/// Resolve OAuth2 client credentials: env var override > compiled-in defaults.
fn resolve_oauth_credentials() -> (String, String) {
    let client_id = std::env::var("BCS_OAUTH_CLIENT_ID")
        .unwrap_or_else(|_| oauth::default_oauth_client_id().to_string());
    let client_secret = std::env::var("BCS_OAUTH_CLIENT_SECRET")
        .unwrap_or_else(|_| oauth::default_oauth_client_secret().to_string());
    (client_id, client_secret)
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

#[derive(Subcommand)]
enum Commands {
    /// Health check for BCS (no authentication required)
    Health,

    /// Connect to BCS network via HTTP (alternative to WebSocket)
    /// Returns a session token for subsequent API calls.
    Connect {
        /// Optional token from previous session for reconnection
        #[arg(short, long)]
        token: Option<String>,

        /// Optional preconfigured bot_id
        #[arg(long)]
        bot_id: Option<String>,
    },

    /// Onboard to the BCS network - register bot details after WebSocket connection
    Onboard {
        /// Authentication token (auto-discovered if not provided)
        #[arg(short, long)]
        token: Option<String>,

        /// Bot display name
        #[arg(short = 'n', long)]
        name: String,

        /// Bot capability summary
        #[arg(long)]
        summary: Option<String>,

        /// Skills (comma-separated or JSON array)
        #[arg(short, long)]
        skills: Option<String>,

        /// Domains (comma-separated)
        #[arg(short, long)]
        domains: Option<String>,

        /// Scopes (comma-separated)
        #[arg(long)]
        scopes: Option<String>,

        /// Channel bindings for message routing (JSON format)
        /// Example: '{"antding":{"binding_key":"11111111"},"wechat":{"binding_key":"vid_1294"}}'
        #[arg(long)]
        binding_channels: Option<String>,

        /// Output a web registration URL instead of calling the onboard API directly.
        #[arg(long)]
        web: bool,
    },

    /// List all registered bots
    List {
        /// Authentication token (auto-discovered if not provided)
        #[arg(short, long)]
        token: Option<String>,
    },

    /// Get a specific bot's info
    Get {
        /// Authentication token (auto-discovered if not provided)
        #[arg(short, long)]
        token: Option<String>,

        /// Bot UUID to get info for
        bot_uuid: String,
    },

    /// Discover bots by query
    Discover {
        /// Authentication token (auto-discovered if not provided)
        #[arg(short, long)]
        token: Option<String>,

        /// Search query
        #[arg(short, long)]
        query: Option<String>,

        /// Require an exact skill match (repeat for multiple required skills)
        #[arg(long = "skill")]
        skills: Vec<String>,

        /// Filter by visibility ("public" or "protected")
        #[arg(long)]
        visibility: Option<String>,

        /// Return bots that this bot can collaborate with (public + friends).
        /// Pass a bot_uuid to filter by collaboration eligibility.
        #[arg(long)]
        collaborate_bot: Option<String>,

        /// Organization code for scoped discovery.
        #[arg(long)]
        organization_code: Option<String>,

        /// Organization member role filter. Requires --organization-code.
        #[arg(long)]
        role: Option<String>,

        /// Output discover results in human-readable text instead of JSON
        #[arg(long)]
        no_json: bool,
    },

    /// Update bot status
    UpdateStatus {
        /// Authentication token (auto-discovered if not provided)
        #[arg(short, long)]
        token: Option<String>,

        /// Status (idle/busy/offline)
        #[arg(short, long)]
        status: String,

        /// Dynamic summary
        #[arg(short = 'm', long)]
        summary: Option<String>,

        /// Load (0.0-1.0)
        #[arg(short, long)]
        load: Option<f32>,
    },

    /// Create a group directly
    CreateGroup {
        /// Authentication token (auto-discovered if not provided)
        #[arg(short, long)]
        token: Option<String>,

        /// Create only the group, without an initial session or bootstrap run.
        /// Requires a server that supports create_initial_session=false.
        #[arg(long)]
        no_session: bool,

        /// Group ID (optional, auto-generated if not provided)
        #[arg(short, long, hide = true)]
        id: Option<String>,

        /// Driver bot ID for a regular chat group (required unless --manager is used)
        #[arg(long, required_unless_present = "manager", conflicts_with = "manager")]
        driver: Option<String>,

        /// Manager bot ID for a manager-worker group (required unless --driver is used)
        #[arg(long, required_unless_present = "driver", conflicts_with = "driver")]
        manager: Option<String>,

        /// Participants (comma-separated bot UUIDs, e.g. "bot1,20260412_abc:100005")
        #[arg(short, long)]
        participants: String,

        /// Provider routing tag for a participant; repeat as BOT_UUID=TAG
        #[arg(long = "participant-tag", value_name = "BOT_UUID=TAG")]
        participant_tags: Vec<String>,

        /// Group context (optional description of collaboration goal/background)
        #[arg(long)]
        context: Option<String>,

        /// Group topic (sets the group label)
        #[arg(long)]
        topic: Option<String>,
    },

    /// Validate, create, or run custom collaborations
    #[command(visible_alias = "collaborate")]
    Collaboration {
        /// Authentication token (auto-discovered if not provided)
        #[arg(short, long)]
        token: Option<String>,

        #[command(subcommand)]
        command: CollaborationCommands,
    },

    /// Get group info
    GetGroup {
        /// Authentication token (auto-discovered if not provided)
        #[arg(short, long)]
        token: Option<String>,

        /// Group ID
        #[arg(long)]
        id: String,
    },

    /// Fuse contexts from participants
    Fuse {
        /// Authentication token (auto-discovered if not provided)
        #[arg(short, long)]
        token: Option<String>,

        /// Group ID
        #[arg(long)]
        group: String,

        /// Question to fuse for
        #[arg(short, long)]
        question: String,

        /// Participants (comma-separated bot IDs)
        #[arg(short, long)]
        participants: String,

        /// Focus area
        #[arg(short, long)]
        focus: Option<String>,
    },

    /// List groups the authenticated human or bot formally participates in
    ListGroups {
        /// Authentication token (auto-discovered if not provided)
        #[arg(short, long)]
        token: Option<String>,

        /// Maximum number of groups to return in this batch
        #[arg(long, default_value_t = DEFAULT_GROUP_BATCH_SIZE)]
        batch_size: u64,

        /// Start listing at this zero-based group offset
        #[arg(long, default_value_t = 0)]
        offset: u64,

        /// Fetch all groups by following every batch
        #[arg(long)]
        all: bool,
    },

    /// Add a member to an existing group
    AddMember {
        /// Authentication token (auto-discovered if not provided)
        #[arg(short, long)]
        token: Option<String>,

        /// Group ID
        #[arg(long)]
        group: String,

        /// Bot UUID to add
        #[arg(long)]
        bot_uuid: String,
    },

    /// Chat with another bot (1:1 message via BCS routing)
    ///
    /// Uses the async submit + long-poll flow so long-running bot tasks
    /// (e.g. multi-step agent reasoning) are not subject to any single HTTP
    /// timeout on the client side.
    #[command(visible_alias = "invoke")]
    Chat {
        /// Authentication token (auto-discovered if not provided)
        #[arg(short, long)]
        token: Option<String>,

        /// Target bot UUID (the bot's unique identifier assigned by BCS)
        #[arg(short = 'b', long)]
        bot_uuid: String,

        /// Message to send
        #[arg(short, long)]
        message: String,

        /// Local polling budget in milliseconds (up to 24 hours).
        ///
        /// This never changes the BCS run or downstream bot execution timeout.
        /// Defaults to 30 minutes for the blocking flow, or 60 seconds when
        /// `--detach` is set (the local budget for observing the first ack).
        #[arg(long, value_parser = clap::value_parser!(u64).range(1..=86_400_000))]
        timeout_ms: Option<u64>,

        /// Optional stable session identifier. When provided, multiple calls
        /// land in the same session on the bot side so context is shared.
        #[arg(long)]
        session_id: Option<String>,

        /// Provider routing tag. Repeat to send multiple tags.
        #[arg(long = "tag", value_name = "TAG")]
        tags: Vec<String>,

        /// Response content mode: full or after-last-tool-call.
        #[arg(long, value_parser = ["full", "after-last-tool-call"], default_value = "after-last-tool-call")]
        response_mode: Option<String>,

        /// Per-poll HTTP wait budget in milliseconds.
        #[arg(long, default_value_t = 15_000u64, hide = true)]
        poll_wait_ms: u64,

        /// Return as soon as BCS durably accepts the request, including queued requests.
        #[arg(long, default_value_t = false)]
        detach: bool,

        /// Wait for downstream execution to start, without waiting for completion.
        #[arg(long, value_parser = ["running"], conflicts_with = "detach")]
        wait_until: Option<String>,

        /// Organization code for scoped A2A chat. This is request metadata only.
        #[arg(long)]
        organization_code: Option<String>,
    },

    /// Query or cancel an existing Direct A2A run.
    ChatRun {
        #[arg(short, long)]
        token: Option<String>,
        #[command(subcommand)]
        command: ChatRunCommands,
    },

    /// Update group status (coordinator/originator only)
    /// Use this to mark a group as completed or closed.
    GroupStatus {
        /// Authentication token (auto-discovered if not provided)
        #[arg(short, long)]
        token: Option<String>,

        /// Group ID
        #[arg(short, long)]
        group: String,

        /// New status (active/completed/closed/inactive)
        #[arg(short, long)]
        status: String,

        /// Optional reason for status change
        #[arg(short, long)]
        reason: Option<String>,
    },

    /// Terminate a group session (driver only)
    /// This marks the group as completed and broadcasts termination to participants.
    TerminateGroup {
        /// Authentication token (auto-discovered if not provided)
        #[arg(short, long)]
        token: Option<String>,

        /// Group ID
        #[arg(short, long)]
        group: String,
    },

    /// Manage Group Context entries through the BCN-compatible HTTP API.
    GroupContext {
        /// Authentication credential (auto-discovered if not provided)
        #[arg(short = 'a', long = "auth", value_name = "AUTH")]
        auth: Option<String>,

        #[command(subcommand)]
        command: GroupContextCommands,
    },

    /// Manage bot friendships (request, accept, reject, list)
    Friend {
        /// Authentication token (auto-discovered if not provided)
        #[arg(short, long)]
        token: Option<String>,

        #[command(subcommand)]
        command: FriendCommands,
    },

    /// Manage channel (IM bridge) bindings
    Channel {
        /// Authentication token (auto-discovered if not provided)
        #[arg(short, long)]
        token: Option<String>,

        #[command(subcommand)]
        command: ChannelCommands,
    },

    /// Get or set bot visibility (auto-resolves bot UUID from token)
    Visibility {
        /// Authentication token (auto-discovered if not provided)
        #[arg(short, long)]
        token: Option<String>,

        #[command(subcommand)]
        command: VisibilityCommands,
    },

    /// Manage sessions within a group (create, list, get, chat, messages)
    Session {
        /// Authentication token (auto-discovered if not provided)
        #[arg(short, long)]
        token: Option<String>,

        #[command(subcommand)]
        command: SessionCommands,
    },

    /// Drive a service-invocation flow on an existing group.
    ///
    /// Requires a bot token. The server records the caller as `bot:<bot_id>`.
    Service {
        /// Authentication token (auto-discovered if not provided)
        #[arg(short, long)]
        token: Option<String>,

        #[command(subcommand)]
        command: ServiceCommands,
    },
}

#[derive(Debug, Subcommand)]
enum ChatRunCommands {
    /// Read the run and its queue status.
    Status {
        #[arg(long)]
        run_id: String,
    },
    /// Request cancellation; a downstream abort may remain unconfirmed.
    Cancel {
        #[arg(long)]
        run_id: String,
    },
}

mod bot;
mod collaboration;
mod startup;
mod dispatch;
mod groups;
mod service;
mod session;
mod social;

use bot::*;
use collaboration::*;
pub use startup::run;
use startup::create_client;
#[cfg(test)]
use startup::{NetworkEnv, classify_auth_error_message, detect_network_env, is_localhost_url};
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
    fn client(&self, token_arg: Option<&str>) -> Result<BcsClient> {
        Ok(create_client(
            &self.bcs_url,
            &get_token(token_arg)?,
            self.bcs_cookie.as_deref(),
            self.oauth_headers.as_ref(),
        ))
    }
}

/// Binary entry. Delegates to [`run`] so the internal overlay can reuse this
/// module (`#[path]`) and call `run()` directly under its own runtime.
fn main() -> Result<()> {
    let runtime = tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()?;
    runtime.block_on(run())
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
