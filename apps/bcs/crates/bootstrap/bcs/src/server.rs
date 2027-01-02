//! HTTP server for the Bot Coordination Service.

use std::net::SocketAddr;
use std::path::PathBuf;
use std::sync::{Arc, OnceLock};
use std::time::Instant;
use std::time::{SystemTime, UNIX_EPOCH};

use async_trait::async_trait;
use axum::extract::MatchedPath;
use axum::extract::ws::WebSocketUpgrade as WsUpgrade;
use axum::{
    Router,
    body::Body,
    extract::{State, WebSocketUpgrade},
    http::{Request, StatusCode, header::CONTENT_TYPE},
    middleware::{self, Next},
    response::{IntoResponse, Json, Response},
    routing::get,
};
use tokio::sync::Mutex;
use tower_http::catch_panic::CatchPanicLayer;
use tower_http::cors::{AllowHeaders, AllowMethods, AllowOrigin, CorsLayer};
use tower_http::trace::TraceLayer;
use tracing::{debug, info, warn};

use crate::Result;
use crate::auth_wiring::AuthPluginFactory;
use crate::config::{
    BcsConfig, CollaborationTemplateStorageKind, GatewayPrincipalConfig, GroupSessionWsConfig,
    LlmConfig, LlmProviderType,
};
use crate::friend_connect_notification::HttpFriendConnectNotificationPort;
use crate::HttpFriendAuthSyncPort;
use crate::lifecycle::LifecycleOrchestrator;
use crate::plugins::{
    DbPluginKind, InfrastructurePlugins, LeaderElectionRegistration,
    build_human_mention_notify_port, build_registered_channel_provider,
    build_registered_leader_election, build_registered_llm_provider,
    build_registered_security_gateway, build_registered_user_directory,
};
use bcs_api_http::v1::gateway_principal::{GatewayPrincipalReSigner, GatewayPrincipalTrust};
use bcs_api_http::v1::openapi::SessionFileUrlProjector;
use bcs_api_http::{ApiState, PrincipalVerifier};
use bcs_app_bot::{
    BotPolicyServiceImpl, BotServiceConfig, BotServiceImpl, InternalBotAttributesServiceImpl,
};
use bcs_app_collaboration_definition::CollaborationDefinitionServiceImpl as V1CollaborationDefinitionServiceImpl;
use bcs_app_collaboration_template::CollaborationTemplateServiceImpl as V1CollaborationTemplateServiceImpl;
use bcs_app_group::GroupServiceImpl;
use bcs_app_invitation::{InvitationFriendshipServiceConfig, InvitationFriendshipServiceImpl};
use bcs_app_invite_code::InviteCodeServiceImpl;
use bcs_app_register;
use bcs_app_session::{
    GroupSessionConnectionServiceImpl, SessionFileApplicationServiceImpl,
    SessionServiceImpl,
};
use bcs_bot::{
    Bot, BotCandidateSearchCore, BotControlPlaneCore, BotCore, EmptyWorkerProfileCoreService,
    ProviderBotEvents, ProviderCore, ProviderManagement,
};
use bcs_bot_store::{DbProviderStore, PersistentBotRepo};
#[cfg(any(test, feature = "test-utils"))]
use bcs_bot_store::{MemoryBotRepo, MemoryProviderStore};
use bcs_channel::{BcsChannelService, ChannelServiceInboundSink};
use bcs_channel_api::{ChannelHttpIngressRegistry, ChannelProvider, ChannelProviderRegistry};
use bcs_channel_store::{
    DbChannelBindingStore, DbConversationSessionStore, DbHumanInputRequestStore,
    DbImParticipantStore, MemoryChannelBindingRepo, MemoryConversationSessionRepo,
    MemoryHumanInputRequestRepo, MemoryImParticipantRepo,
};
use bcs_collaboration_runtime::CollaborationRuntime;
use bcs_collaboration_store::{
    DbCollaborationTemplateRepo, MySqlCollaborationStore,
};
#[cfg(any(test, feature = "test-utils"))]
use bcs_collaboration_store::MemoryCollaborationStore;
use bcs_collaboration_template::{CollaborationTemplateServiceImpl, FileCollaborationTemplateRepo};
use bcs_db_api::DbSqlFlavor;
use bcs_invite_code_store::{DbInviteCodeStore, MemoryInviteCodeRepo};
use bcs_fuse_client::FuseClient;
use bcs_fusion::LocalFusionService;
use bcs_group::{GroupConfig, GroupCore, GroupManagement, GroupManagementWithRuntimeCleanup};
use bcs_group_store::MySqlGroupStore;
#[cfg(any(test, feature = "test-utils"))]
use bcs_group_store::MemoryGroupRepo;
use bcs_interaction::{InteractionManagement, InteractionTerminalObserver, MemoryInteractionStore};
use bcs_judge::{LlmJudgeService, NoopJudgeEvaluator};
use bcs_jwt::GroupSessionJwtService;
use bcs_leader_election::StandaloneLeaderElection;
use bcs_llm_anthropic::AnthropicLlmClient;
use bcs_llm_api::LlmChatCompletionPort;
use bcs_llm_openai_compatible::OpenAiCompatibleLlmClient;
use bcs_message::MessageService;
use bcs_message_flow::{A2aChat, BcsGroupFusion, BcsGroupMessageHistory, BcsMessageFlow};
use bcs_message_store::MySqlMessageStore;
#[cfg(any(test, feature = "test-utils"))]
use bcs_message_store::MemoryMessageRepo;
use bcs_organization::{OrganizationCore, OrganizationManagement};
use bcs_organization_store::DbOrganizationStore;
#[cfg(any(test, feature = "test-utils"))]
use bcs_organization_store::MemoryOrganizationRepo;
use bcs_relation::RelationCore;
use bcs_relation_store::DbRelationStore;
use bcs_route_security::OutboundUrlGuard;
use bcs_routing::MessageRouter;
use bcs_routing::security::SecurityInterceptor;
#[cfg(any(test, feature = "test-utils"))]
use bcs_secret_local::InMemorySecretAccess;
use bcs_security_gateway_api::SecurityGatewayPort;
use bcs_security_gateway_local::NoopSecurityGateway;
use bcs_service_api::application::v1::GroupSessionConnectionService;
use bcs_service_api::core::WorkerProfileCoreService;
use bcs_service_api::core::bot_policy::BotPolicyCoreService;
use bcs_service_api::interceptor::InterceptorChain;
use bcs_service_api::lifecycle::ServiceLifecycle;
use bcs_service_api::port::{
    EventRecordFactoryPort, EventRecorderPort, GroupSessionTokenPort, SecretAccessPort,
};
use bcs_service_api::{
    A2aChatRunService, A2aChatService, BotCandidateSearchCoreService,
    BotCatalogCleanupPort,
    BotControlPlaneCoreService, BotControlPlaneRepoPort, BotDeliveryPort, BotDeliveryTarget,
    BotMetricsSnapshotPort, BotRegistryCoreService, BotRunContextPort, BotTerminalEvent,
    BotTerminalObserverPort, BotTerminalState, CanResolveInteraction,
    ChannelBindingCleanupPort, ChannelService, CollaborationRuntimeService,
    CollaborationTemplateService, DirectChatClientKind,
    DirectChatRunEvent, DirectChatRunLifecycleHook, DirectChatRunReason, DirectChatRunSnapshotPort,
    FrontendDeliveryPort, GroupCoreService,
    GroupHistoryBotRequestPort, GroupManagementService, GroupMessageHistoryService,
    GroupMetricsSnapshotPort, GroupRepoPort, GroupSessionMetricsSnapshotPort,
    HandleBotTerminalEventCommand, HumanInputReadyEvent, InteractionService, InviteService,
    JudgeEvaluatorPort, LeaderElectionPort, MessageFlowService, MetricsResult,
    OrganizationCoreService, OrganizationManagementService, OrganizationRepoPort,
    ProviderBotBindingRepoPort, ProviderBotCoreService, ProviderBotEventService,
    ProviderCoreService, ProviderCredentialRepoPort, ProviderManagementService, ProviderRepoPort,
    NoopBotCatalogCleanupPort, ProviderStreamGrayList, RelationCoreService, RoutingCoreService,
    ServiceResult,
    SessionChannelDeliveryOutcome, SessionChannelOutboundPort, SessionManagementService,
    StateMachineResultPublishCommand, StateMachineResultPublisherPort, StateMachineTerminalEvent,
    SystemMessageService, WsCloseReason, WsErrorKind,
    WsLifecycleInstrumentationHook, WsPeer,
    port::repo::{
        ChannelBindingRepoPort, ConversationSessionRepoPort, HumanInputRequestRepoPort,
        ImParticipantRepoPort, MessageRepoPort, SessionRepoPort,
    },
};
use bcs_services_container::{Services, ServicesBuilder};
use bcs_session::{
    SessionLaunchApplication, SessionManagementServiceImpl, SessionManagementWithRuntimeCleanup,
};
use bcs_session_store::MySqlSessionStore;
#[cfg(any(test, feature = "test-utils"))]
use bcs_session_store::MemorySessionRepo;
use bcs_system_message::{
    SystemMessageDispatcherImpl, SystemMessageServiceImpl,
    producers::bot_hidden_notice::BotHiddenNoticeProducer,
    producers::bot_joined::BotJoinedMessageProducer, producers::bot_left::BotLeftMessageProducer,
    producers::generic::GenericNotificationMessageProducer,
    producers::human_joined::HumanJoinedMessageProducer,
    producers::participant_mode_changed::ParticipantModeChangedMessageProducer,
    producers::session_context::SessionContextMessageProducer,
};
use bcs_user_directory_api::UserDirectoryPlugin;
use bcs_ws::bot::BotConnectionRegistry;
use bcs_ws::shared::RunChannelManager;
use bcs_ws::web::{WorkbenchConnectionRegistry, WorkbenchFrontendDelivery};
use secrecy::{ExposeSecret, Secret};

mod channel_wiring;
mod a2a_wiring;
mod agent_save_wiring;
pub use agent_save_wiring::{AgentBeforeSaveFactory, AgentBeforeSaveRegistration};
mod catalog_wiring;
mod auth_resources;
mod infrastructure_helpers;
mod http_middleware;
mod lifecycle_wiring;
mod output_admission_wiring;
mod resource_builders;
mod server_construct;
mod server_infrastructure;
mod server_run;
mod v1_http_tracing;
mod state;
#[cfg(test)]
mod state_default_tests;
mod use_case_wiring;
mod wiring_common;
mod ws_dispatch;
mod ws_handlers;

use auth_resources::*;
use channel_wiring::*;
use http_middleware::*;
use lifecycle_wiring::*;
use output_admission_wiring::*;
use resource_builders::*;
use use_case_wiring::*;
use wiring_common::*;
use ws_dispatch::*;
use ws_handlers::*;

pub use resource_builders::{outbound_url_guard_from_config, resolve_config_secrets};
pub use state::{BcsServer, BcsServerExtensions, BcsServerState};

#[cfg(test)]
mod tests {
    use super::*;
    use bcs_service_api::RegisterProviderCommand;

    #[cfg(feature = "prometheus-metrics")]
    #[tokio::test]
    #[serial_test::serial]
    async fn dropped_http_metrics_guard_records_cancelled_request() {
        let mut config = BcsConfig::default();
        config.metrics.enabled = true;
        let metrics = crate::metrics::MetricsRuntime::install(&config)
            .expect("install metrics")
            .expect("metrics enabled");
        let route = "/metrics-test/{request_id}";

        {
            let _guard = HttpRequestMetricsGuard::new(
                metrics.clone(),
                route.to_string(),
                "POST".to_string(),
            );
        }

        let body = metrics.render();
        let env = metrics.env.as_ref();
        assert!(body.contains(&format!(
            "bcs_http_requests_total{{env=\"{env}\",route=\"{route}\",method=\"POST\",status_class=\"4xx\",result=\"error\"}}"
        )));
        assert!(body.contains(&format!(
            "bcs_http_request_cancellations_total{{env=\"{env}\",route=\"{route}\",method=\"POST\"}}"
        )));

        metrics.shutdown().await;
    }

    #[derive(Default)]
    struct RecordingSessionChannelOutbound {
        events: tokio::sync::Mutex<Vec<HumanInputReadyEvent>>,
    }

    #[derive(Default)]
    struct RecordingChannelBindingCleanup {
        deleted_bot_ids: tokio::sync::Mutex<Vec<String>>,
    }

    #[async_trait]
    impl ChannelBindingCleanupPort for RecordingChannelBindingCleanup {
        async fn delete_bindings_for_group(
            &self,
            _group_id: &str,
        ) -> bcs_service_api::ServiceResult<u64> {
            Ok(0)
        }

        async fn delete_bindings_for_bot(
            &self,
            bot_id: &str,
        ) -> bcs_service_api::ServiceResult<u64> {
            self.deleted_bot_ids.lock().await.push(bot_id.to_string());
            Ok(1)
        }
    }

    #[tokio::test]
    async fn provider_management_deletes_channel_bindings_when_provider_bot_is_deleted() {
        let temp_dir = tempfile::TempDir::new().expect("temp dir");
        let bot_repo = Arc::new(MemoryBotRepo::with_base_dir(temp_dir.path().to_path_buf()));
        let provider_repos = memory_provider_repos(bot_repo.clone(), Default::default());
        let control_plane_repo: Arc<dyn BotControlPlaneRepoPort> = bot_repo.clone();
        let bot_registry: Arc<dyn BotRegistryCoreService> = Arc::new(BotCore::with_provider_repos(
            bot_repo,
            provider_repos.provider_repo.clone(),
            provider_repos.provider_credentials.clone(),
            provider_repos.provider_bindings.clone(),
        ).with_bot_provider_repo(provider_repos.bot_providers.clone()));
        let relation: Arc<dyn bcs_service_api::RelationCoreService> =
            Arc::new(RelationCore::memory());
        let cleanup = Arc::new(RecordingChannelBindingCleanup::default());
        let provider_control_plane: Arc<dyn BotControlPlaneCoreService> =
            Arc::new(BotControlPlaneCore::new(
                control_plane_repo,
                provider_repos.provider_repo.clone(),
                provider_repos.provider_bindings.clone(),
            ).with_bot_provider_repo(provider_repos.bot_providers.clone()));
        let (_provider_core, _provider_bot_core, provider_management) =
            build_provider_services_with_webhook_url_guard_and_organization(
                &BcsConfig::default(),
                &provider_repos,
                bot_registry,
                relation,
                None,
                OutboundUrlGuard::allowing_private_networks_for_tests(),
                provider_control_plane.clone(),
                cleanup.clone(),
                Arc::new(NoopBotCatalogCleanupPort),
                None,
                None,
            ).expect("valid provider configuration");

        let registered = provider_management
            .register_provider(RegisterProviderCommand { a2a: None, caller_capabilities: None,
                collaboration_scope: None,
                slug: None,
                name: "Provider".to_string(),
                webhook_url: Some("https://provider.example.com/bcs/webhook".to_string()),
                admin_callback_url: None,
                auth_mode: bcs_domain::ProviderAuthMode::StaticBearer,
                created_by: "11111111".to_string(),
                protocol_version: None,
                coordination: None,
            })
            .await
            .expect("register provider");
        let bot = provider_management
            .register_provider_bot(bcs_service_api::RegisterProviderBotCommand { a2a_supported: false,
                webhook_url: None,
                provider_id: registered.provider_id.clone(),
                provider_admin_token: registered.provider_admin_token.clone(),
                name: "Bot".to_string(),
                summary: None,
                owners: vec!["11111111".to_string()],
                provider_bot_ref: "bot-ref-1".to_string(),
                domains: Vec::new(),
                skills: Vec::new(),
                scopes: Vec::new(),
                bot_uuid: None,
                reject_existing_bot_uuid: false,
                connection_mode: bcs_service_api::ProviderBotConnectionMode::Gateway,
                avatar: bcs_service_api::types::bot_profile::AvatarChange::Keep,
            })
            .await
            .expect("register provider bot");

        let outcome = provider_management
            .delete_provider_bot(bcs_service_api::DeleteProviderBotCommand {
                provider_id: registered.provider_id,
                provider_admin_token: registered.provider_admin_token,
                provider_bot_ref: "bot-ref-1".to_string(),
                allow_unbound_owner_suffixed_bot: false,
            })
            .await
            .expect("delete provider bot");

        assert!(outcome.deleted);
        assert_eq!(
            cleanup.deleted_bot_ids.lock().await.as_slice(),
            &[bot.bot_uuid]
        );
    }

    #[tokio::test]
    async fn new_allowing_private_outbound_for_tests_seeds_configured_group_session_secret() {
        let tmp = tempfile::TempDir::new().expect("temp dir");
        let mut config = BcsConfig::default();
        config.session_files.backend.insert(
            "data_dir".to_string(),
            toml::Value::String(tmp.path().to_string_lossy().into_owned()),
        );
        config.group_session_ws.signing_key_secret =
            "custom-group-session-ws-test-secret".to_string();
        config.api.auth = Some(crate::api_auth_wiring::test_gateway_api_auth());

        let server = BcsServer::new_allowing_private_outbound_for_tests(config);

        let _ = server.build_router().await.expect(
            "test constructor should seed group-session signing material under configured name",
        );
    }

    #[tokio::test]
    #[serial_test::serial]
    async fn public_constructor_does_not_install_test_group_session_signing_key() {
        let tmp = tempfile::TempDir::new().expect("temp dir");
        let mut config = BcsConfig::default();
        // The explicit V1 chain is required before any side effect; the public
        // constructor must still not seed the fixed TEST group-session key.
        config.api.auth = Some(crate::api_auth_wiring::test_gateway_api_auth());
        config.secret.provider = "env".to_string();
        config.session_files.backend.insert(
            "data_dir".to_string(),
            toml::Value::String(tmp.path().to_string_lossy().into_owned()),
        );

        // Supply only the explicit gateway key through the configured env
        // secret backend; the group-session key stays absent.
        unsafe {
            std::env::set_var(
                "BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY",
                "test-only-gateway-principal-signing-key",
            );
        }
        let server = BcsServer::new(config);
        unsafe {
            std::env::remove_var("BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY");
        }
        let error = match server.build_router().await {
            Ok(_) => panic!("public constructor must not install the fixed test signing key"),
            Err(error) => error,
        };

        assert!(error.to_string().contains(
            "group_session_ws.signing_key_secret 'bcn-group-session-ws-jwt' is required"
        ));
    }

    #[async_trait]
    impl SessionChannelOutboundPort for RecordingSessionChannelOutbound {
        async fn recover_human_input_requests(&self, run_id: &str, session_id: &str) -> ServiceResult<Vec<String>> {
            if run_id == "failed" { return Err(bcs_service_api::ServiceError::InternalError("recovery read failed".into())); }
            Ok(vec![format!("{run_id}/{session_id}/review")])
        }
        async fn publish_human_input_ready(
            &self,
            event: HumanInputReadyEvent,
        ) -> ServiceResult<SessionChannelDeliveryOutcome> {
            self.events.lock().await.push(event);
            Ok(SessionChannelDeliveryOutcome::Delivered)
        }
    }

    #[tokio::test]
    async fn deferred_session_channel_outbound_is_inert_until_initialized() {
        let (slot, deferred) = deferred_session_channel_outbound();
        assert!(deferred.recover_human_input_requests("run-1", "session-1").await.unwrap().is_empty());
        let event = HumanInputReadyEvent {
            event_id: "event-1".to_string(),
            group_id: "group-1".to_string(),
            session_id: "session-1".to_string(),
            run_id: "run-1".to_string(),
            node_id: "review".to_string(),
            execution: None,
            display_name: "Review".to_string(),
            instruction: "Review the draft".to_string(),
            assignee_actor_id: "human-1".to_string(),
            channel_type: "dingtalk".to_string(),
            notification_mode: bcs_domain::HumanInputNotificationMode::DirectAssignee,
            fixed_group_conversation_id: None,
            response_ref: "run-1/review".to_string(),
            upstream_artifacts: Vec::new(),
            judge_outcomes: vec!["approved".to_string()],
            timeout_deadline_ms: Some(60_000),
            loop_context: None,
        };

        assert_eq!(
            deferred
                .publish_human_input_ready(event.clone())
                .await
                .expect("uninitialized outbound"),
            SessionChannelDeliveryOutcome::NotApplicable
        );

        let recording = Arc::new(RecordingSessionChannelOutbound::default());
        assert!(slot.set(recording.clone()).is_ok());
        assert_eq!(deferred.recover_human_input_requests("run-1", "session-1").await.unwrap(), vec!["run-1/session-1/review"]);
        assert!(deferred.recover_human_input_requests("failed", "session-1").await.unwrap_err().to_string().contains("recovery read failed"));
        assert_eq!(
            deferred
                .publish_human_input_ready(event)
                .await
                .expect("initialized outbound"),
            SessionChannelDeliveryOutcome::Delivered
        );
        assert_eq!(recording.events.lock().await.len(), 1);
    }

    #[test]
    fn judge_llm_provider_selection_uses_public_provider_types() {
        let mut config = BcsConfig::default();
        assert_eq!(
            select_judge_llm_provider(&config).unwrap(),
            JudgeLlmProviderKind::None
        );

        config.llm.provider_type = LlmProviderType::OpenAiCompatible;
        assert_eq!(
            select_judge_llm_provider(&config).unwrap(),
            JudgeLlmProviderKind::OpenAiCompatible
        );

        config.llm.provider_type = LlmProviderType::Anthropic;
        assert_eq!(
            select_judge_llm_provider(&config).unwrap(),
            JudgeLlmProviderKind::Anthropic
        );
    }

    #[test]
    #[should_panic(expected = "standalone BCS server cannot use mysql")]
    fn standalone_template_service_rejects_mysql_storage() {
        let mut config = BcsConfig::default();
        config.collaboration.templates.storage_type = CollaborationTemplateStorageKind::Mysql;

        let _service = build_standalone_collaboration_template_service(&config);
    }

    #[test]
    fn configured_missing_channel_provider_fails_startup() {
        let mut config = BcsConfig::default();
        config.channels.enabled = true;
        config.channels.providers.insert(
            "missing-provider".to_string(),
            bcs_config_api::ChannelProviderConfig {
                enabled: true,
                ..Default::default()
            },
        );

        let result = build_configured_channel_providers(
            &config,
            Arc::new(MemoryChannelBindingRepo::new("test")),
        );

        assert!(matches!(
            result,
            Err(crate::BcsError::InvalidConfig(message))
                if message.contains("missing-provider")
        ));
    }

    #[tokio::test]
    async fn chat_run_events_registered_by_http_are_visible_to_frontend_fallback() {
        let tmp = tempfile::TempDir::new().expect("temp dir");
        let mut config = BcsConfig::default();
        config.session_files.backend.insert(
            "data_dir".to_string(),
            toml::Value::String(tmp.path().to_string_lossy().into_owned()),
        );
        config.api.auth = Some(crate::api_auth_wiring::test_gateway_api_auth());
        let server = BcsServer::new_allowing_private_outbound_for_tests(config);
        let (tx, mut rx) = tokio::sync::mpsc::channel(1);

        server
            .state
            .run_channels
            .register_internal(
                "http-run".to_string(),
                "bcs-cli:caller:http-run".to_string(),
                tx,
                Some("http-chat-async".to_string()),
                None,
            )
            .await;

        let result = server
            .state
            .services
            .frontend_delivery
            .publish(bcs_service_api::FrontendDeliveryCommand {
                target: bcs_service_api::FrontendDeliveryTarget::Group {
                    group_id: "bcs-cli:caller:http-run".to_string(),
                },
                event_json: r#"{"type":"event","event":"chat"}"#.to_string(),
                delivery_kind: bcs_service_api::FrontendDeliveryKind::WorkbenchEvent,
                run_fallback: Some(bcs_service_api::RunFallbackDelivery {
                    run_id: "bot-generated-run".to_string(),
                    session_id: "bcs-cli:caller:http-run".to_string(),
                    event_json: r#"{"type":"event","event":"chat.event"}"#.to_string(),
                }),
                exclude_conn_id: None,
                visibility_domain: bcs_domain::MessageVisibilityDomain::Chat,
                audience: Some(bcs_domain::MessageAudience::Public),
                operation_id: None,
                terminal: false,
                run_id: None,
            })
            .await
            .unwrap();

        assert_eq!(result.delivered, 1);
        assert_eq!(
            rx.recv().await,
            Some(r#"{"type":"event","event":"chat.event"}"#.to_string())
        );
    }

    #[tokio::test]
    async fn bot_ws_dispatch_state_reuses_coordination_dedup_store_for_reconnects() {
        let tmp = tempfile::TempDir::new().expect("temp dir");
        let mut config = BcsConfig::default();
        config.session_files.backend.insert(
            "data_dir".to_string(),
            toml::Value::String(tmp.path().to_string_lossy().into_owned()),
        );
        config.api.auth = Some(crate::api_auth_wiring::test_gateway_api_auth());
        let server = BcsServer::new_allowing_private_outbound_for_tests(config);

        let first = bot_ws_dispatch_state(&server.state);
        let second = bot_ws_dispatch_state(&server.state);

        assert!(Arc::ptr_eq(
            &first.coordination_processed,
            &second.coordination_processed
        ));
    }
}

#[cfg(test)]
#[path = "state_machine_result_tests.rs"]
mod state_machine_result_tests;
