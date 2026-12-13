//! A2A composition: official SDK/network adapters stay outside Bot core.
use std::sync::Arc;
use bcs_app_a2a_delivery::delivery::{A2aTaskDriver, InputRuntime};
use bcs_message_flow::a2a_delivery::A2aDeliveryCoreServiceImpl;
use bcs_a2a_http::card_fetch::HttpA2aCardFetcher;
use bcs_app_a2a_bot::A2aBotManagement;
use bcs_bot::core::a2a_bot::A2aBotCore;
use bcs_bot_store::a2a::DbA2aBotStore;
use bcs_db_api::DbPlugin;
use bcs_route_security::OutboundUrlGuard;
use bcs_service_api::{ProviderCoreService, application::a2a_bot::A2aBotManagementService};
use bcs_service_api::port::repo::{a2a_bot::A2aBotRepoPort, bot_provider::BotProviderRepoPort};

pub(super) fn build_card_management(
    db: Arc<dyn DbPlugin>, flavor:bcs_db_api::DbSqlFlavor, bots: Arc<dyn BotProviderRepoPort>,
    providers: Arc<dyn ProviderCoreService>, registry: Arc<dyn bcs_service_api::BotRegistryCoreService>,
    registry_repo: Arc<bcs_bot_store::PersistentBotRepo>,
    policy: Arc<bcs_service_api::types::catalog_labels::CatalogLabelPolicy>,
    guard: OutboundUrlGuard, grpc: Option<&bcs_a2a_http::grpc_mesh::GrpcMeshConfig>,
    catalog_changes: Option<Arc<dyn bcs_service_api::port::CatalogChangePort>>,
    bcs_interfaces: &crate::config::A2aCardBcsInterfacesConfig,
) -> crate::Result<(
    Arc<dyn A2aBotManagementService>,
    Arc<dyn bcs_service_api::core::a2a_bot::A2aBotCoreService>,
    Arc<dyn A2aBotRepoPort>,
)> {
    // One policy instance for every Card write path: registration and the Card Core.
    let bcs_interfaces = bcs_interfaces.policy().map_err(crate::BcsError::InvalidConfig)?;
    let cards = Arc::new(DbA2aBotStore::new(db, crate::env::resolve_env(), flavor).with_registry(&registry_repo));
    let registration = Arc::new(bcs_bot::core::a2a_provider_registration::A2aProviderRegistrationCore::new(providers.clone(), bots.clone())
        .with_catalog_changes(catalog_changes.clone()).with_bcs_interfaces(bcs_interfaces.clone()));
    let core = Arc::new(A2aBotCore::new(cards.clone(), bots).with_catalog_changes(catalog_changes)
        .with_bcs_interfaces(bcs_interfaces.clone()));
    let mut fetcher = HttpA2aCardFetcher::new(guard, vec![bcs_a2a_binding_api::tools::EXTENSION.into(),
        bcs_a2a_binding_api::tools::EXTENSION_V2.into(),
        bcs_a2a_binding_api::delivery::DEDUP_EXTENSION.into(),bcs_a2a_binding_api::structured_exec::EXTENSION.into()]);
    fetcher=fetcher.with_bcs_interfaces(bcs_interfaces.clone());
    if let Some(grpc)=grpc {fetcher=fetcher.with_grpc_mesh(grpc.clone())?;}
    Ok((
        Arc::new(A2aBotManagement::new(providers, core.clone(), Arc::new(fetcher)).with_catalog_label_policy(policy).with_registration(registration, registry)),
        core,
        cards,
    ))
}

pub(super) fn build_delivery(
    runs: Arc<dyn bcs_service_api::port::repo::a2a_run::A2aRunRepoPort>,
    credentials: Arc<dyn bcs_service_api::ProviderCredentialRepoPort>, config: &crate::BcsConfig,
    access: Arc<dyn bcs_service_api::port::SecretAccessPort>,
    http: Option<Arc<dyn bcs_a2a_binding_api::delivery::HttpDeliveryPeer>>,
) -> crate::Result<Arc<A2aTaskDriver>> {
    let mut core = A2aDeliveryCoreServiceImpl::new(runs, credentials);
    if let Some(gateway) = &config.chat_a2a_gateway {
        let (mode, _) = config.chat_a2a_gray.settings(bcs_config_api::A2aGrayScene::DirectA2a);
        if mode != bcs_config_api::ChatA2aGrayMode::Disable || gateway != &Default::default() {
            gateway.validate().map_err(|message| crate::BcsError::InvalidConfig(message.into()))?;
            core = core.with_chat_gateway(gateway.clone(), access);
        }
    }
    let mut transport = A2aTaskDriver::new(Arc::new(core));
    if let Some(grpc) = &config.a2a_grpc {
        grpc.validate().map_err(crate::BcsError::InvalidConfig)?;
        transport = transport.with_grpc_mesh(Arc::new(grpc.clone()))?;
    }
    let Some(http) = http else { return Ok(Arc::new(transport)); };
    if let Some(identity) = &config.a2a_http_identity {
        let plugin = bcs_app_identity_api::build_outbound_app_identity(identity)
            .map_err(|error| crate::BcsError::InvalidConfig(error.to_string()))?;
        transport = transport.with_app_identity(plugin)?;
    }
    if let Some(test_user) = &config.a2a_test_user {
        if crate::config_loader::Environment::resolve() != crate::config_loader::Environment::Pre {
            return Err(crate::BcsError::InvalidConfig("a2a_test_user is pre-release only".into()));
        }
        transport = transport.with_test_user(test_user.clone())?;
    }
    Ok(Arc::new(transport.with_http_peer(http)?))
}

pub(super) fn bind_input(
    transport:&A2aTaskDriver,service:Arc<dyn bcs_service_api::InteractionService>,
    deliveries:Arc<dyn bcs_service_api::ManagedMessageDeliveryService>,contexts:Arc<dyn bcs_service_api::BotRunContextPort>,config:&crate::BcsConfig,
) -> crate::Result<()> {
    config.a2a_input.validate().map_err(crate::BcsError::InvalidConfig)?;
    let budgets=Arc::new(bcs_message_flow::run_budget_management::RunBudgetManagement::new(
        Arc::new(bcs_message_flow::run_budget::RunBudgetCore),deliveries.clone(),contexts));
    transport.set_input_runtime(InputRuntime::new(service,deliveries,
        budgets,bcs_service_api::types::run_budget::RunBudgetLimits {
            input_wait_ms:config.a2a_input.wait_timeout_ms,total_run_ms:config.a2a_input.total_timeout_ms,
        }))?;Ok(())
}

pub(super) struct CardRefreshLoop(tokio::task::JoinHandle<()>);
impl Drop for CardRefreshLoop {
    fn drop(&mut self) { self.0.abort(); }
}

/// Kept alive by the serving future; bind failures and graceful shutdown drop it.
pub(super) fn start_card_refresh(service: Arc<dyn A2aBotManagementService>) -> CardRefreshLoop {
    CardRefreshLoop(tokio::spawn(async move {
        let mut ticker = tokio::time::interval(std::time::Duration::from_secs(10));
        ticker.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
        loop {
            ticker.tick().await;
            let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)
                .unwrap_or_default().as_millis() as i64;
            match service.refresh_due(now).await {
                Ok(count) if count > 0 => tracing::info!(count, "A2A due Cards refreshed"),
                Ok(_) => {}
                // Never print remote response bodies, source URLs or credentials.
                Err(_) => tracing::warn!("A2A Card maintenance failed; previous validated snapshot retained"),
            }
        }
    }))
}

pub(super) fn build_bot_core(
    repo:Arc<bcs_bot_store::PersistentBotRepo>,providers:&super::resource_builders::ProviderRepoBundle,
    db:Arc<dyn DbPlugin>,flavor:bcs_db_api::DbSqlFlavor,config:&crate::BcsConfig,guard:OutboundUrlGuard,
    catalog_changes:Option<Arc<dyn bcs_service_api::port::CatalogChangePort>>,
)->Arc<bcs_bot::BotCore> {
    Arc::new(bcs_bot::BotCore::with_provider_repos(repo,providers.provider_repo.clone(),
        providers.provider_credentials.clone(),providers.provider_bindings.clone())
        .with_bot_provider_repo(providers.bot_providers.clone())
        .with_catalog_changes(catalog_changes)
        .with_a2a_anonymous(config.a2a_allow_anonymous)
        .with_a2a_route_policy(guard,config.a2a_grpc.as_ref().map(|mesh|mesh.routes.iter().map(|route|route.interface_url.clone()).collect()).unwrap_or_default())
        .with_a2a_cards(Arc::new(DbA2aBotStore::new(db,crate::env::resolve_env(),flavor))))
}
