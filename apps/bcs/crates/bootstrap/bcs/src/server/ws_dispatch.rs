//! Extracted verbatim from `server.rs`: WS dispatch bridges and lifecycle instrumentation hooks.
use super::*;

struct AgentCredentialBackfill {
    registry: Arc<dyn BotRegistryCoreService>,
}

#[async_trait::async_trait]
impl bcs_ws::bot::AgentCredentialBackfillPort for AgentCredentialBackfill {
    async fn backfill(
        &self,
        bot_uuid: &str,
        agent_token: Option<String>,
        agent_code_header: Option<String>,
    ) {
        let agent_token_str = match &agent_token {
            Some(t) if !t.is_empty() => t.clone(),
            _ => return,
        };

        // agent_token: always write to memory only (not DB) for security
        self.registry
            .add_bot_info(bot_uuid, "agent_token", agent_token_str.clone())
            .await;

        let agent_code = agent_code_header.filter(|s| !s.is_empty());

        let Some(agent_code) = agent_code else {
            warn!(
                bot_uuid = %bot_uuid,
                "no agent_code resolved, skipping backfill"
            );
            return;
        };

        // agent_code: persist to DB
        if let Some(mut caps) = self.registry.load_from_storage(bot_uuid).await {
            if caps.agent_code.as_deref() == Some(&agent_code) {
                debug!(
                    bot_uuid = %bot_uuid,
                    "agent_code unchanged, skipping write"
                );
                return;
            }
            caps.agent_code = Some(agent_code.clone());
            if let Err(e) = self.registry.save_to_storage(bot_uuid, &caps).await {
                warn!(
                    bot_uuid = %bot_uuid,
                    error = %e,
                    "failed to backfill agent_code"
                );
            } else {
                let _ = self.registry.register(bot_uuid.to_string(), caps).await;
                info!(
                    bot_uuid = %bot_uuid,
                    agent_code = %agent_code,
                    "agent_code backfilled"
                );
            }
        } else {
            warn!(
                bot_uuid = %bot_uuid,
                "bot not yet onboarded, skipping agent credential backfill"
            );
        }
    }
}

/// `GroupDispatchContextPort` backed by the core `GroupCoreService`. Lives in
/// the composition root, so it may depend on the core trait the WS adapter is
/// not allowed to name.
struct CoreGroupDispatchContext {
    group: Arc<dyn GroupCoreService>,
}

#[async_trait::async_trait]
impl bcs_service_api::GroupDispatchContextPort for CoreGroupDispatchContext {
    async fn participants(&self, group_id: &str) -> Option<Vec<bcs_service_api::Participant>> {
        self.group
            .get(group_id)
            .await
            .map(|group| group.participants)
    }
}

pub(super) fn bot_ws_dispatch_state(state: &Arc<BcsServerState>) -> Arc<bcs_ws::bot::BotDispatchState> {
    Arc::new(bcs_ws::bot::BotDispatchState {
        expected_actor_id: None,
        bot_runtime: state.services.bot_runtime.clone(),
        message_flow: state.services.message_flow.clone(),
        collaboration_runtime: state.services.collaboration_runtime.clone(),
        bot_run_context: state.services.bot_run_context.clone(),
        bot_connections: state.bot_connections.clone(),
        run_channels: state.run_channels.clone(),
        task_callback: None,
        session_management: state.services.session_management.clone(),
        group_dispatch: Arc::new(CoreGroupDispatchContext {
            group: state.services.group.clone(),
        }),
        system_message: Some(state.services.system_message.clone()),
        coordination_processed: state.coordination_processed.clone(),
        agent_credential_backfill: Some(Arc::new(AgentCredentialBackfill {
            registry: state.services.registry.clone(),
        })),
        interactions: state.services.interactions.clone(),
    })
}

pub(super) fn web_ws_dispatch_state(
    state: &Arc<BcsServerState>,
    group_session_connections: Option<Arc<dyn GroupSessionConnectionService>>,
) -> Arc<bcs_ws::web::WebDispatchState> {
    Arc::new(bcs_ws::web::WebDispatchState {
        message_flow: state.services.message_flow.clone(),
        collaboration_runtime: state.services.collaboration_runtime.clone(),
        workbench_sessions: state.services.workbench_sessions.clone(),
        interactions: state.services.interactions.clone(),
        group_session_connections,
        frontend_connections: state.frontend_connections.clone(),
        run_channels: state.frontend_run_channels.clone(),
        delivery_admission: state.delivery_admission.clone(),
        // Speaking-lease store (spec §6.3, P3.3): the SAME store instance
        // server_infrastructure mounts feeds the flow's admission fence AND
        // this WS lease command entrance — one store, one epoch. A None here
        // (store-less compositions) keeps lease commands answering an
        // explicit error, never a fake lease.
        speaking_leases: state.speaking_leases.clone(),
        // §15.99 server-wide idle window ([speaking_lease]
        // idle_timeout_ms): granted at every acquire/preempt and required
        // again at message submission (the message-flow fence reads the
        // same config value). A store-less composition keeps the value
        // inert — lease commands answer an explicit error anyway.
        lease_idle_timeout_ms: state.config.speaking_lease.idle_timeout_ms,
    })
}

struct NoopWsLifecycleInstrumentationHook;

#[async_trait::async_trait]
impl WsLifecycleInstrumentationHook for NoopWsLifecycleInstrumentationHook {
    async fn accepted(&self, _peer: WsPeer, _endpoint: &'static str) {}

    async fn registered(&self, _peer: WsPeer, _endpoint: &'static str) {}

    async fn error(&self, _peer: WsPeer, _endpoint: &'static str, _kind: WsErrorKind) {}

    async fn closed(
        &self,
        _peer: WsPeer,
        _endpoint: &'static str,
        _close_reason: WsCloseReason,
        _duration: std::time::Duration,
    ) {
    }
}

struct NoopDirectChatRunLifecycleHook;

#[async_trait::async_trait]
impl DirectChatRunLifecycleHook for NoopDirectChatRunLifecycleHook {
    async fn event(
        &self,
        _event: DirectChatRunEvent,
        _result: MetricsResult,
        _client_kind: DirectChatClientKind,
        _reason: DirectChatRunReason,
    ) {
    }
}

pub(super) fn ws_lifecycle_hook(_state: &Arc<BcsServerState>) -> Arc<dyn WsLifecycleInstrumentationHook> {
    #[cfg(feature = "prometheus-metrics")]
    {
        if let Some(metrics) = &_state.metrics {
            return metrics.clone();
        }
    }

    Arc::new(NoopWsLifecycleInstrumentationHook)
}

pub(super) fn state_machine_loop_instrumentation(
    _metrics: Option<&Arc<crate::metrics::MetricsRuntime>>,
) -> Option<Arc<dyn bcs_service_api::StateMachineLoopInstrumentationHook>> {
    #[cfg(feature = "prometheus-metrics")]
    if let Some(metrics) = _metrics {
        return Some(Arc::new(crate::metrics::MetricsStateMachineLoopHook::new(metrics.env.clone())));
    }
    None
}

pub(super) fn direct_chat_run_lifecycle_hook(
    _metrics: Option<&Arc<crate::metrics::MetricsRuntime>>,
) -> Arc<dyn DirectChatRunLifecycleHook> {
    #[cfg(feature = "prometheus-metrics")]
    {
        if let Some(metrics) = _metrics {
            return Arc::new(crate::metrics::MetricsDirectChatRunLifecycleHook::new(
                metrics.env.clone(),
            ));
        }
    }

    Arc::new(NoopDirectChatRunLifecycleHook)
}

#[cfg(test)]
mod tests {
    use super::*;
    use bcs_db_api::{DbPlugin, DbStatement};
    use bcs_db_local::LocalSqliteDbPlugin;
    use bcs_ws::bot::{BotDispatchOutcome, dispatch_frame};
    use serde_json::json;

    #[tokio::test]
    #[serial_test::serial]
    async fn ws_dispatch_backfill_self_heals_unaffiliated_and_blocks_provider_affiliated_unbackfilled_rows() {
        let dir = tempfile::TempDir::new().expect("temp dir");
        let db_path = dir.path().join("ws-dispatch-backfill.sqlite");
        let key_ref = crate::api_auth_wiring::TEST_GATEWAY_PRINCIPAL_SIGNING_KEY_SECRET;
        // SAFETY: serialized via #[serial_test::serial] against other env-mutating tests in bcs.
        unsafe {
            std::env::set_var(
                "BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY",
                crate::api_auth_wiring::TEST_GATEWAY_PRINCIPAL_SIGNING_KEY,
            );
        }

        let mut config = BcsConfig::default();
        config.bots_base_dir = dir.path().join("bots");
        config.database.sqlite.path = db_path.display().to_string();
        config.secret.provider = "env".to_string();
        config.api.auth = Some(crate::api_auth_wiring::test_gateway_api_auth());
        config.gateway_principal.signing_key_secret = Some(key_ref.to_string());
        config.group_session_ws.signing_key_secret = key_ref.to_string();
        config.session_files.backend.insert(
            "data_dir".to_string(),
            toml::Value::String(dir.path().join("files").display().to_string()),
        );

        let server = BcsServer::new_with_storage(config)
            .await
            .expect("boot sqlite BcsServer");

        unsafe {
            std::env::remove_var("BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY");
        }

        let db = LocalSqliteDbPlugin::new_file(&db_path).expect("open shared sqlite");
        let env = crate::env::resolve_env();

        // 1. Seed unaffiliated unbackfilled Bot (agent_code column NULL, legacy JSON populated).
        let plain_token = uuid::Uuid::new_v4().to_string();
        db.execute(DbStatement::with_params(
            "INSERT INTO bcs_bots (bot_uuid, env, name, bot_info, session_token, visibility, status, actor_kind, is_deleted, agent_code) \
             VALUES (?, ?, ?, ?, ?, 'protected', 'online', 'bot', 0, NULL)",
            vec![
                "ws-plain-legacy".into(),
                env.clone().into(),
                "WS Plain Legacy".into(),
                r#"{"agent_code":"agent-ws-plain","summary":"legacy plain"}"#.into(),
                plain_token.as_str().into(),
            ],
        ))
        .await
        .expect("seed unaffiliated legacy bot");

        // 2. Seed Provider-affiliated unbackfilled Bot (agent_code column NULL, legacy JSON populated).
        let provider_token = uuid::Uuid::new_v4().to_string();
        db.execute(DbStatement::with_params(
            "INSERT INTO bcs_providers (provider_id, env, name, config, disabled, created_by, owners) \
             VALUES ('provider-ws-heal', ?, 'Provider WS', '{\"downlink\":{\"auth_mode\":\"agentpass\"}}', 0, 'owner', '[]')",
            vec![env.clone().into()],
        ))
        .await
        .expect("seed provider");
        db.execute(DbStatement::with_params(
            "INSERT INTO bcs_bots (bot_uuid, env, name, bot_info, session_token, visibility, status, actor_kind, is_deleted, agent_code, provider_id, provider_bot_ref, connection_mode) \
             VALUES (?, ?, ?, ?, ?, 'protected', 'online', 'bot', 0, NULL, 'provider-ws-heal', 'ref-ws-provider', 'plugin')",
            vec![
                "ws-provider-legacy".into(),
                env.into(),
                "WS Provider Legacy".into(),
                r#"{"agent_code":"agent-ws-provider","summary":"legacy provider"}"#.into(),
                provider_token.as_str().into(),
            ],
        ))
        .await
        .expect("seed provider legacy bot");

        let ws_state = bot_ws_dispatch_state(&server.state);
        let backfill = ws_state
            .agent_credential_backfill
            .as_ref()
            .expect("agent_credential_backfill must be wired");

        // Both unbackfilled bots are invisible to column-authoritative lookup before reconnect.
        assert!(server.state.services.registry.find_agent_registration("agent-ws-plain").await.unwrap().is_none());
        assert!(server.state.services.registry.find_agent_registration("agent-ws-provider").await.unwrap().is_none());

        // Dispatch real bot.connect frame for unaffiliated bot.
        let (tx_plain, _rx_plain) = tokio::sync::mpsc::channel(16);
        let mut registered_plain = None;
        let connect_plain = json!({
            "type": "req",
            "id": "ws_connect_plain",
            "method": "bot.connect",
            "params": { "token": plain_token }
        })
        .to_string();
        let outcome = dispatch_frame(&ws_state, &connect_plain, &tx_plain, &mut registered_plain)
            .await
            .expect("plain bot.connect dispatch");
        assert!(matches!(
            outcome,
            BotDispatchOutcome::BotConnect { registered: true, ref bot_uuid, .. }
                if bot_uuid.as_deref() == Some("ws-plain-legacy")
        ));

        // Guard: missing agent_token or missing agent_code_header skips backfill without wiping legacy JSON.
        backfill.backfill("ws-plain-legacy", None, Some("agent-ws-plain".into())).await;
        backfill.backfill("ws-plain-legacy", Some("Bearer ws-tok".into()), None).await;
        let before_heal = db
            .query(DbStatement::new(
                "SELECT agent_code, bot_info FROM bcs_bots WHERE bot_uuid = 'ws-plain-legacy'",
            ))
            .await
            .unwrap();
        assert_eq!(before_heal[0].get_string("agent_code").unwrap(), None);
        let before_json: serde_json::Value =
            serde_json::from_str(&before_heal[0].get_string("bot_info").unwrap().unwrap()).unwrap();
        assert_eq!(before_json["agent_code"], "agent-ws-plain");

        // Full WS reconnect credential backfill with both non-empty agent_token and agent_code_header heals column.
        backfill
            .backfill(
                "ws-plain-legacy",
                Some("Bearer ws-agent-token-plain".into()),
                Some("agent-ws-plain".into()),
            )
            .await;

        let healed = db
            .query(DbStatement::new(
                "SELECT agent_code, bot_info FROM bcs_bots WHERE bot_uuid = 'ws-plain-legacy'",
            ))
            .await
            .unwrap();
        assert_eq!(
            healed[0].get_string("agent_code").unwrap().as_deref(),
            Some("agent-ws-plain"),
        );
        let healed_json_str = healed[0].get_string("bot_info").unwrap().unwrap();
        assert!(
            !healed_json_str.contains("ws-agent-token-plain"),
            "agent_token must stay memory-only and never persist into bot_info",
        );
        let healed_json: serde_json::Value = serde_json::from_str(&healed_json_str).unwrap();
        assert_eq!(healed_json["agent_code"], "agent-ws-plain");

        let found = server
            .state
            .services
            .registry
            .find_agent_registration("agent-ws-plain")
            .await
            .unwrap()
            .expect("WS dispatch backfill must heal unaffiliated bot lookup");
        assert_eq!(found.bot_id, "ws-plain-legacy");
        let creds = server
            .state
            .services
            .registry
            .get_agent_credentials("ws-plain-legacy")
            .await
            .expect("in-memory credentials");
        assert_eq!(creds.agent_code.as_deref(), Some("agent-ws-plain"));
        assert_eq!(creds.agent_token.as_deref(), Some("Bearer ws-agent-token-plain"));

        // Dispatch real bot.connect frame for Provider-affiliated unbackfilled bot.
        let (tx_prov, _rx_prov) = tokio::sync::mpsc::channel(16);
        let mut registered_prov = None;
        let connect_prov = json!({
            "type": "req",
            "id": "ws_connect_provider",
            "method": "bot.connect",
            "params": { "token": provider_token }
        })
        .to_string();
        let outcome = dispatch_frame(&ws_state, &connect_prov, &tx_prov, &mut registered_prov)
            .await
            .expect("provider bot.connect dispatch");
        assert!(matches!(
            outcome,
            BotDispatchOutcome::BotConnect { registered: true, ref bot_uuid, .. }
                if bot_uuid.as_deref() == Some("ws-provider-legacy")
        ));

        // WS dispatch backfill for Provider-affiliated unbackfilled row MUST be rejected
        // by BotCore::protect_provider_identity; column remains NULL and legacy JSON stays intact.
        backfill
            .backfill(
                "ws-provider-legacy",
                Some("Bearer ws-agent-token-provider".into()),
                Some("agent-ws-provider".into()),
            )
            .await;

        let prov_rows = db
            .query(DbStatement::new(
                "SELECT agent_code, bot_info FROM bcs_bots WHERE bot_uuid = 'ws-provider-legacy'",
            ))
            .await
            .unwrap();
        assert_eq!(
            prov_rows[0].get_string("agent_code").unwrap(),
            None,
            "Provider-affiliated unbackfilled row must NOT self-heal via WS backfill",
        );
        let prov_json: serde_json::Value =
            serde_json::from_str(&prov_rows[0].get_string("bot_info").unwrap().unwrap()).unwrap();
        assert_eq!(
            prov_json["agent_code"], "agent-ws-provider",
            "legacy bot_info.$.agent_code must remain intact for Step 2 SQL backfill",
        );
        assert!(
            server
                .state
                .services
                .registry
                .find_agent_registration("agent-ws-provider")
                .await
                .unwrap()
                .is_none()
        );
    }
}
