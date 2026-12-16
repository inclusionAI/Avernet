use std::sync::{Arc, OnceLock};

use async_trait::async_trait;
use axum::http::HeaderName;
use bcs_fuse_client::FuseClient;
pub use bcs_http::state::BotRuntimeTokenResolverPort;
use bcs_http::state::{
    BcsHttpAuthBotRuntimeTokenResolver, BotRequestPort, ChainUserIdentityPort, HealthPort,
    HttpAppState, VisibilitySyncPort, VisibilitySyncRequest,
};
use bcs_secret::DefaultSecretService;
use bcs_secret_local::{EnvSecretAccess, NoopSecretAccess};
use bcs_service_api::port::secret::SecretAccessPort;
use bcs_service_api::{
    BotRegistryCoreService, ChatRunCleanupPort, ChatRunEventPort, SecretService,
};
use bcs_services_container::Services;
use bcs_ws::bot::BotConnectionRegistry;
use bcs_ws::shared::RunChannelManager;
use opentelemetry::trace::TraceContextExt;
use tokio::sync::mpsc;
use tracing_opentelemetry::OpenTelemetrySpanExt;

use crate::plugins::build_registered_secret_plugin;
use crate::server::BcsServerState;

pub struct BotRuntimeTokenResolverBuildContext {
    pub base: Arc<dyn BotRuntimeTokenResolverPort>,
    pub state: Arc<BcsServerState>,
}

pub type RegisteredBotRuntimeTokenResolverBuild =
    fn(BotRuntimeTokenResolverBuildContext) -> Option<Arc<dyn BotRuntimeTokenResolverPort>>;

pub struct BotRuntimeTokenResolverFactoryRegistration {
    pub name: &'static str,
    pub build: RegisteredBotRuntimeTokenResolverBuild,
}

inventory::collect!(BotRuntimeTokenResolverFactoryRegistration);

pub fn build_bot_runtime_token_resolver(
    state: Arc<BcsServerState>,
    base: Arc<dyn BotRuntimeTokenResolverPort>,
) -> Arc<dyn BotRuntimeTokenResolverPort> {
    let mut resolver = base;
    for registration in inventory::iter::<BotRuntimeTokenResolverFactoryRegistration> {
        if let Some(next) = (registration.build)(BotRuntimeTokenResolverBuildContext {
            base: Arc::clone(&resolver),
            state: Arc::clone(&state),
        }) {
            tracing::info!(
                resolver = registration.name,
                "registered bot runtime token resolver"
            );
            resolver = next;
        }
    }
    resolver
}

pub(crate) async fn build_http_app_state(state: Arc<BcsServerState>) -> HttpAppState {
    let config = state.config.clone();
    let group_application = state.openapi_v1.group_service.clone();
    let session_application = state.openapi_v1.session_service.clone();
    let session_file_application = state.openapi_v1.session_file_service.clone();
    let internal_bot_attributes_service = state.internal_bot_attributes_service.clone();
    let invite_token_secret = state.invite_token_secret.clone();
    let max_group_messages = if config.max_group_messages > 0 {
        config.max_group_messages as u64
    } else {
        0
    };
    let secret_service = build_secret_service(&config)
        .await
        .unwrap_or_else(|err| panic!("failed to initialize secret provider: {}", err));
    let services_with_secret = Services {
        secret: secret_service,
        ..state.services.clone()
    };

    let runtime_token_resolver = build_bot_runtime_token_resolver(
        Arc::clone(&state),
        Arc::new(
            BcsHttpAuthBotRuntimeTokenResolver::default()
                .with_credentials(state.provider_credentials.clone()),
        ),
    );
    let provider_bypass_header_names = config
        .provider_http
        .bypass_headers
        .iter()
        .filter_map(|name| HeaderName::try_from(name.trim()).ok())
        .collect();

    let http_state = HttpAppState::new(services_with_secret)
        .with_group_application(group_application)
        .with_session_application(session_application)
        .with_register_application(state.openapi_v1.register_service.clone())
        .with_session_file_application(session_file_application)
        .with_bot_runtime_token_resolver(runtime_token_resolver)
        .with_health(Arc::new(BootstrapHealthPort {
            state: Arc::clone(&state),
        }))
        .with_async_chat_poll_wait_max_ms(config.async_chat_poll_wait_max_ms)
        .with_onboard_url_config(config.botchat_url.clone(), config.register_path.clone())
        .with_chat_run_cleanup(Arc::new(BootstrapRunChannelPort {
            run_channels: Arc::clone(&state.run_channels),
        }))
        .with_chat_run_events(Arc::new(BootstrapRunChannelPort {
            run_channels: Arc::clone(&state.run_channels),
        }))
        .with_bot_request(Arc::new(BootstrapBotRequestPort {
            bot_connections: Arc::clone(&state.bot_connections),
        }))
        .with_visibility_sync(Arc::new(BootstrapVisibilitySyncPort {
            fuse_client: state.fuse_client.clone(),
            bcsfuse_config: config.bcsfuse.clone(),
            bots_base_dir: config.bots_base_dir.clone(),
            registry: state.services.registry.clone(),
        }))
        .with_strict_container_validation(config.strict_container_validation)
        .with_onboard_policy(
            config.onboard_binding_enabled,
            config.default_visibility.clone(),
        )
        .with_service_api_keys(Arc::new(bcs_http::service_key::ApiKeyRegistry::new(
            config.api_keys.clone(),
        )))
        .with_manifest_config(
            crate::config_loader::Environment::resolve().as_str().to_string(),
            config.manifest.clone(),
        )
        .with_message_config(
            config.store_messages,
            max_group_messages,
            config.group_chat_delay_min_ms,
            config.group_chat_delay_max_ms,
            config.async_chat_run_timeout_ms,
        )
        .with_invite_config(
            invite_token_secret,
            config.invite.default_ttl_seconds,
            config.invite.base_url.clone(),
            config.invite.group_link_url.clone(),
            config.invite.session_link_url.clone(),
        )
        .with_allowed_switch_provider_ids(config.allowed_switch_provider_ids.clone())
        .with_provider_stream_gray_list(state.provider_stream_gray_list.clone())
        .with_chat_a2a_gray_admin(state.chat_a2a_gray_admin.clone())
        .with_provider_bypass_header_names(provider_bypass_header_names)
        .with_judge_enabled(config.llm.is_enabled())
        .with_channel_http_ingress(state.channel_http_ingress.clone())
        .with_auth_chain(state.auth_chain.clone(), state.auth_config.clone())
        .with_outbound_url_guard(state.outbound_url_guard.clone())
        .with_admin_invocation_runs(state.admin_invocation_runs.clone())
        .with_admission(state.admission_service.clone())
        .with_user_identity(Arc::new(
            ChainUserIdentityPort::new(state.auth_chain.clone()),
        ))
        .with_caller_ingress_source(Arc::new(
            ChainUserIdentityPort::new(state.auth_chain.clone()),
        ))
        .with_internal_bot_attributes_service(internal_bot_attributes_service);

    http_state
}

async fn build_secret_service(config: &crate::config::BcsConfig) -> crate::Result<Arc<dyn SecretService>> {
    let access = build_secret_access(config).await?;
    Ok(Arc::new(DefaultSecretService::new(access)))
}

pub async fn build_secret_access(
    config: &crate::config::BcsConfig,
) -> crate::Result<Arc<dyn SecretAccessPort>> {
    let provider = resolve_secret_provider(config);
    let provider_config = config
        .secret
        .providers
        .get(provider)
        .cloned()
        .unwrap_or_default();

    match provider {
        "noop" => {
            tracing::info!("secret.provider=noop; using NoopSecretAccess");
            Ok(Arc::new(NoopSecretAccess))
        }
        "env" => {
            let prefix = provider_config
                .get("prefix")
                .and_then(|value| value.as_str())
                .unwrap_or("BCS_SECRET_");
            tracing::info!(provider = "env", "secret backend enabled");
            Ok(Arc::new(EnvSecretAccess::new(prefix)))
        }
        other => match build_registered_secret_plugin(other, provider_config).await? {
            Some(registration) => {
                tracing::info!(provider = %registration.provider, "registered secret backend enabled");
                Ok(registration.access)
            }
            None => Err(crate::BcsError::InvalidConfig(format!(
                "secret provider '{other}' is not available in this binary"
            ))),
        },
    }
}

fn resolve_secret_provider(config: &crate::config::BcsConfig) -> &str {
    let configured = config.secret.provider.trim();
    if configured.is_empty() {
        "noop"
    } else {
        configured
    }
}

struct BootstrapHealthPort {
    state: Arc<BcsServerState>,
}

const BCS_VERSION: &str = concat!(
    env!("CARGO_PKG_VERSION"),
    " (",
    env!("GIT_COMMIT_HASH"),
    " ",
    env!("BUILD_DATE"),
    ")",
);

static HEALTH_VERSION_OVERRIDE: OnceLock<&'static str> = OnceLock::new();

pub fn set_health_version(version: &'static str) {
    if HEALTH_VERSION_OVERRIDE.set(version).is_err() {
        tracing::warn!(
            version,
            "health version override was already set; ignoring subsequent override"
        );
    }
}

fn health_version() -> String {
    HEALTH_VERSION_OVERRIDE
        .get()
        .copied()
        .unwrap_or(BCS_VERSION)
        .to_string()
}

#[async_trait]
impl HealthPort for BootstrapHealthPort {
    async fn health(&self) -> serde_json::Value {
        let is_leader = self.state.leader_election.is_leader().await.unwrap_or(true);
        let leader_info = self
            .state
            .leader_election
            .current_leader()
            .await
            .ok()
            .flatten();

        serde_json::json!({
            "status": "ok",
            "service": "bcs",
            "version": health_version(),
            "is_leader": is_leader,
            "pod_ip": bcs_leader_election::get_local_ip(),
            "leader_info": leader_info.map(|m| serde_json::json!({
                "pod_ip": m.node_id,
                "elected_at": m.elected_at_ms / 1_000,
            })),
        })
    }
}

pub(crate) struct BootstrapRunChannelPort {
    pub(crate) run_channels: Arc<RunChannelManager>,
}

#[async_trait]
impl ChatRunCleanupPort for BootstrapRunChannelPort {
    async fn unregister(&self, run_id: &str) {
        self.run_channels.unregister(run_id).await;
    }
}

#[async_trait]
impl ChatRunEventPort for BootstrapRunChannelPort {
    async fn register(
        &self,
        run_id: String,
        session_key: String,
        sender: mpsc::Sender<String>,
        source: Option<String>,
        from: Option<String>,
    ) {
        let current_span = tracing::Span::current();
        let is_gateway_dispatch = current_span.metadata().is_some_and(|metadata| {
            metadata.target() == "bcn_otel" && metadata.name() == "bcn.gateway.dispatch"
        });
        let (trace_parent, trace_context_status) = if source.as_deref() != Some("http-chat-async") {
            (None, "source_not_http_chat_async")
        } else if !is_gateway_dispatch {
            (None, "gateway_span_not_current")
        } else {
            let context = current_span.context();
            let span_context = context.span().span_context().clone();
            if span_context.is_valid() {
                (Some(span_context), "attached")
            } else {
                (None, "current_span_context_invalid")
            }
        };
        let trace_id = trace_parent
            .as_ref()
            .map(|context| context.trace_id().to_string())
            .unwrap_or_default();
        let parent_span_id = trace_parent
            .as_ref()
            .map(|context| context.span_id().to_string())
            .unwrap_or_default();
        tracing::info!(
            run_id = %run_id,
            session_key = %session_key,
            source = ?source,
            is_gateway_dispatch,
            trace_context_status,
            trace_id = %trace_id,
            parent_span_id = %parent_span_id,
            "Chat run trace context registration evaluated"
        );
        // The internal HTTP Run port registers an INTERNAL
        // sink only: the public Workbench writer can never
        // consume this String sender.
        self.run_channels
            .register_internal_with_trace_parent(
                run_id,
                session_key,
                sender,
                source,
                from,
                trace_parent,
            )
            .await;
    }

    async fn unregister(&self, run_id: &str) {
        self.run_channels.unregister(run_id).await;
    }
}

struct BootstrapBotRequestPort {
    bot_connections: Arc<BotConnectionRegistry>,
}

#[async_trait]
impl BotRequestPort for BootstrapBotRequestPort {
    async fn send_request(
        &self,
        bot_uuid: &str,
        method: &str,
        params: serde_json::Value,
        timeout_ms: u64,
    ) -> Result<serde_json::Value, String> {
        self.bot_connections
            .send_request(bot_uuid, method, params, timeout_ms)
            .await
    }
}

struct BootstrapVisibilitySyncPort {
    fuse_client: Option<Arc<FuseClient>>,
    bcsfuse_config: bcs_fuse_client::BcsFuseConfig,
    bots_base_dir: std::path::PathBuf,
    registry: Arc<dyn BotRegistryCoreService>,
}

async fn bot_is_active(registry: &dyn BotRegistryCoreService, bot_id: &str) -> bool {
    match registry.try_get(bot_id).await {
        Ok(Some(_)) => true,
        Ok(None) => false,
        Err(error) => {
            tracing::warn!(
                bot_id,
                error = %error,
                "Cannot verify Bot lifecycle state; skipping BCSFuse fallback sync"
            );
            false
        }
    }
}

#[async_trait]
impl VisibilitySyncPort for BootstrapVisibilitySyncPort {
    async fn sync_visibility(&self, request: VisibilitySyncRequest) {
        if self.bcsfuse_config.api_version == bcs_fuse_client::BcsFuseApiVersion::V2 {
            // V2 publication is driven by committed core mutations and the Card lifecycle.
            return;
        }
        if request.actor_kind == bcs_service_api::ActorKind::Human {
            return;
        }

        let Some(fuse_client) = self.fuse_client.clone() else {
            return;
        };

        match bcs_fusion::sync_worker_availability_with_retry(
            &self.bcsfuse_config,
            &fuse_client,
            &request.bot_uuid,
            &request.visibility,
        )
        .await
        {
            bcs_fusion::AvailabilitySyncOutcome::Updated
            | bcs_fusion::AvailabilitySyncOutcome::Failed => return,
            bcs_fusion::AvailabilitySyncOutcome::WorkerNotFound => {
                tracing::info!(
                    bot_id = %request.bot_uuid,
                    "Worker missing during availability sync; falling back to full sync"
                );
            }
        }

        if !bot_is_active(self.registry.as_ref(), &request.bot_uuid).await {
            tracing::info!(
                bot_id = %request.bot_uuid,
                "Bot was deleted before BCSFuse fallback sync; worker will not be recreated"
            );
            return;
        }

        let bot_context = match bcs_fusion::load_bot_context(&self.bots_base_dir, &request.bot_uuid)
        {
            Ok(ctx) => ctx,
            Err(e) => {
                tracing::info!(
                    bot_id = %request.bot_uuid,
                    error = %e,
                    "No local bot context found, syncing with empty context"
                );
                bcs_service_api::ContextBotSummary {
                    bot_uuid: request.bot_uuid.clone(),
                    name: None,
                    emoji: None,
                    identity: None,
                    soul: None,
                    rules: None,
                    memory: None,
                    tools: None,
                    agents: None,
                }
            }
        };
        let bot_name = request.capabilities.name.clone().unwrap_or_default();
        let sync_req = bcs_fusion::build_sync_request(
            &self.bcsfuse_config,
            &request.bot_uuid,
            &bot_name,
            request.capabilities.summary.as_deref(),
            &request.capabilities.domains,
            &request.capabilities.skills,
            &bot_context,
            &request.visibility,
        );

        bcs_fusion::sync_worker_with_retry(
            &self.bcsfuse_config,
            &fuse_client,
            &request.bot_uuid,
            &sync_req,
        )
        .await;

        // Deletion may race the full sync after the pre-check. If it won in
        // BCS while the remote sync was in flight, remove any worker the sync
        // just recreated. A deletion that starts after this check performs its
        // own catalog cleanup, so every ordering leaves the worker deleted.
        if !bot_is_active(self.registry.as_ref(), &request.bot_uuid).await {
            if !bcs_fusion::delete_worker_with_retry(
                &self.bcsfuse_config,
                &fuse_client,
                &request.bot_uuid,
            )
            .await
            {
                tracing::error!(
                    bot_id = %request.bot_uuid,
                    "Failed to remove worker recreated by racing visibility sync after retries"
                );
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use bcs_bot_store::MemoryProviderStore;
    use bcs_secret_local::InMemorySecretAccess;
    use futures::future::BoxFuture;
    use bcs_leader_election::StandaloneLeaderElection;
    use bcs_route_security::OutboundUrlGuard;
    use bcs_service_api::ProviderStreamGrayList;
    use bcs_service_api::{
        BotMetricCount, BotMetricsSnapshotPort, ChatRunMetricCount,
        DirectChatRunSnapshotPort, GroupMetricCount, GroupMetricsSnapshotPort,
        GroupSessionMetricCount, GroupSessionMetricsSnapshotPort, ProviderCredential,
        ProviderCredentialRepoPort, ServiceResult,
    };
    use bcs_services_container::Services;
    use bcs_ws::web::WorkbenchConnectionRegistry;
    use std::collections::HashMap;
    use tokio::sync::Mutex;
    use tracing::{Instrument, info_span, instrument::WithSubscriber};
    use tracing_subscriber::prelude::*;

    #[tokio::test]
    async fn deleted_bot_is_not_eligible_for_bcsfuse_fallback_sync() {
        let registry = bcs_bot::BotCore::new();
        registry
            .register("bot-deleted".to_string(), Default::default())
            .await
            .expect("register bot");
        assert!(bot_is_active(&registry, "bot-deleted").await);

        assert!(registry.soft_delete("bot-deleted").await);

        assert!(!bot_is_active(&registry, "bot-deleted").await);
    }

    fn test_secret_factory(
        provider_config: bcs_config_api::SecretProviderConfig,
    ) -> BoxFuture<'static, Result<bcs_secret_api::SecretPluginRegistration, bcs_secret_api::SecretPluginError>> {
        Box::pin(async move {
            let user = provider_config
                .get("user")
                .and_then(|value| value.as_str())
                .unwrap_or("svc")
                .to_string();
            Ok(bcs_secret_api::SecretPluginRegistration {
                provider: "test-secret".to_string(),
                access: Arc::new(InMemorySecretAccess::with_entries([(
                    "unit_secret",
                    user,
                    "unit-value".to_string(),
                )])),
            })
        })
    }

    inventory::submit! {
        bcs_secret_api::SecretPluginFactory {
            name: "test-secret",
            build: test_secret_factory,
        }
    }

    #[tokio::test]
    async fn default_secret_service_uses_noop_backend() {
        let service = build_secret_service(&crate::config::BcsConfig::default())
            .await
            .expect("default noop secret service builds");

        let err = service
            .get_secret("unit_secret")
            .await
            .expect_err("noop backend should not resolve secrets");

        assert!(matches!(err, bcs_service_api::application::SecretServiceError::Unavailable(_)));
    }

    #[tokio::test]
    async fn configured_unknown_secret_provider_fails_initialization() {
        let mut config = crate::config::BcsConfig::default();
        config.secret.provider = "missing-secret".to_string();

        let err = match build_secret_service(&config).await {
            Ok(_) => panic!("explicit unavailable provider should fail startup"),
            Err(err) => err,
        };

        assert!(matches!(err, crate::BcsError::InvalidConfig(_)));
    }

    #[tokio::test]
    async fn configured_registered_secret_provider_backs_secret_service() {
        let mut config = crate::config::BcsConfig::default();
        config.secret.provider = "test-secret".to_string();
        config.secret.providers.insert(
            "test-secret".to_string(),
            [(
                "user".to_string(),
                serde_json::Value::String("configured-user".to_string()),
            )]
            .into_iter()
            .collect(),
        );

        let service = build_secret_service(&config)
            .await
            .expect("registered provider should build");

        let secret = service
            .get_secret("unit_secret")
            .await
            .expect("registered provider should resolve secret");
        assert_eq!(secret.user, "configured-user");
        assert_eq!(secret.value, "unit-value");
    }

    #[test]
    fn health_version_uses_runtime_override_when_set() {
        super::set_health_version("0.1.0 (ocb dev/abc; avernet main/def; 2026-07-10)");

        let version = super::health_version();

        assert!(!version.contains('\n'));
        assert!(version.contains("ocb dev/abc"));
        assert!(version.contains("avernet main/def"));
        assert!(version.contains("2026-07-10"));
        assert!(!version.contains("build "));
    }

    #[tokio::test]
    async fn async_chat_run_registration_captures_current_trace_context() {
        let exporter = opentelemetry_sdk::trace::InMemorySpanExporterBuilder::new().build();
        let provider = opentelemetry_sdk::trace::SdkTracerProvider::builder()
            .with_simple_exporter(exporter)
            .build();
        let tracer = opentelemetry::trace::TracerProvider::tracer(&provider, "run-channel-test");
        let subscriber = tracing_subscriber::registry()
            .with(tracing_subscriber::EnvFilter::new("bcn_otel=info"))
            .with(tracing_opentelemetry::layer().with_tracer(tracer));
        let run_channels = Arc::new(RunChannelManager::new());
        let port = BootstrapRunChannelPort {
            run_channels: run_channels.clone(),
        };
        let (tx, _rx) = mpsc::channel(1);
        let (unrelated_tx, _unrelated_rx) = mpsc::channel(1);

        async move {
            let span = info_span!(target: "bcn_otel", "bcn.gateway.dispatch");
            async {
                port.register(
                    "run-traced".to_string(),
                    "group-1".to_string(),
                    tx,
                    Some("http-chat-async".to_string()),
                    None,
                )
                .await;
            }
            .instrument(span)
            .await;

            let unrelated = info_span!(target: "bcn_otel", "unrelated.span");
            async {
                port.register(
                    "run-unrelated".to_string(),
                    "group-1".to_string(),
                    unrelated_tx,
                    Some("http-chat-async".to_string()),
                    None,
                )
                .await;
            }
            .instrument(unrelated)
            .await;
        }
        .with_subscriber(subscriber)
        .await;

        assert!(run_channels.trace_parent("run-traced").await.is_some());
        assert!(run_channels.trace_parent("run-unrelated").await.is_none());
    }

    struct NoopGroupMetricsSnapshotPort;

    #[async_trait]
    impl GroupMetricsSnapshotPort for NoopGroupMetricsSnapshotPort {
        async fn group_counts(&self) -> ServiceResult<Vec<GroupMetricCount>> {
            Ok(Vec::new())
        }
    }

    struct NoopGroupSessionMetricsSnapshotPort;

    #[async_trait]
    impl GroupSessionMetricsSnapshotPort for NoopGroupSessionMetricsSnapshotPort {
        async fn group_session_counts(&self) -> ServiceResult<Vec<GroupSessionMetricCount>> {
            Ok(Vec::new())
        }
    }

    struct NoopBotMetricsSnapshotPort;

    #[async_trait]
    impl BotMetricsSnapshotPort for NoopBotMetricsSnapshotPort {
        async fn bot_counts(&self) -> ServiceResult<Vec<BotMetricCount>> {
            Ok(Vec::new())
        }
    }

    struct NoopDirectChatRunSnapshotPort;

    #[async_trait]
    impl DirectChatRunSnapshotPort for NoopDirectChatRunSnapshotPort {
        async fn direct_chat_run_counts(&self) -> ServiceResult<Vec<ChatRunMetricCount>> {
            Ok(Vec::new())
        }
    }

    struct RegisteredAgentpassResolver {
        fallback: Arc<dyn BotRuntimeTokenResolverPort>,
        observed_port: u16,
    }

    #[async_trait]
    impl BotRuntimeTokenResolverPort for RegisteredAgentpassResolver {
        async fn resolve_agentpass_agent_code(&self, _token: &str) -> Option<String> {
            Some(format!("registered-agent-code:{}", self.observed_port))
        }

        async fn try_provider_admin(&self, token: &str) -> Option<String> {
            self.fallback.try_provider_admin(token).await
        }
    }

    fn build_registered_agentpass_resolver(
        ctx: BotRuntimeTokenResolverBuildContext,
    ) -> Option<Arc<dyn BotRuntimeTokenResolverPort>> {
        Some(Arc::new(RegisteredAgentpassResolver {
            fallback: ctx.base,
            observed_port: ctx.state.config.port,
        }))
    }

    inventory::submit! {
        BotRuntimeTokenResolverFactoryRegistration {
            name: "test-agentpass",
            build: build_registered_agentpass_resolver,
        }
    }

    fn test_server_state(port: u16) -> Arc<BcsServerState> {
        let mut config = crate::BcsConfig::default();
        config.port = port;
        config.api.auth = Some(crate::api_auth_wiring::test_gateway_api_auth());
        let v1_state = BcsServerState::default_for_test();
        let credentials: Arc<dyn ProviderCredentialRepoPort> =
            Arc::new(MemoryProviderStore::new());
        let bot_ws_admission = config.bot_ws_admission.build();
        let http_output_permits = Arc::new(bcs_ws::shared::OutputPermitStore::new());
        let http_frontend_connections = Arc::new(
            WorkbenchConnectionRegistry::new()
                .with_output_permits(http_output_permits.clone()),
        );
        http_frontend_connections
            .set_delivery_admission(v1_state.delivery_admission.clone());
        Arc::new(BcsServerState {
            config,
            services: Services::noop(),
            speaking_leases: None,
            run_channels: Arc::new(RunChannelManager::new()),
            bot_connections: Arc::new(BotConnectionRegistry::new()),
            frontend_connections: http_frontend_connections.clone(),
            frontend_run_channels: Arc::new(
                RunChannelManager::new()
                    .with_output_permits(http_output_permits)
                    .with_connection_retirement(http_frontend_connections),
            ),
            session_authorization_core: v1_state.session_authorization_core.clone(),
            delivery_admission: v1_state.delivery_admission.clone(),
            coordination_processed: Arc::new(Mutex::new(HashMap::new())),
            leader_election: Arc::new(StandaloneLeaderElection::local()),
            lifecycle: Arc::new(Mutex::new(crate::lifecycle::LifecycleOrchestrator::new())),
            fuse_client: None,
            provider_credentials: credentials,
            provider_stream_gray_list: Arc::new(ProviderStreamGrayList::new(Vec::new())),
            chat_a2a_gray_admin: None,
            channel_http_ingress: None,
            group_metrics_snapshot: Arc::new(NoopGroupMetricsSnapshotPort),
            group_session_metrics_snapshot: Arc::new(NoopGroupSessionMetricsSnapshotPort),
            bot_metrics_snapshot: Arc::new(NoopBotMetricsSnapshotPort),
            direct_chat_run_snapshot: Arc::new(NoopDirectChatRunSnapshotPort),
            metrics: None,
            auth_chain: Arc::new(bcs_auth_api::AuthPluginChain::new(Vec::new())),
            auth_config: bcs_auth_api::AuthConfig::default(),
            explicit_api_auth: None,
            bot_ws_admission,
            gateway_principal_verifier: v1_state.gateway_principal_verifier.clone(),
            invite_token_secret: v1_state.invite_token_secret.clone(),
            group_session_secret_access: v1_state.group_session_secret_access.clone(),
            internal_bot_attributes_service: v1_state.internal_bot_attributes_service.clone(),
            openapi_v1: v1_state.openapi_v1,
            user_identity_port: None,
            auth_session_identity: None,
            outbound_url_guard: OutboundUrlGuard::allowing_private_networks_for_tests(),
            admin_invocation_runs: Arc::new(bcs_http::state::AdminInvocationStore::default()),
            connect_service: Arc::new(bcs_test_support::NoopConnectService),
            permission_profiles: v1_state.permission_profiles.clone(),
            edge_grants: v1_state.edge_grants.clone(),
            admission_service: Arc::new(bcs_test_support::NoopAdmissionService),
            #[cfg(any(test, feature = "test-utils"))]
            memory_group_repo: None,
        })
    }

    #[tokio::test]
    async fn unset_invite_config_uses_the_bootstrap_shared_invite_secret() {
        let state = test_server_state(21000);
        assert!(state.config.invite.token_secret.is_none());
        let expected = state.invite_token_secret.clone();

        let http_state = build_http_app_state(state).await;

        assert_eq!(http_state.invite_token_secret, expected);
    }

    #[tokio::test]
    async fn registered_runtime_token_resolver_extends_default_resolver() {
        let credentials = Arc::new(MemoryProviderStore::new());
        credentials
            .insert_credential(ProviderCredential {
                provider_id: "provider-1".to_string(),
                credential_kind: "provider_admin".to_string(),
                secret_value: "provider-admin-token".to_string(),
                disabled: false,
                created_at: 0,
                updated_at: 0,
            })
            .await
            .expect("insert provider admin credential");
        let credentials: Arc<dyn ProviderCredentialRepoPort> = credentials;
        let resolver = build_bot_runtime_token_resolver(test_server_state(21999), Arc::new(
            BcsHttpAuthBotRuntimeTokenResolver::default()
                .with_credentials(credentials),
        ));

        let agent_code = resolver
            .resolve_agentpass_agent_code("agentpass.header.sig")
            .await;

        assert_eq!(agent_code.as_deref(), Some("registered-agent-code:21999"));
        assert_eq!(
            resolver
                .try_provider_admin("provider-admin-token")
                .await
                .as_deref(),
            Some("provider-1")
        );
    }
}
