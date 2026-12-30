//! End-to-end HTTP verification for PR #5752 P2:
//! repeated `POST /admin/bots/{bot_uuid}/ensure` must preserve both the
//! dedicated `bcs_bots.agent_code` column and `bot_info.$.agent_code` JSON so
//! that new (column-only) nodes, mixed-deployment (new + legacy JSON-fallback)
//! nodes, and rolled-back legacy nodes all resolve the same Bot as
//! `registration_status = "registered"` via `GET /api/v1/collaboration/bots/me`
//! (both omitting and specifying `X-BCN-Actor-Bot-Id`).

#[allow(dead_code)]
mod helpers;

use std::net::SocketAddr;
use std::sync::Arc;

use async_trait::async_trait;
use bcs::agent_identity::AgentIdentityFactoryRegistration;
use bcs::{BcsServer, BotRegistryCoreService, ServiceError, ServiceResult};
use bcs_db_api::{DbPlugin, DbRow, DbStatement, DbValue as Value, db_get_column, db_get_column_opt};
use bcs_db_local::LocalSqliteDbPlugin;
use bcs_http::service_key::{ApiKeyEntry, sha256_hex};
use bcs_service_api::port::agent_identity::{
    AgentIdentityError, AgentIdentityPort, VerifiedAgentIdentity,
};
use bcs_service_api::types::AgentBotRegistration;
use bcs_service_api::types::agent_registration::{AgentBotQuery, AgentBotRecord};
use bcs_service_api::ProviderAuthMode;
use serde_json::{Value as JsonValue, json};

const SERVICE_KEY: &str = "e2e-ensure-service-key-secret";
const OWNER_STAFF_NO: &str = "85020";

const PLAIN_BOT_ID: &str = "bot-ensure-plain-1";
const PLAIN_AGENT_CODE: &str = "agent-e2e-plain-001";
const PLAIN_AGENTPASS: &str = "eyJhbGciOiJub25lIn0.plain-single-bot-agentpass.sig";

const UPDATED_AGENT_CODE: &str = "agent-e2e-plain-002";
const UPDATED_AGENTPASS: &str = "dummy.updated.agentpass";

const PROVIDER_ID: &str = "provider-e2e-ensure";
const PROVIDER_BOT_ID: &str = "bot-ensure-provider-1";
const PROVIDER_AGENT_CODE: &str = "agent-e2e-provider-001";
const PROVIDER_AGENTPASS: &str = "eyJhbGciOiJub25lIn0.provider-single-bot-agentpass.sig";

struct StaticTestAgentIdentity;

#[async_trait]
impl AgentIdentityPort for StaticTestAgentIdentity {
    async fn verify(&self, token: &str) -> Result<VerifiedAgentIdentity, AgentIdentityError> {
        match token {
            PLAIN_AGENTPASS => Ok(VerifiedAgentIdentity {
                agent_code: PLAIN_AGENT_CODE.to_string(),
            }),
            UPDATED_AGENTPASS => Ok(VerifiedAgentIdentity {
                agent_code: UPDATED_AGENT_CODE.to_string(),
            }),
            PROVIDER_AGENTPASS => Ok(VerifiedAgentIdentity {
                agent_code: PROVIDER_AGENT_CODE.to_string(),
            }),
            _ => Err(AgentIdentityError::InvalidToken),
        }
    }
}

fn build_test_agent_identity() -> Arc<dyn AgentIdentityPort> {
    Arc::new(StaticTestAgentIdentity)
}

inventory::submit! {
    AgentIdentityFactoryRegistration {
        name: "e2e-ensure-agent-code-test-agentpass",
        build: build_test_agent_identity,
    }
}

/// Minimal `BotRegistryCoreService` implementing the pre-PR-5752 legacy SQL
/// lookup (`b.agent_code = ? OR (b.agent_code IS NULL AND json_extract(...))`)
/// against the same shared SQLite file, used to run a live HTTP mixed-deployment
/// and rollback peer serving `GET /api/v1/collaboration/bots/me`.
struct LegacyFallbackRegistry {
    db: Arc<LocalSqliteDbPlugin>,
}

impl LegacyFallbackRegistry {
    async fn query_legacy_agent_bots(
        &self,
        query: &AgentBotQuery,
    ) -> ServiceResult<Vec<AgentBotRecord>> {
        let env = bcs_config::resolve_env_str();
        let mut sql = "SELECT b.bot_uuid, b.name, b.bot_info, b.created_by, b.status, \
            COALESCE(b.agent_code, json_extract(b.bot_info, '$.agent_code')) AS matched_agent_code, \
            COALESCE(b.provider_id, binding.provider_id) AS provider_id, \
            COALESCE(b.provider_bot_ref, binding.provider_bot_ref) AS provider_bot_ref, \
            p.config AS provider_config, p.disabled AS provider_disabled, \
            binding.disabled AS binding_disabled \
            FROM bcs_bots b LEFT JOIN bcs_provider_bot_bindings binding \
            ON binding.bot_uuid=b.bot_uuid AND binding.env=b.env \
            LEFT JOIN bcs_providers p ON p.provider_id=COALESCE(b.provider_id,binding.provider_id) AND p.env=b.env \
            WHERE b.env=? AND COALESCE(b.is_deleted,0)=0 AND COALESCE(b.actor_kind,'bot')='bot'"
            .to_string();
        let mut params = vec![Value::from(env)];
        if !query.agent_code.is_empty() {
            sql.push_str(
                " AND (b.agent_code=? OR (b.agent_code IS NULL AND json_extract(b.bot_info, '$.agent_code')=?))",
            );
            params.extend([
                Value::from(query.agent_code.clone()),
                Value::from(query.agent_code.clone()),
            ]);
        }
        if let Some(id) = &query.bot_uuid {
            sql.push_str(" AND b.bot_uuid=?");
            params.push(Value::from(id.clone()));
        }
        if query.implicit_only {
            sql.push_str(
                " AND (COALESCE(b.provider_id,binding.provider_id) IS NULL \
                 OR json_extract(p.config, '$.downlink.auth_mode')='agentpass')",
            );
        }
        sql.push_str(&format!(" ORDER BY b.bot_uuid LIMIT {}", query.limit));
        let rows = self
            .db
            .query(DbStatement::with_params(&sql, params))
            .await
            .map_err(|e| ServiceError::InternalError(e.to_string()))?;
        rows.iter().map(decode_legacy_row).collect()
    }
}

fn decode_legacy_row(row: &DbRow) -> ServiceResult<AgentBotRecord> {
    let config: Option<String> = db_get_column_opt(row, "provider_config")
        .map_err(|e| ServiceError::InternalError(e.to_string()))?;
    let mode = config
        .map(|value| -> ServiceResult<ProviderAuthMode> {
            let parsed: JsonValue = serde_json::from_str(&value)
                .map_err(|e| ServiceError::InternalError(e.to_string()))?;
            serde_json::from_value(
                parsed
                    .pointer("/downlink/auth_mode")
                    .cloned()
                    .unwrap_or_default(),
            )
            .map_err(|e| ServiceError::InternalError(e.to_string()))
        })
        .transpose()?;
    let info: Option<String> = db_get_column_opt(row, "bot_info")
        .map_err(|e| ServiceError::InternalError(e.to_string()))?;
    let info = info
        .map(|s| serde_json::from_str::<JsonValue>(&s))
        .transpose()
        .map_err(|e| ServiceError::InternalError(e.to_string()))?;
    Ok(AgentBotRecord {
        bot: AgentBotRegistration {
            bot_id: db_get_column(row, "bot_uuid")
                .map_err(|e| ServiceError::InternalError(e.to_string()))?,
            name: db_get_column_opt(row, "name")
                .map_err(|e| ServiceError::InternalError(e.to_string()))?,
            summary: info.and_then(|v| v.get("summary").and_then(|s| s.as_str()).map(str::to_string)),
            provider_id: db_get_column_opt(row, "provider_id")
                .map_err(|e| ServiceError::InternalError(e.to_string()))?,
            provider_bot_ref: db_get_column_opt(row, "provider_bot_ref")
                .map_err(|e| ServiceError::InternalError(e.to_string()))?,
        },
        agent_code: db_get_column_opt(row, "matched_agent_code")
            .map_err(|e| ServiceError::InternalError(e.to_string()))?
            .unwrap_or_default(),
        owner_id: db_get_column_opt(row, "created_by")
            .map_err(|e| ServiceError::InternalError(e.to_string()))?,
        provider_auth_mode: mode,
        provider_disabled: db_get_column_opt::<i64>(row, "provider_disabled")
            .map_err(|e| ServiceError::InternalError(e.to_string()))?
            .unwrap_or(0)
            != 0,
        binding_disabled: db_get_column_opt::<i64>(row, "binding_disabled")
            .map_err(|e| ServiceError::InternalError(e.to_string()))?
            .unwrap_or(0)
            != 0,
        status: db_get_column_opt(row, "status")
            .map_err(|e| ServiceError::InternalError(e.to_string()))?
            .unwrap_or_else(|| "online".to_string()),
        provider_metadata_loaded: true,
    })
}

#[async_trait]
impl BotRegistryCoreService for LegacyFallbackRegistry {
    async fn register(&self, _: String, _: bcs::BotCapabilities) -> ServiceResult<()> {
        unreachable!("legacy read peer never registers")
    }
    async fn update_status(&self, _: &str) -> bool {
        false
    }
    async fn get(&self, _: &str) -> Option<bcs::RegisteredBot> {
        None
    }
    async fn get_agent_credentials(&self, _: &str) -> Option<bcs_service_api::AgentCredentials> {
        None
    }
    async fn list_active(&self) -> Vec<bcs::RegisteredBot> {
        Vec::new()
    }
    async fn list_uninitialized_bots_by_creator(
        &self,
        _: &str,
        _: usize,
    ) -> ServiceResult<Vec<bcs::RegisteredBot>> {
        Ok(Vec::new())
    }
    async fn list_bots_by_creator(&self, _: &str) -> Vec<bcs::RegisteredBot> {
        Vec::new()
    }
    async fn discover(&self, _: &str) -> Vec<bcs::RegisteredBot> {
        Vec::new()
    }
    async fn find_by_skills(&self, _: &[&str]) -> Vec<bcs::RegisteredBot> {
        Vec::new()
    }
    async fn find_by_domains(&self, _: &[&str]) -> Vec<bcs::RegisteredBot> {
        Vec::new()
    }
    async fn find_by_scopes(&self, _: &[&str]) -> Vec<bcs::RegisteredBot> {
        Vec::new()
    }
    async fn unregister(&self, _: &str) -> bool {
        false
    }
    async fn cleanup_expired(&self) {}
    async fn load_from_storage(&self, _: &str) -> Option<bcs::BotCapabilities> {
        None
    }
    async fn save_to_storage(&self, _: &str, _: &bcs::BotCapabilities) -> ServiceResult<()> {
        Ok(())
    }
    async fn update_visibility(&self, _: &str, _: &str) -> ServiceResult<()> {
        Ok(())
    }
    #[allow(deprecated)]
    async fn set_hidden(&self, _: &str, _: bool) -> ServiceResult<()> {
        Ok(())
    }
    async fn ensure_human_actor(
        &self,
        _: &str,
        _: &str,
    ) -> ServiceResult<bcs_service_api::EnsureHumanResult> {
        Ok(bcs_service_api::EnsureHumanResult { created: false })
    }
    async fn has_been_onboarded(&self, _: &str) -> bool {
        false
    }
    async fn save_created_by(&self, _: &str, _: &str, _: bool) -> ServiceResult<()> {
        Ok(())
    }
    async fn save_token(&self, _: &str, _: &str) -> ServiceResult<()> {
        Ok(())
    }
    async fn load_token(&self, _: &str) -> Option<String> {
        None
    }
    async fn find_bot_by_token(&self, _: &str) -> Option<String> {
        None
    }
    async fn register_streaming_connection(&self, _: String) -> Result<String, ()> {
        Err(())
    }
    async fn reconnect_streaming(&self, _: String) -> Result<(String, String), ()> {
        Err(())
    }
    async fn disconnect_streaming(&self, _: &str) {}
    async fn is_connected(&self, _: &str) -> bool {
        false
    }
    async fn send_frame(&self, _: &str, _: String) -> Result<(), ()> {
        Err(())
    }
    async fn list_connected(&self) -> Vec<String> {
        Vec::new()
    }
    async fn store_token_mapping(&self, _: String, _: String) {}
    async fn register_http_connection(&self, _: String, token: String) -> String {
        token
    }
    async fn query_agent_bots(&self, query: &AgentBotQuery) -> ServiceResult<Vec<AgentBotRecord>> {
        self.query_legacy_agent_bots(query).await
    }
    async fn resolve_agent_bot(
        &self,
        agent_code: &str,
        actor: Option<&str>,
    ) -> ServiceResult<Option<AgentBotRecord>> {
        let query = AgentBotQuery {
            agent_code: agent_code.to_string(),
            bot_uuid: actor.map(str::to_string),
            provider_id: None,
            cursor: None,
            limit: if actor.is_some() { 1 } else { 2 },
            implicit_only: actor.is_none(),
        };
        let bots = self.query_legacy_agent_bots(&query).await?;
        if actor.is_some() {
            let bot = bots
                .into_iter()
                .next()
                .ok_or_else(|| ServiceError::Unauthorized("Actor does not belong to this AgentPass".into()))?;
            return Ok(Some(bot));
        }
        if bots.len() > 1 {
            return Err(ServiceError::Conflict("AgentPass default Bot is ambiguous".into()));
        }
        Ok(bots.into_iter().next())
    }
}

fn ensure_test_signing_secret() {
    static INIT: std::sync::Once = std::sync::Once::new();
    INIT.call_once(|| {
        // SAFETY: runs once at test startup before any server tasks spawn.
        unsafe {
            std::env::set_var(
                "BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY",
                "local-e2e-ensure-signing-key",
            );
        }
    });
}

fn sqlite_server_config(dir: &std::path::Path, db_path: &std::path::Path) -> bcs::BcsConfig {
    ensure_test_signing_secret();
    let mut config = helpers::create_test_config(&dir.join("bots"));
    config.database.sqlite.path = db_path.display().to_string();
    config.secret.provider = "env".into();
    let key_ref = "bcs-api-principal-signing-key";
    config.gateway_principal.signing_key_secret = Some(key_ref.into());
    config.group_session_ws.signing_key_secret = key_ref.into();
    config.api_keys = vec![ApiKeyEntry {
        name: "e2e-ensure-admin".to_string(),
        sha256: sha256_hex(SERVICE_KEY),
        bound_groups: Vec::new(),
    }];
    config.session_files.backend.insert(
        "data_dir".into(),
        toml::Value::String(dir.join("files").display().to_string()),
    );
    config
}

async fn start_new_node(
    dir: &std::path::Path,
    db_path: &std::path::Path,
) -> (
    SocketAddr,
    tokio::task::JoinHandle<Result<(), bcs::BcsError>>,
    Arc<bcs::server::BcsServerState>,
) {
    let config = sqlite_server_config(dir, db_path);
    let server = BcsServer::new_with_storage(config)
        .await
        .expect("build sqlite BcsServer");
    server
        .run_on_random_port_with_state()
        .await
        .expect("start sqlite BcsServer")
}

async fn start_legacy_http_node(
    base_state: &bcs::server::BcsServerState,
    db: Arc<LocalSqliteDbPlugin>,
) -> (SocketAddr, tokio::task::JoinHandle<()>) {
    let legacy_registry: Arc<dyn BotRegistryCoreService> = Arc::new(LegacyFallbackRegistry { db });
    let legacy_bot_self = Arc::new(bcs_app_bot::BotSelfServiceImpl::new(
        build_test_agent_identity(),
        legacy_registry,
    ));
    let legacy_api_state = base_state
        .openapi_v1
        .clone()
        .with_bot_self_service(legacy_bot_self);
    let router = bcs_api_http::v1::internal::public_router().with_state(legacy_api_state);
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0")
        .await
        .expect("bind legacy HTTP listener");
    let addr = listener.local_addr().expect("legacy local addr");
    let handle = tokio::spawn(async move {
        axum::serve(listener, router).await.ok();
    });
    (addr, handle)
}

async fn assert_bots_me_registered(
    client: &reqwest::Client,
    addr: SocketAddr,
    node_label: &str,
    stage: &str,
    agentpass: &str,
    expected_bot_id: &str,
    expected_agent_code: &str,
) {
    for actor_header in [None, Some(expected_bot_id)] {
        let mut req = client
            .get(format!("http://{addr}/api/v1/collaboration/bots/me"))
            .bearer_auth(agentpass);
        if let Some(actor) = actor_header {
            req = req.header("X-BCN-Actor-Bot-Id", actor);
        }
        let resp = req.send().await.expect("GET /api/v1/collaboration/bots/me");
        let status = resp.status();
        let body: JsonValue = resp.json().await.expect("decode bots/me JSON");
        assert_eq!(
            status,
            reqwest::StatusCode::OK,
            "{stage} [{node_label}] actor={actor_header:?}: expected 200, got {status}, body={body}",
        );
        assert_eq!(
            body["data"]["registration_status"], "registered",
            "{stage} [{node_label}] actor={actor_header:?}: must remain registered, body={body}",
        );
        assert_eq!(
            body["data"]["bot"]["bot_id"], expected_bot_id,
            "{stage} [{node_label}] actor={actor_header:?}: bot.bot_id changed, body={body}",
        );
        assert_eq!(
            body["data"]["identity"]["agent_code"], expected_agent_code,
            "{stage} [{node_label}] actor={actor_header:?}: identity.agent_code changed, body={body}",
        );
    }
}

async fn assert_db_agent_code_synced(
    db: &LocalSqliteDbPlugin,
    bot_handle: &str,
    expected_agent_code: &str,
    stage: &str,
) {
    let rows = db
        .query(DbStatement::with_params(
            "SELECT agent_code, bot_info FROM bcs_bots WHERE bot_uuid = ?",
            vec![bot_handle.into()],
        ))
        .await
        .expect("query bcs_bots");
    assert_eq!(rows.len(), 1, "{stage}: expected single row");
    let col = rows[0].get_string("agent_code").expect("read agent_code col");
    assert_eq!(
        col.as_deref(),
        Some(expected_agent_code),
        "{stage}: bcs_bots.agent_code column must stay {expected_agent_code}",
    );
    let raw_json = rows[0]
        .get_string("bot_info")
        .expect("read bot_info")
        .expect("bot_info non-null");
    let parsed: JsonValue = serde_json::from_str(&raw_json).expect("parse bot_info");
    assert_eq!(
        parsed["agent_code"], expected_agent_code,
        "{stage}: bot_info.$.agent_code must stay {expected_agent_code}",
    );
}

async fn call_ensure_owner_only(
    client: &reqwest::Client,
    addr: SocketAddr,
    bot_handle: &str,
    staff_no: &str,
    stage: &str,
) {
    let resp = client
        .post(format!("http://{addr}/admin/bots/{bot_handle}/ensure"))
        .header("X-BCS-Service-Key", SERVICE_KEY)
        .json(&json!({ "staff_no": staff_no }))
        .send()
        .await
        .expect("POST /admin/bots/{bot_handle}/ensure");
    let status = resp.status();
    let body: JsonValue = resp.json().await.expect("decode ensure JSON");
    assert_eq!(
        status,
        reqwest::StatusCode::OK,
        "{stage}: ensure returned {status}, body={body}",
    );
    assert_eq!(
        body["ensured"], true,
        "{stage}: expected ensured=true, body={body}",
    );
    assert_eq!(
        body["created"], false,
        "{stage}: expected created=false on re-ensure, body={body}",
    );
}

#[tokio::test]
async fn repeated_ensure_preserves_agent_code_across_mixed_deployment_and_rollback() {
    let dir = tempfile::tempdir().expect("temp dir");
    let db_path = dir.path().join("ensure-mixed-rollback.sqlite");
    let env = bcs_config::resolve_env_str();

    // Boot primary new-version BCS server (applies the full SQLite migration chain).
    let (new_addr_1, new_task_1, state_1) = start_new_node(dir.path(), &db_path).await;

    // Open a direct handle to the same SQLite file to seed backfilled Bots and
    // run the live legacy-SQL HTTP peer (mixed deployment / rollback).
    let shared_db = Arc::new(LocalSqliteDbPlugin::new_file(&db_path).expect("open shared sqlite"));

    // Seed 1: Backfilled, unaffiliated ordinary Bot bound to PLAIN_AGENTPASS.
    shared_db
        .execute(DbStatement::with_params(
            "INSERT INTO bcs_bots (bot_uuid, env, name, bot_info, session_token, created_by, visibility, status, actor_kind, is_deleted, agent_code) \
             VALUES (?, ?, ?, ?, ?, ?, 'protected', 'online', 'bot', 0, ?)",
            vec![
                PLAIN_BOT_ID.into(),
                env.clone().into(),
                "Plain Backfilled Bot".into(),
                json!({"agent_code": PLAIN_AGENT_CODE, "summary": "existing plain bot"})
                    .to_string()
                    .into(),
                uuid::Uuid::new_v4().to_string().into(),
                OWNER_STAFF_NO.into(),
                PLAIN_AGENT_CODE.into(),
            ],
        ))
        .await
        .expect("seed plain backfilled bot");

    // Seed 2: Backfilled Provider-affiliated Bot (auth_mode=agentpass) bound to PROVIDER_AGENTPASS.
    shared_db
        .execute(DbStatement::with_params(
            "INSERT INTO bcs_providers (provider_id, env, name, config, disabled, created_by, owners) \
             VALUES (?, ?, 'Provider E2E', '{\"downlink\":{\"auth_mode\":\"agentpass\"}}', 0, ?, '[]')",
            vec![PROVIDER_ID.into(), env.clone().into(), OWNER_STAFF_NO.into()],
        ))
        .await
        .expect("seed provider");
    shared_db
        .execute(DbStatement::with_params(
            "INSERT INTO bcs_bots (bot_uuid, env, name, bot_info, session_token, created_by, visibility, status, actor_kind, is_deleted, agent_code, provider_id, provider_bot_ref, connection_mode) \
             VALUES (?, ?, ?, ?, ?, ?, 'protected', 'online', 'bot', 0, ?, ?, 'ref-provider-1', 'plugin')",
            vec![
                PROVIDER_BOT_ID.into(),
                env.into(),
                "Provider Backfilled Bot".into(),
                json!({"agent_code": PROVIDER_AGENT_CODE, "summary": "existing provider bot"})
                    .to_string()
                    .into(),
                uuid::Uuid::new_v4().to_string().into(),
                OWNER_STAFF_NO.into(),
                PROVIDER_AGENT_CODE.into(),
                PROVIDER_ID.into(),
            ],
        ))
        .await
        .expect("seed provider backfilled bot");

    // Start second cold-cache new-version BCS node + legacy JSON-fallback HTTP node
    // simultaneously sharing the same SQLite database (mixed deployment / 混部).
    let (new_addr_2, new_task_2, _state_2) = start_new_node(dir.path(), &db_path).await;
    let (legacy_addr, legacy_task) = start_legacy_http_node(&state_1, shared_db.clone()).await;

    let client = reqwest::Client::builder()
        .no_proxy()
        .timeout(std::time::Duration::from_secs(10))
        .build()
        .expect("build local HTTP client");

    for (label, bot_id, agent_code, agentpass) in [
        ("unaffiliated-plain-bot", PLAIN_BOT_ID, PLAIN_AGENT_CODE, PLAIN_AGENTPASS),
        ("provider-affiliated-bot", PROVIDER_BOT_ID, PROVIDER_AGENT_CODE, PROVIDER_AGENTPASS),
    ] {
        // Before re-ensure: all nodes agree on registered + bot_id + agent_code.
        assert_db_agent_code_synced(&shared_db, bot_id, agent_code, &format!("{label}/before-ensure")).await;
        for (node_name, addr) in [
            ("new-node-1", new_addr_1),
            ("new-node-2-cold", new_addr_2),
            ("legacy-node-mixed", legacy_addr),
        ] {
            assert_bots_me_registered(
                &client,
                addr,
                node_name,
                &format!("{label}/before-ensure"),
                agentpass,
                bot_id,
                agent_code,
            )
            .await;
        }

        // Consecutive re-ensure calls with service credential + original owner's staff_no only.
        for attempt in 1..=2 {
            let stage = format!("{label}/after-ensure-{attempt}");
            call_ensure_owner_only(&client, new_addr_1, bot_id, OWNER_STAFF_NO, &stage).await;
            assert_db_agent_code_synced(&shared_db, bot_id, agent_code, &stage).await;

            for (node_name, addr) in [
                ("new-node-1", new_addr_1),
                ("new-node-2-cold", new_addr_2),
                ("legacy-node-mixed", legacy_addr),
            ] {
                assert_bots_me_registered(
                    &client,
                    addr,
                    node_name,
                    &stage,
                    agentpass,
                    bot_id,
                    agent_code,
                )
                .await;
            }
        }
    }

    // Provider identity protection remains enforced on the live server state.
    let err = state_1
        .services
        .registry
        .register(
            PROVIDER_BOT_ID.to_string(),
            bcs::BotCapabilities {
                name: Some("Provider Backfilled Bot".into()),
                visibility: "protected".into(),
                agent_code: Some("agent-hijack-attempt".into()),
                ..Default::default()
            },
        )
        .await
        .unwrap_err();
    assert!(
        matches!(err, ServiceError::Unauthorized(ref msg) if msg.contains("Provider Bot parent identity is immutable")),
        "expected immutable provider identity rejection, got {err:?}",
    );

    // Simulate rollback (回滚): shut down both new-version nodes while the legacy
    // node continues serving against the shared DB.
    new_task_1.abort();
    new_task_2.abort();

    for (label, bot_id, agent_code, agentpass) in [
        ("unaffiliated-plain-bot", PLAIN_BOT_ID, PLAIN_AGENT_CODE, PLAIN_AGENTPASS),
        ("provider-affiliated-bot", PROVIDER_BOT_ID, PROVIDER_AGENT_CODE, PROVIDER_AGENTPASS),
    ] {
        assert_bots_me_registered(
            &client,
            legacy_addr,
            "legacy-node-after-rollback",
            &format!("{label}/rollback"),
            agentpass,
            bot_id,
            agent_code,
        )
        .await;
    }

    // Simulate subsequent roll-forward: a fresh new-version node still resolves
    // the exact same registered Bot from the dedicated column.
    let (new_addr_3, new_task_3, _state_3) = start_new_node(dir.path(), &db_path).await;
    for (label, bot_id, agent_code, agentpass) in [
        ("unaffiliated-plain-bot", PLAIN_BOT_ID, PLAIN_AGENT_CODE, PLAIN_AGENTPASS),
        ("provider-affiliated-bot", PROVIDER_BOT_ID, PROVIDER_AGENT_CODE, PROVIDER_AGENTPASS),
    ] {
        assert_bots_me_registered(
            &client,
            new_addr_3,
            "new-node-3-roll-forward",
            &format!("{label}/roll-forward"),
            agentpass,
            bot_id,
            agent_code,
        )
        .await;
    }

    new_task_3.abort();
    legacy_task.abort();
}

#[tokio::test]
async fn owner_only_ensure_does_not_replay_a_cached_identity_after_another_node_onboards() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("interleaved.sqlite");
    let (first, first_task, state) = start_new_node(dir.path(), &path).await;
    let (second, second_task, _peer) = start_new_node(dir.path(), &path).await;
    let db = LocalSqliteDbPlugin::new_file(&path).unwrap();
    let client = reqwest::Client::builder()
        .no_proxy()
        .timeout(std::time::Duration::from_secs(10))
        .build()
        .unwrap();

    let bearer_value = uuid::Uuid::new_v4().to_string();
    let registry = &state.services.registry;
    registry
        .register_with_owner_and_token(
            PLAIN_BOT_ID.into(),
            bcs::BotCapabilities {
                name: Some("Plain Bot".into()),
                agent_code: Some(PLAIN_AGENT_CODE.into()),
                visibility: "protected".into(),
                ..Default::default()
            },
            OWNER_STAFF_NO,
            &bearer_value,
        )
        .await
        .unwrap();
    call_ensure_owner_only(&client, first, PLAIN_BOT_ID, OWNER_STAFF_NO, "warm").await;
    assert_db_agent_code_synced(&db, PLAIN_BOT_ID, PLAIN_AGENT_CODE, "warm").await;

    let response = client
        .post(format!("http://{second}/bots/onboard"))
        .bearer_auth(&bearer_value)
        .header("x-agentclaw-agent-code", UPDATED_AGENT_CODE)
        .json(&json!({"name": "Plain Bot"}))
        .send()
        .await
        .unwrap();
    assert_eq!(response.status(), reqwest::StatusCode::OK);
    assert_eq!(response.json::<JsonValue>().await.unwrap()["onboarded"], true);
    assert_db_agent_code_synced(&db, PLAIN_BOT_ID, UPDATED_AGENT_CODE, "peer onboard").await;
    assert_eq!(
        registry.get(PLAIN_BOT_ID).await.unwrap().capabilities.agent_code.as_deref(),
        Some(PLAIN_AGENT_CODE),
        "the first node must still have the old identity before re-ensure",
    );

    for attempt in 1..=2 {
        let stage = format!("re-ensure {attempt}");
        call_ensure_owner_only(&client, first, PLAIN_BOT_ID, OWNER_STAFF_NO, &stage).await;
        assert_db_agent_code_synced(&db, PLAIN_BOT_ID, UPDATED_AGENT_CODE, &stage).await;
        for (label, addr) in [("first", first), ("second", second)] {
            assert_bots_me_registered(
                &client, addr, label, &stage, UPDATED_AGENTPASS, PLAIN_BOT_ID, UPDATED_AGENT_CODE,
            )
            .await;
            let old_identity = || {
                client
                    .get(format!("http://{addr}/api/v1/collaboration/bots/me"))
                    .bearer_auth(PLAIN_AGENTPASS)
            };
            let implicit = old_identity().send().await.unwrap();
            assert_eq!(implicit.status(), reqwest::StatusCode::OK);
            let body = implicit.json::<JsonValue>().await.unwrap();
            assert_eq!(body["data"]["registration_status"], "unregistered");
            let explicit = old_identity()
                .header("X-BCN-Actor-Bot-Id", PLAIN_BOT_ID)
                .send()
                .await
                .unwrap();
            assert_eq!(explicit.status(), reqwest::StatusCode::FORBIDDEN);
        }
    }
    first_task.abort();
    second_task.abort();
}

#[tokio::test]
async fn first_gateway_card_preserves_registered_agentpass_identity() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("first-card.sqlite");
    let mut config = sqlite_server_config(dir.path(), &path);
    config.security.outbound_url.block_private_networks = false;
    config.security.outbound_url.allow_loopback = true;
    let (addr, server, state, router) = BcsServer::new_with_storage(config).await.unwrap()
        .run_on_random_port_with_state_and_router().await.unwrap();
    let providers = &state.services.provider_management;
    let provider = providers.register_provider(bcs_service_api::RegisterProviderCommand {
        name: "Gateway provider".into(), slug: Some("gateway-provider".into()),
        webhook_url: Some("https://example.test/provider".into()), admin_callback_url: None,
        auth_mode: bcs_service_api::ProviderAuthMode::AgentPass, created_by: OWNER_STAFF_NO.into(),
        protocol_version: None, coordination: None, collaboration_scope: None,
        caller_capabilities: None, a2a: None,
    }).await.unwrap();
    let bot = providers.register_provider_bot(bcs_service_api::RegisterProviderBotCommand {
        provider_id: provider.provider_id.clone(), provider_admin_token: provider.provider_admin_token.clone(),
        name: "GatewayBot".into(), summary: None, owners: vec![OWNER_STAFF_NO.into()],
        provider_bot_ref: "gateway-ref".into(), webhook_url: None,
        domains: vec![], skills: vec![], scopes: vec![], bot_uuid: None, reject_existing_bot_uuid: true,
        connection_mode: bcs_service_api::ProviderBotConnectionMode::Gateway,
        avatar: bcs_service_api::types::bot_profile::AvatarChange::Keep, a2a_supported: false,
    }).await.unwrap();
    let id = &bot.bot_uuid;
    let db = LocalSqliteDbPlugin::new_file(&path).unwrap();
    let seeded = db.execute(DbStatement::with_params(
        "UPDATE bcs_bots SET agent_code=?, bot_info=json_set(bot_info,'$.agent_code',?) \
         WHERE bot_uuid=? AND agent_card IS NULL",
        vec![PROVIDER_AGENT_CODE.into(), PROVIDER_AGENT_CODE.into(), id.clone().into()],
    )).await.unwrap();
    assert_eq!(seeded.affected_rows, 1);
    let client = reqwest::Client::builder().no_proxy().build().unwrap();
    assert_db_agent_code_synced(&db, id, PROVIDER_AGENT_CODE, "before card").await;
    assert_bots_me_registered(&client, addr, "gateway", "before card", PROVIDER_AGENTPASS, id, PROVIDER_AGENT_CODE).await;

    let request = axum::http::Request::builder()
        .method("PUT")
        .uri(format!("/providers/{}/bots/{id}/a2a", provider.provider_id))
        .header("content-type", "application/json")
        .header("authorization", format!("Bearer {}", provider.provider_admin_token))
        .body(axum::body::Body::from(json!({"agent_card": {
            "name":"GatewayBot", "description":"First card", "version":"1.0",
            "supportedInterfaces":[{"url":"http://127.0.0.1:9/agent","protocolBinding":"HTTP+JSON","protocolVersion":"1.0"}],
            "capabilities":{"streaming":true}, "defaultInputModes":["text/plain"], "defaultOutputModes":["text/plain"],
            "skills":[{"id":"lookup","name":"Lookup","description":"Lookup","tags":[]}]
        }}).to_string()))
        .unwrap();
    let response = tower::ServiceExt::oneshot(router.clone(), request).await.unwrap();
    let status = response.status();
    let body = axum::body::to_bytes(response.into_body(), 1024 * 1024).await.unwrap();
    assert_eq!(status, axum::http::StatusCode::OK, "{}", String::from_utf8_lossy(&body));
    assert_db_agent_code_synced(&db, id, PROVIDER_AGENT_CODE, "after card").await;
    assert_bots_me_registered(&client, addr, "gateway", "after card", PROVIDER_AGENTPASS, id, PROVIDER_AGENT_CODE).await;
    server.abort();
}
