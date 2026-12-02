//! Extracted verbatim from `server.rs`: composition-root state, its constructors, and the BcsServer struct.
use super::*;

/// BCS server state.
pub struct BcsServerState {
    /// Configuration.
    pub config: BcsConfig,

    /// Services bundle.
    pub services: Services,

    /// The SAME in-memory Group repo the in-memory/dev host builds on, for
    /// seeding committed group rows in embedded tests. Absent on durable and external-plugin
    /// builds. Test-profile-only seam, never consulted by production code.
    #[cfg(any(test, feature = "test-utils"))]
    pub memory_group_repo: Option<Arc<bcs_group_store::MemoryGroupRepo>>,

    /// Run channel manager for routing events back to clients (legacy, fallback).
    pub run_channels: Arc<RunChannelManager>,

    /// Bot socket sender registry owned by the WebSocket adapter.
    pub bot_connections: Arc<BotConnectionRegistry>,

    /// Workbench frontend sender registry owned by the WebSocket adapter.
    pub frontend_connections: Arc<WorkbenchConnectionRegistry>,

    /// Run-channel registry owned by the WebSocket adapter.
    pub frontend_run_channels: Arc<RunChannelManager>,

    /// Strict Session authorization snapshot Core (bot-authority
    /// plan Task 7): shared by the V1 connect authorization
    /// and the final-writer delivery authorization.
    pub session_authorization_core:
        Arc<dyn bcs_service_api::core::SessionAuthorizationCoreService>,

    /// Operation-boundary delivery admission (spec §8.2 — 已准入
    /// 输出不追溯): consulted once per accepted operation and per
    /// independent resource event; permits are frozen at admission.
    pub delivery_admission:
        Arc<dyn bcs_service_api::application::v1::DeliveryAdmissionService>,

    /// SQL speaking-lease store (spec §6.3, P3.3) shared by the flow's
    /// admission fence and the WS lease command entrance — one store,
    /// one epoch. `None` keeps lease commands answering an explicit
    /// error instead of a fabricated lease.
    pub speaking_leases:
        Option<Arc<dyn bcs_service_api::port::repo::session_speaking_lease::SpeakingLeaseRepoPort>>,

    /// Coordination echo deduplication store shared by bot WebSocket reconnects.
    pub coordination_processed: Arc<Mutex<std::collections::HashMap<String, u64>>>,

    /// Leader election port used by health and lifecycle.
    pub leader_election: Arc<dyn LeaderElectionPort>,

    /// Production lifecycle orchestrator for services with explicit startup/shutdown.
    pub lifecycle: Arc<Mutex<LifecycleOrchestrator>>,

    /// bcsfuse HTTP client (present when bcsfuse integration is enabled).
    pub fuse_client: Option<Arc<FuseClient>>,

    /// Provider credential repo used by HTTP auth adapter token resolution.
    pub provider_credentials: Arc<dyn ProviderCredentialRepoPort>,

    /// Runtime gray list controlling provider 2.0 SSE rollout by bot creator.
    pub provider_stream_gray_list: Arc<ProviderStreamGrayList>,

    /// Application-layer admin service for `bcs-cli chat` A2A gray rollout.
    pub chat_a2a_gray_admin: Option<Arc<dyn bcs_service_api::ChatA2aGrayAdminService>>,

    /// Host-mounted channel provider HTTP ingress routes.
    pub channel_http_ingress: Option<Arc<ChannelHttpIngressRegistry>>,

    /// Snapshot port for low-cardinality group metrics.
    pub group_metrics_snapshot: Arc<dyn GroupMetricsSnapshotPort>,

    /// Snapshot port for low-cardinality group session metrics.
    pub group_session_metrics_snapshot: Arc<dyn GroupSessionMetricsSnapshotPort>,

    /// Snapshot port for low-cardinality bot metrics.
    pub bot_metrics_snapshot: Arc<dyn BotMetricsSnapshotPort>,

    /// Snapshot port for low-cardinality direct chat run metrics.
    pub direct_chat_run_snapshot: Arc<dyn DirectChatRunSnapshotPort>,

    /// Optional Prometheus metrics runtime.
    pub metrics: Option<Arc<crate::metrics::MetricsRuntime>>,

    /// Auth plugin chain (built once at startup; shared by HTTP state and WS upgrade).
    pub auth_chain: Arc<bcs_auth_api::AuthPluginChain>,

    /// Auth chain configuration.
    pub auth_config: bcs_auth_api::AuthConfig,

    /// Rate limiter for `/ws/bot` upgrades; `None` when admission control is disabled.
    pub bot_ws_admission: Option<Arc<bcs_ws::bot::BotWsAdmission>>,

    /// The final V1 principal verifier for the V1 HTTP adapter composition: the
    /// ordered composite assembled from the explicit `[api.auth]` chain, wrapped
    /// ONCE by the Stateful outer gate. It is not a fallback to legacy config.
    pub gateway_principal_verifier: Arc<dyn PrincipalVerifier>,

    /// The V1 auth application facade assembled from the explicit
    /// `[api.auth]` chain when it enables an OAuth source, plus the externally
    /// addressable public base URL. `None` (an OAuth-less chain) answers the
    /// login family with `auth_not_configured`; `/user` still projects the
    /// verified Human caller.
    pub explicit_api_auth: Option<crate::api_auth_wiring::ExplicitApiAuthFacade>,

    /// Invite-token HMAC secret resolved once for every HTTP surface.
    pub invite_token_secret: Vec<u8>,

    /// Completed V1 HTTP adapter state assembled from the same runtime services as legacy HTTP.
    pub openapi_v1: ApiState,

    /// Bot attributes application service owned by the Provider-scoped HTTP adapter.
    pub internal_bot_attributes_service: Arc<dyn bcs_service_api::InternalBotAttributesService>,

    /// Configured secret source used for the session-bound Workbench credential.
    pub group_session_secret_access: Arc<dyn SecretAccessPort>,

    /// Shared OAuth identity port (used to build `/auth/*` route state).
    pub user_identity_port: Option<Arc<dyn bcs_auth_api::UserIdentityPort>>,

    /// Strict session identity port over the SAME store as
    /// `user_identity_port` (V1 API auth plan, Task 11): the login
    /// entries install/refresh/revoke sessions through it, and
    /// integration tests seed strict sessions via this handle.
    pub auth_session_identity: Option<Arc<dyn bcs_auth_api::session::AuthSessionIdentityPort>>,

    /// User-controlled outbound HTTP URL security policy.
    pub outbound_url_guard: OutboundUrlGuard,

    /// Process-local organization-admin invocation callback associations.
    pub admin_invocation_runs: Arc<AdminInvocationStore>,

    /// Edge-permission ConnectService (real DB-backed impl in the production
    /// path; the real impl over in-memory repo ports in the in-memory/dev
    /// path). Injected into the HTTP adapter `HttpAppState` for the
    /// `/friends/*` connect endpoints.
    pub connect_service: Arc<dyn bcs_service_api::application::ConnectService>,

    /// Registration-side active default profiles. Exposed at the composition
    /// root so integration checks can compare them with Connect's edge refs.
    pub permission_profiles: Arc<dyn bcs_service_api::port::repo::PermissionProfileRepoPort>,

    /// Edge grants written by Connect, exposed for store-level integration checks.
    pub edge_grants: Arc<dyn bcs_service_api::port::repo::EdgeGrantRepoPort>,

    /// Edge-permission AdmissionService (real DB-backed impl in the production
    /// path; Noop in the in-memory/dev path). Injected into the HTTP adapter
    /// `HttpAppState` for collaboration authorization decisions.
    pub admission_service: Arc<dyn bcs_service_api::application::AdmissionService>,
}

impl std::fmt::Debug for BcsServerState {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("BcsServerState")
            .field("config", &self.config)
            .field("services", &"<Services>")
            .field("run_channels", &"<RunChannelManager>")
            .field("bot_connections", &"<BotConnectionRegistry>")
            .field("frontend_connections", &"<WorkbenchConnectionRegistry>")
            .field("frontend_run_channels", &"<RunChannelManager>")
            .field("session_authorization_core", &"<SessionAuthorizationCoreService>")
            .field("delivery_admission", &"<DeliveryAdmissionService>")
            .field("coordination_processed", &"<CoordinationProcessed>")
            .field("leader_election", &"<LeaderElectionPort>")
            .field("lifecycle", &"<LifecycleOrchestrator>")
            .field("provider_credentials", &"<ProviderCredentialRepoPort>")
            .field("provider_stream_gray_list", &"<ProviderStreamGrayList>")
            .field("chat_a2a_gray_admin", &self.chat_a2a_gray_admin.is_some())
            .field("channel_http_ingress", &self.channel_http_ingress.is_some())
            .field("group_metrics_snapshot", &"<GroupMetricsSnapshotPort>")
            .field(
                "group_session_metrics_snapshot",
                &"<GroupSessionMetricsSnapshotPort>",
            )
            .field("bot_metrics_snapshot", &"<BotMetricsSnapshotPort>")
            .field("direct_chat_run_snapshot", &"<DirectChatRunSnapshotPort>")
            .field("metrics", &"<MetricsRuntime>")
            .field("auth_chain", &"<AuthPluginChain>")
            .field("auth_config", &self.auth_config)
            .field("gateway_principal_verifier", &"<PrincipalVerifier>")
            .field("explicit_api_auth", &self.explicit_api_auth.is_some())
            .field("invite_token_secret", &"<redacted>")
            .field("openapi_v1", &"<ApiState>")
            .field(
                "internal_bot_attributes_service",
                &"<InternalBotAttributesService>",
            )
            .field("group_session_secret_access", &"<SecretAccessPort>")
            .field("outbound_url_guard", &self.outbound_url_guard)
            .field("connect_service", &"<ConnectService>")
            .field("admission_service", &"<AdmissionService>")
            .finish()
    }
}

/// Optional composition-root extensions supplied by an embedding binary.
///
/// Public startup uses `Default`; internal binaries can inject implementations
/// of the public plugin contracts without adding private SDKs to this crate.
#[derive(Clone, Default)]
pub struct BcsServerExtensions {
    /// The host supplies standard HTTP operations; BCS owns the monolith task lifecycle.
    pub a2a_http: Option<Arc<dyn bcs_a2a_binding_api::delivery::HttpDeliveryPeer>>,
    /// Shared with separately assembled adapters; public bootstrap owns its sole worker.
    pub card_changes: Option<Arc<bcs_fusion::CardChangeQueue>>,
    pub auth_plugin_factories: Vec<AuthPluginFactory>,
    pub llm_provider: Option<Arc<dyn LlmChatCompletionPort>>,
    pub user_directory_plugin: Option<Arc<dyn UserDirectoryPlugin>>,
    pub leader_election: Option<LeaderElectionRegistration>,
}

impl BcsServerExtensions {
    /// Prepare one queue for both the public runtime and independently assembled adapters.
    pub fn with_shared_card_changes(config: &BcsConfig) -> Self {
        Self { card_changes: super::catalog_wiring::new_card_changes(config), ..Self::default() }
    }
}

#[cfg(any(test, feature = "test-utils"))]
impl Default for BcsServerState {
    /// A test-only state composed through the SAME explicit constructor the
    /// other in-memory server paths use. The config carries the smallest
    /// explicit gateway-only `[api.auth]` chain (with its test secret), so the
    /// default state can never bypass the required-auth boundary or fall back
    /// to a process-environment verifier.
    fn default() -> Self {
        let mut config = BcsConfig::default();
        config.bots_base_dir =
            std::env::temp_dir().join(format!("bcs-default-state-test-{}", uuid::Uuid::new_v4()));
        Self::memory_for_config(config)
    }
}

#[cfg(any(test, feature = "test-utils"))]
impl BcsServerState {
    /// In-memory test composition through the SAME explicit constructor the
    /// other test paths use. When the caller's fixture does not configure
    /// `[api.auth]`, the shared test gateway fixture is injected so test
    /// state can never bypass the required-auth boundary or fall back to a
    /// process-environment verifier.
    pub(super) fn memory_for_config(mut config: BcsConfig) -> Self {
        if config.api.auth.is_none() {
            config.api.auth = Some(crate::api_auth_wiring::test_gateway_api_auth());
        }
        Arc::try_unwrap(BcsServer::new_allowing_private_outbound_for_tests(config).state)
            .expect("test server state has one owner")
    }
}

impl BcsServerState {
    /// Create a default state for testing.
    #[cfg(test)]
    pub fn default_for_test() -> Self {
        Self::default()
    }
}

/// BCS server.
pub struct BcsServer {
    pub(super) v1_tracer: Option<(opentelemetry_sdk::trace::SdkTracer, super::v1_http_tracing::Propagation)>,
    pub(super) config: BcsConfig,
    pub(super) state: Arc<BcsServerState>,
}

#[cfg(test)]
mod card_change_extension_tests {
    use super::*;

    #[test]
    fn shared_card_changes_extension_follows_v2_wiring() {
        let mut config = crate::BcsConfig::default();
        config.bcsfuse.enabled = false;
        config.bcsfuse.api_version = bcs_fuse_client::BcsFuseApiVersion::V2;
        let disabled = BcsServerExtensions::with_shared_card_changes(&config);
        assert!(disabled.card_changes.is_none());

        config.bcsfuse.enabled = true;
        let enabled = BcsServerExtensions::with_shared_card_changes(&config);
        assert!(enabled.card_changes.is_some());
    }
}
