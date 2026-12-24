//! Shared consumer contracts for A2A configuration boundaries.
use bcs_service_api::application::a2a_bot::{A2aBotManagementService, ConfigureA2aBotCommand};
use bcs_service_api::core::a2a_bot::A2aBotCoreService;
use bcs_service_api::port::{a2a_card::A2aCardPort, repo::a2a_bot::{A2aBotRecord, A2aBotRepoPort, A2aCatalogRepoPort}};

/// Shared consumer contract for the read-only catalog projection. The caller
/// prepares an absent ID, a live Bot without a Card, and a live Bot with a
/// complete Card. This intentionally does not require management operations.
pub async fn a2a_catalog_repo_port_contract_tests(
    repo: &dyn A2aCatalogRepoPort,
    missing_id: &str,
    plain_id: &str,
    full_id: &str,
    plain_labels: &bcs_service_api::types::catalog_labels::CatalogLabels,
    full_labels: &bcs_service_api::types::catalog_labels::CatalogLabels,
    full_card: &serde_json::Value,
) {
    assert!(repo.catalog_snapshot(missing_id).await.unwrap().is_none());
    let plain = repo.catalog_snapshot(plain_id).await.unwrap().expect("plain Bot must exist");
    assert!(plain.agent_card.is_none(), "plain Bot must not be treated as an A2A management record");
    assert_eq!(&plain.catalog_labels, plain_labels);
    let full = repo.catalog_snapshot(full_id).await.unwrap().expect("Card Bot must exist");
    assert_eq!(full.agent_card.as_ref(), Some(full_card));
    assert_eq!(&full.catalog_labels, full_labels);
}

/// Caller supplies an existing active Gateway Bot without an A2A Card.
pub async fn a2a_bot_repo_port_contract_tests(repo: &dyn A2aBotRepoPort, record: A2aBotRecord) {
    assert!(repo.get(&record.bot_uuid).await.unwrap().is_none());
    assert!(repo.compare_and_set(&record, 0).await.unwrap());
    assert_eq!(repo.get(&record.bot_uuid).await.unwrap(), Some(record.clone()));
    let cards = repo.cards_for_bots(&[record.bot_uuid.clone(), "missing-contract-bot".into()]).await.unwrap();
    assert_eq!(cards.len(), 1);
    assert_eq!(cards[&record.bot_uuid], record.agent_card);
    let filtered = repo.discovery_cards(&[record.bot_uuid.clone()], Some("impossible-contract-search-39f0"), &[]).await.unwrap();
    assert_eq!(filtered.get(&record.bot_uuid), Some(&None));
    assert_eq!(repo.discovery_cards(&[record.bot_uuid.clone()], None, &[]).await.unwrap()[&record.bot_uuid],Some(record.agent_card.clone()));
    assert!(!repo.compare_and_set(&record, 0).await.unwrap());
    assert!(repo.refreshable(None,16).await.unwrap().iter().any(|card|card.bot_uuid==record.bot_uuid));
    let mut invalid = record.clone(); invalid.revision += 2;
    assert!(repo.compare_and_set(&invalid, record.revision).await.is_err());
    assert_eq!(repo.get(&record.bot_uuid).await.unwrap(), Some(record));
}

/// Shared Card-only repository contract. The caller supplies a live Provider
/// Bot, including one whose existing Card may be missing or malformed.
/// Backend-specific raw-column preservation is checked by implementation tests.
pub async fn generated_card_repo_port_contract_tests(
    repo: &dyn A2aBotRepoPort, provider_id: &str, bot_uuid: &str,
) {
    let source=repo.generated_card_source(provider_id,bot_uuid).await.unwrap().unwrap();
    assert_eq!(source.provider_id,provider_id);
    assert_eq!(source.bot_uuid,bot_uuid);
    assert!(!source.provider_bot_ref.is_empty());
    let card=serde_json::json!({"name":"Contract-generated","description":""});
    assert!(repo.write_generated_card(&source,&card).await.unwrap());
    // A stale snapshot cannot overwrite the committed Card.
    assert!(!repo.write_generated_card(&source,&card).await.unwrap());
    let next=repo.generated_card_source(provider_id,bot_uuid).await.unwrap().unwrap();
    assert_eq!(next.revision,source.revision+1);
    assert_eq!(next.name,source.name);
    assert_eq!(next.bot_info,source.bot_info);
    assert_eq!(next.provider_bot_ref,source.provider_bot_ref);
    assert_eq!(next.connection_mode,source.connection_mode);
    // Equal content is still a new write with a new revision.
    assert!(repo.write_generated_card(&next,&card).await.unwrap());
    assert_eq!(repo.generated_card_source(provider_id,bot_uuid).await.unwrap().unwrap().revision,next.revision+1);
    assert!(repo.generated_card_source("other-provider-contract",bot_uuid).await.unwrap().is_none());
}

/// Caller owns the listening HTTP fixture and verifies that it was hit.
pub async fn a2a_card_port_contract_tests(port: &dyn A2aCardPort, url: &str) {
    let card = port.fetch(url, true).await.unwrap();
    assert_eq!(card.interface.protocol_version, "1.0");
    assert!(card.raw.get("supportedInterfaces").is_some());
    assert!(port.fetch("file:///invalid-card", true).await.is_err());
}

pub async fn a2a_bot_core_service_contract_tests(core: &dyn A2aBotCoreService, record: A2aBotRecord) {
    let binding = core.provider_binding(&record.provider_id, &record.bot_uuid).await.unwrap();
    assert_eq!(binding.provider_bot_ref, record.provider_bot_ref);
    assert!(core.provider_binding("foreign-provider", &record.bot_uuid).await.is_err());
    assert_eq!(core.commit_card(record.clone(), 0).await.unwrap(), record);
    assert_eq!(core.cards_for_bots(&[record.bot_uuid.clone()]).await.unwrap()[&record.bot_uuid], record.agent_card);
    assert!(core.commit_card(record.clone(), 0).await.is_err());
    assert_eq!(core.get_card(&record.bot_uuid).await.unwrap(), Some(record));
}

pub async fn a2a_bot_management_service_contract_tests(service: &dyn A2aBotManagementService, command: ConfigureA2aBotCommand) {
    let mut unauthorized = command.clone(); unauthorized.provider_admin_token = "bad".into();
    assert!(service.configure(unauthorized).await.is_err());
    let record = service.configure(command.clone()).await.unwrap();
    assert_eq!(record.bot_uuid, command.bot_uuid);
    assert!(record.agent_card_url.is_some());
    let refreshed = service.refresh(&command.provider_id, &command.provider_admin_token, &command.bot_uuid, command.now_ms + 1000).await.unwrap();
    assert_eq!(refreshed.agent_card, record.agent_card);
    assert_eq!(refreshed, record, "identical refresh must preserve Card and revision");
    assert!(service.configure(command).await.is_err());
}

/// Explicit Card-aware registration contract: one successful creation,
/// non-replayable runtime credential and strict duplicate rejection. The driver
/// must also inspect the same persistent Bot/Card/authority state.
pub async fn a2a_registration_service_contract_tests(
    service: &dyn bcs_service_api::application::v1::RegisterService,
    command: bcs_service_api::application::v1::RegisterBot, card_url: &str,
) -> bcs_service_api::application::v1::BotRegistration {
    let result=service.register_a2a_bot(command.clone(),card_url.to_string()).await.unwrap();
    assert!(!result.bot_uuid.is_empty());assert!(!result.bot_token.is_empty());
    let scope=result.registration.as_ref().unwrap();
    assert_eq!(scope.mode,bcs_service_api::application::v1::ProviderRegistrationMode::Gateway);
    assert!(scope.webhook_url.is_none());assert!(scope.effective_webhook_url.is_none());
    assert!(service.register_a2a_bot(command,card_url.to_string()).await.is_err());
    result
}

pub async fn a2a_provider_registration_core_service_contract_tests(
    core: &dyn bcs_service_api::core::a2a_bot::A2aProviderRegistrationCoreService,
    provider: &str, token: &str, params: bcs_service_api::RegisterProviderBotParams,
    card: bcs_service_api::types::a2a_bot::A2aRegistrationCard,
) -> bcs_service_api::core::a2a_bot::A2aProviderRegistrationResult {
    assert!(core.register(provider, "wrong-contract-admin", params.clone(), card.clone()).await.is_err());
    let created = core.register(provider, token, params.clone(), card.clone()).await.unwrap();
    assert_eq!(created.binding.provider_id, provider);
    assert!(created.binding.webhook_url.is_none());
    assert!(!created.bot_runtime_token.is_empty());
    assert!(matches!(core.register(provider, token, params, card).await,
        Err(bcs_service_api::ServiceError::Conflict(_))));
    created
}

/// Each hook must yield a bounded decision. Only the stable public rejection
/// code and the current request identifier can be sent back to the provider.
pub async fn agent_before_save_port_contract_tests(
    hook: &dyn bcs_service_api::port::agent_before_save_hook::AgentBeforeSaveHook,
    ctx: &bcs_service_api::port::agent_before_save_hook::AgentSaveContext<'_>,
    expected: bcs_service_api::port::agent_before_save_hook::HookDecision,
) {
    use bcs_service_api::port::agent_before_save_hook::{AGENT_REGISTRATION_RISK, HookDecision};
    let timeout = hook.timeout();
    assert!(!timeout.is_zero());
    let Ok(result) = tokio::time::timeout(timeout, hook.before_save(ctx)).await else {
        panic!("admission exceeded the configured time limit");
    };
    if let HookDecision::Reject { public_code, request_id } = &result {
        assert_eq!(public_code, AGENT_REGISTRATION_RISK);
        assert_eq!(request_id, ctx.request_id);
    }
    assert_eq!(result, expected);
}
