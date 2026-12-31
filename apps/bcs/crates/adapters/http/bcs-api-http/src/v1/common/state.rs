use std::sync::Arc;

use bcs_config_api::ManifestConfig;
use bcs_service_api::application::bot_query::BotQueryService;
use bcs_service_api::application::v1::{
    AuthService as ApplicationAuthService, BotService, CollaborationDefinitionService, CollaborationTemplateService, EventSubscriptionService, FriendConnectionService, GroupService, InvitationService, InviteCodeService, RegisterService,
    SessionFileApplicationService, SessionMessageService, SessionService,
};
use bcs_service_api::application::v1::bot_authority::BotAuthorityService;
use bcs_service_api::application::v1::bot_policy::BotPolicyService;
use bcs_service_api::application::channel::ChannelService;
use bcs_service_api::application::CollaborationRuntimeService;

use crate::v1::openapi::SessionFileUrlProjector;

use super::{InviteCodeGateState, PrincipalVerifier, TrustedBrowserOrigins};

pub trait PrincipalVerificationState: Clone + Send + Sync + 'static {
    fn principal_verifier(&self) -> &Arc<dyn PrincipalVerifier>;

    /// Trusted browser origins for the per-actual-source CSRF gate
    /// (spec §7.4). Composed by bootstrap whenever any cookie-kind source
    /// is registered; `None` fails closed for cookie-authenticated unsafe
    /// writes. Defaulted for narrow test/local states that never register
    /// a cookie source.
    fn trusted_browser_origins(&self) -> Option<&TrustedBrowserOrigins> {
        None
    }
}

#[derive(Clone)]
pub struct ApiState {
    pub directed_edge_service: Option<Arc<dyn bcs_service_api::application::v1::directed_edge::DirectedEdgeService>>,
    pub a2a_service: Option<Arc<dyn bcs_service_api::application::v1::a2a::A2aService>>,
    pub worker_task_service: Option<Arc<dyn bcs_service_api::application::TaskHandleService>>,
    pub bot_self_service: Option<Arc<dyn bcs_service_api::application::v1::BotSelfService>>,
    pub auth_service: Option<Arc<dyn ApplicationAuthService>>,
    pub auth_public_base_url: String,
    pub bot_service: Option<Arc<dyn BotService>>,
    pub event_subscription_service: Option<Arc<dyn EventSubscriptionService>>,
    pub group_context: Option<Arc<dyn bcs_service_api::application::v1::GroupContextApplicationService>>,
    pub group_service: Arc<dyn GroupService>,
    pub session_service: Arc<dyn SessionService>,
    pub message_service: Arc<dyn SessionMessageService>,
    pub invitation_service: Arc<dyn InvitationService>,
    pub invite_code_service: Option<Arc<dyn InviteCodeService>>,
    pub invite_code_gate_enabled: bool,
    pub public_invite_code_claim_enabled: bool,
    pub register_service: Arc<dyn RegisterService>,
    pub friend_connection_service: Option<Arc<dyn FriendConnectionService>>,
    pub channel_service: Option<Arc<dyn ChannelService>>,
    pub(crate) channel_bot_query: Option<Arc<dyn BotQueryService>>,
    pub(crate) dingtalk_callback_url: Option<String>,
    pub session_file_service: Option<Arc<dyn SessionFileApplicationService>>,
    pub session_file_url_projector: Option<SessionFileUrlProjector>,
    pub collaboration_template_service: Option<Arc<dyn CollaborationTemplateService>>,
    pub collaboration_definition_service: Option<Arc<dyn CollaborationDefinitionService>>,
    pub collaboration_runtime_service: Option<Arc<dyn CollaborationRuntimeService>>,
    pub collaboration_drafts: Option<Arc<dyn bcs_service_api::application::collaboration_draft::CollaborationDraftService>>,
    /// The unified `/api/v1/collaboration/` authority
    /// facade (manager set + ownership transfers,
    /// spec §5/§6). Fail-closed (handlers return
    /// `internal` if None) until the composition root
    /// mounts it.
    pub bot_authority_service: Option<Arc<dyn BotAuthorityService>>,
    /// The dedicated Owner-only public-group policy surface. Fail-closed
    /// (the handler answers `internal` when None) until the composition root
    /// mounts it; a missing wiring never fabricates a default value.
    pub bot_policy_service: Option<Arc<dyn BotPolicyService>>,
    pub manifest: ManifestConfig,
    pub manifest_env: String,
    pub principal_verifier: Arc<dyn PrincipalVerifier>,
    /// Trusted browser origins for the per-actual-source CSRF gate. Set by
    /// the composition root (Task 12 assembles real cookie sources and
    /// passes the `trusted_browser_origins` of `[api.auth]` through the
    /// `TrustedBrowserOrigins` constructor).
    pub trusted_browser_origins: Option<TrustedBrowserOrigins>,
}

impl ApiState {
    pub fn new(
        group_service: Arc<dyn GroupService>,
        session_service: Arc<dyn SessionService>,
        message_service: Arc<dyn SessionMessageService>,
        invitation_service: Arc<dyn InvitationService>,
        register_service: Arc<dyn RegisterService>,
        principal_verifier: Arc<dyn PrincipalVerifier>,
    ) -> Self {
        Self {
            directed_edge_service: None,
            a2a_service: None,
            worker_task_service: None,
            bot_self_service: None,
            auth_service: None,
            auth_public_base_url: "http://127.0.0.1/openapi/v1/auth".to_string(),
            bot_service: None,
            event_subscription_service: None,
            group_context: None,
            group_service,
            session_service,
            message_service,
            invitation_service,
            invite_code_service: None,
            invite_code_gate_enabled: false,
            public_invite_code_claim_enabled: false,
            register_service,
            friend_connection_service: None,
            channel_service: None,
            channel_bot_query: None,
            dingtalk_callback_url: None,
            session_file_service: None,
            session_file_url_projector: None,
            collaboration_template_service: None,
            collaboration_definition_service: None,
            collaboration_runtime_service: None,
            collaboration_drafts: None,
            bot_authority_service: None,
            bot_policy_service: None,
            manifest: ManifestConfig::default(),
            manifest_env: "local".to_string(),
            principal_verifier,
            trusted_browser_origins: None,
        }
    }

    pub fn with_a2a_service(mut self, service: Arc<dyn bcs_service_api::application::v1::a2a::A2aService>) -> Self {
        self.a2a_service = Some(service);
        self
    }

    /// Attach the trusted browser origins used by the per-actual-source
    /// CSRF gate for cookie-authenticated unsafe writes.
    pub fn with_trusted_browser_origins(mut self, origins: TrustedBrowserOrigins) -> Self {
        self.trusted_browser_origins = Some(origins);
        self
    }

    pub fn with_auth_service(
        mut self,
        service: Arc<dyn ApplicationAuthService>,
        public_base_url: String,
    ) -> Self {
        self.auth_service = Some(service);
        self.auth_public_base_url = public_base_url;
        self
    }

    pub fn with_bot_self_service(
        mut self,
        service: Arc<dyn bcs_service_api::application::v1::BotSelfService>,
    ) -> Self {
        self.bot_self_service = Some(service);
        self
    }

    /// Add the Bot control-plane V1 slice.
    ///
    /// The service remains optional until the production trusted-Principal
    /// rollout mounts this adapter in the bootstrap composition root.
    pub fn with_bot_service(mut self, bot_service: Arc<dyn BotService>) -> Self {
        self.bot_service = Some(bot_service);
        self
    }

    pub fn with_invite_code_service(mut self, service: Arc<dyn InviteCodeService>) -> Self {
        self.invite_code_service = Some(service);
        self
    }

    /// Enable or disable invite-code gating for protected routes.
    pub fn with_invite_code_gate_enabled(mut self, enabled: bool) -> Self {
        self.invite_code_gate_enabled = enabled;
        self
    }

    /// Enable or disable anonymous invite-code claiming.
    pub fn with_public_invite_code_claim_enabled(mut self, enabled: bool) -> Self {
        self.public_invite_code_claim_enabled = enabled;
        self
    }

    pub fn with_friend_connection_service(
        mut self,
        service: Arc<dyn FriendConnectionService>,
    ) -> Self {
        self.friend_connection_service = Some(service);
        self
    }

    /// Add the shared Channel application service. Channels reuse the legacy
    /// `ChannelService` impl; permission stays in the adapter, not the app.
    /// Fail-closed (handler returns `internal` if None) until bootstrap mounts it.
    pub fn with_channel_service(mut self, service: Arc<dyn ChannelService>) -> Self {
        self.channel_service = Some(service);
        self
    }

    /// Use the deployment's external BCN endpoint, never the incoming Host header.
    pub fn with_channel_context(
        mut self,
        bots: Arc<dyn BotQueryService>,
        endpoint: Option<&str>,
    ) -> Self {
        self.channel_bot_query = Some(bots);
        self.dingtalk_callback_url = endpoint.and_then(|base| {
            let base = url::Url::parse(base.trim()).ok()?;
            if !matches!(base.scheme(), "http" | "https") || !base.has_host()
                || !base.username().is_empty() || base.password().is_some()
                || base.query().is_some() || base.fragment().is_some()
            {
                return None;
            }
            Some(format!("{}/channels/dingtalk/callback", base.as_str().trim_end_matches('/')))
        });
        self
    }

    pub fn with_event_subscription_service(
        mut self,
        service: Arc<dyn EventSubscriptionService>,
    ) -> Self {
        self.event_subscription_service = Some(service);
        self
    }

    pub fn with_session_file_service(
        mut self,
        service: Arc<dyn SessionFileApplicationService>,
        url_projector: SessionFileUrlProjector,
    ) -> Self {
        self.session_file_service = Some(service);
        self.session_file_url_projector = Some(url_projector);
        self
    }

    /// Add the V1 collaboration-template catalog facade. Catalog reads are
    /// read-only and not scoped to a Bot or Session; permission stays on the
    /// protected boundary. Fail-closed (handler returns `internal` if None)
    /// until bootstrap mounts it.
    pub fn with_collaboration_template_service(
        mut self,
        service: Arc<dyn CollaborationTemplateService>,
    ) -> Self {
        self.collaboration_template_service = Some(service);
        self
    }

    /// Add the V1 collaboration-definition validation facade. Validation is a
    /// read-only compile/validate operation, not scoped to a Bot or Session;
    /// permission stays on the protected boundary. Fail-closed (handler returns
    /// `internal` if None) until bootstrap mounts it.
    pub fn with_collaboration_definition_service(
        mut self,
        service: Arc<dyn CollaborationDefinitionService>,
    ) -> Self {
        self.collaboration_definition_service = Some(service);
        self
    }

    /// Add the legacy CollaborationRuntime service for the v1 state-machine-run
    /// endpoints. Auth is performed in the HTTP layer; this service is reused
    /// verbatim. Fail-closed (handler returns `internal` if None) until
    /// bootstrap mounts it.
    pub fn with_collaboration_runtime_service(
        mut self,
        service: Arc<dyn CollaborationRuntimeService>,
    ) -> Self {
        self.collaboration_runtime_service = Some(service);
        self
    }

    /// Add the unified authority facade that serves the
    /// `/api/v1/collaboration/` manager/ownership-transfer
    /// surface (spec §5/§6). The application performs the
    /// Human/App admission per action; this state only
    /// carries the service.
    pub fn with_bot_authority_service(
        mut self,
        service: Arc<dyn BotAuthorityService>,
    ) -> Self {
        self.bot_authority_service = Some(service);
        self
    }

    /// Mount the dedicated Owner-only public-group policy use cases. When
    /// unwired, the policy route answers an internal error — never a
    /// fabricated default.
    pub fn with_bot_policy_service(
        mut self,
        service: Arc<dyn BotPolicyService>,
    ) -> Self {
        self.bot_policy_service = Some(service);
        self
    }

    /// Provide the bundle manifest config served by the public v1
    /// `/api/v1/collaboration/manifest` route.
    pub fn with_manifest_config(mut self, env: String, manifest: ManifestConfig) -> Self {
        self.manifest_env = env;
        self.manifest = manifest;
        self
    }
}

impl InviteCodeGateState for ApiState {
    fn invite_code_service(&self) -> Option<&Arc<dyn InviteCodeService>> {
        self.invite_code_service.as_ref()
    }

    fn invite_code_gate_enabled(&self) -> bool {
        self.invite_code_gate_enabled
    }
}

impl PrincipalVerificationState for ApiState {
    fn principal_verifier(&self) -> &Arc<dyn PrincipalVerifier> {
        &self.principal_verifier
    }

    fn trusted_browser_origins(&self) -> Option<&TrustedBrowserOrigins> {
        self.trusted_browser_origins.as_ref()
    }
}
