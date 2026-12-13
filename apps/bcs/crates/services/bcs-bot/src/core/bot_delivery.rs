use super::*;
use bcs_a2a_binding_api::delivery::DEDUP_EXTENSION;
use bcs_service_api::types::{a2a::{A2aBinding, A2aExtensionDeclaration, A2aInterface, A2aUpdateMode, ChatRoute}, a2a_auth::CHAT_GATEWAY};

fn warn_fallback(run_id: &str, bot_id: &str, reason: &str, transport: &str) {
    warn!(run_id, target_bot_uuid = bot_id, scene = "direct_a2a", reason,
        fallback_transport = transport, "chat gateway unavailable, using original transport");
}

fn gateway_interface(card: &serde_json::Value, url: &str) -> Option<A2aInterface> {
    let matching = card.get("supportedInterfaces")?.as_array()?.iter().find(|entry| {
        entry["protocolVersion"] == "1.0" && entry["protocolBinding"] == "JSONRPC"
            && entry["url"].as_str() == Some(url)
    })?;
    Some(A2aInterface {
        url: url.into(), binding: A2aBinding::JsonRpc, protocol_version: "1.0".into(),
        tenant: matching.get("tenant").and_then(serde_json::Value::as_str).map(str::to_owned),
        update_mode: if card["capabilities"]["streaming"] == true { A2aUpdateMode::Stream } else { A2aUpdateMode::Poll },
    })
}

impl BotCore {
    pub(super) async fn resolve_delivery_target_impl(
        &self, bot_id: &str, for_abort: bool, route: Option<&ChatRoute>, run_id: &str,
    ) -> ServiceResult<BotDeliveryTarget> {
        let bot = self
            .repo
            .try_get_for_delivery(bot_id)
            .await?
            .ok_or_else(|| ServiceError::BotNotFound(bot_id.to_string()))?;

        let binding = match &self.provider_bindings {
            Some(bindings) => bindings.get_binding_by_bot_uuid(bot_id).await?,
            None => None,
        };
        let Some(binding) = binding else {
            // The memory adapter retains affiliation, not a current Provider route.
            // Only live Plugin metadata can disambiguate an affiliated WS target.
            // SQL adapters have no local marker and keep the configured projection.
            if self.repo.local_provider_affiliation(bot_id).await? {
                let record = match &self.bot_providers {
                    Some(metadata) => metadata.get_provider_bot(bot_id).await?,
                    None => None,
                };
                if !record.is_some_and(|r| !r.is_deleted && r.connection_mode == bcs_service_api::bot_provider::BotConnectionMode::Plugin) {
                    return Err(ServiceError::InvalidOperation {
                        message: format!("Provider route unavailable for Bot '{bot_id}'"),
                        request_id: None,
                    });
                }
            }
            if matches!(route, Some(ChatRoute::Gateway { .. })) {
                if let Some(cards) = &self.a2a_cards {
                    if cards.get(bot_id).await?.is_some() {
                        return Err(ServiceError::InvalidOperation {
                            message: "A2A card has no Provider binding".into(), request_id: None });
                    }
                }
                warn_fallback(run_id, bot_id, "agent_card_missing", "websocket");
            }
            return Ok(BotDeliveryTarget::WebSocket { bot_id: bot.bot_uuid });
        };
        if binding.disabled {
            warn!(request_id = %bcs_observability::CurrentRequestId, bot_id = %bot_id, provider_id = %binding.provider_id, "resolve_delivery_target: provider bot binding disabled");
            return Err(ServiceError::InvalidOperation {
                message: format!("provider bot '{}' is disabled", bot_id),
                request_id: None,
            });
        }

        let providers = self.provider_repo.as_ref().ok_or_else(|| {
            ServiceError::InternalError("provider repo not configured".to_string())
        })?;
        let provider = providers
            .get_provider(&binding.provider_id)
            .await?
            .ok_or_else(|| {
                warn!(request_id = %bcs_observability::CurrentRequestId, bot_id = %bot_id, provider_id = %binding.provider_id, "resolve_delivery_target: provider not found");
                ServiceError::InvalidOperation {
                    message: format!("provider '{}' not found", binding.provider_id),
                    request_id: None,
                }
            })?;
        if provider.disabled {
            warn!(request_id = %bcs_observability::CurrentRequestId, bot_id = %bot_id, provider_id = %provider.provider_id, "resolve_delivery_target: provider disabled");
            return Err(ServiceError::InvalidOperation {
                message: format!("provider '{}' is disabled", provider.provider_id),
                request_id: None,
            });
        }
        let downlink = parse_downlink_config(&provider.config)?;
        if !downlink.enabled {
            warn!(request_id = %bcs_observability::CurrentRequestId, bot_id = %bot_id, provider_id = %provider.provider_id, "resolve_delivery_target: provider downlink disabled");
            return Err(ServiceError::InvalidOperation {
                message: format!("provider '{}' downlink is disabled", provider.provider_id),
                request_id: None,
            });
        }

        let card = match (route, &self.a2a_cards) {
            (None | Some(ChatRoute::Gateway { .. }), Some(cards)) => cards.get(bot_id).await?,
            _ => None,
        };
        if let Some(card) = &card {
            if card.provider_id != binding.provider_id || card.provider_bot_ref != binding.provider_bot_ref {
                return Err(ServiceError::InvalidOperation {
                    message: "A2A configuration unavailable or binding changed".into(), request_id: None });
            }
        }
        let gateway = match route {
            Some(ChatRoute::Gateway { url }) => {
                let selected = card.as_ref().and_then(|record| {
                    let interface = gateway_interface(&record.agent_card, url)?;
                    let dedup = record.agent_card.pointer("/capabilities/extensions")
                        .and_then(serde_json::Value::as_array)
                        .is_some_and(|items| items.iter().any(|item| item["uri"] == DEDUP_EXTENSION));
                    Some((interface, record.revision, dedup))
                });
                if selected.is_none() {
                    let reason = if card.is_none() { "agent_card_missing" } else { "bcn_http_interface_missing" };
                    warn_fallback(run_id, bot_id, reason, "http_provider");
                }
                selected
            }
            Some(ChatRoute::FrozenGateway(frozen)) => Some((frozen.interface.clone(), frozen.card_revision,
                frozen.extensions.iter().any(|uri| uri == DEDUP_EXTENSION))),
            _ => None,
        };
        if let Some((interface, card_revision, dedup)) = gateway {
            if interface.binding != A2aBinding::JsonRpc || interface.protocol_version != "1.0"
                || !interface.url.starts_with("https://")
                || self.a2a_url_guard.validate_configured_http_url(&interface.url).is_err()
            {
                return Err(ServiceError::InvalidOperation { message: "chat gateway destination rejected".into(), request_id: None });
            }
            return Ok(BotDeliveryTarget::A2a {
                bot_id: bot.bot_uuid, provider_id: provider.provider_id, provider_bot_ref: binding.provider_bot_ref,
                credential_kind: CHAT_GATEWAY.into(), bearer: RedactedToken::new(""), interface, card_revision,
                extensions: dedup.then(|| A2aExtensionDeclaration {
                    uri: DEDUP_EXTENSION.into(), required: None, params: serde_json::Value::Null,
                }).into_iter().collect(),
            });
        }
        let credential_kind = "downlink_bcs_to_provider";
        let credentials = self.provider_credentials.as_ref().ok_or_else(|| {
            ServiceError::InternalError("provider credential repo not configured".to_string())
        })?;
        let credential=credentials.get_credential_by_kind(&provider.provider_id,credential_kind).await?;
        if let Some(card) = card.filter(|_| route.is_none()) {
            let ready=credential.as_ref().is_some_and(|value|!value.disabled && !value.secret_value.trim().is_empty());
            let auth=bcs_service_api::types::a2a_auth::select_authentication(&card.agent_card,true,ready)
                .map_err(|message|ServiceError::InvalidOperation {message:message.into(),request_id:None})?;
            let bearer=match auth {
                bcs_service_api::types::a2a_auth::A2aAuthentication::Anonymous=>String::new(),
                bcs_service_api::types::a2a_auth::A2aAuthentication::ProviderBearer=>credential.ok_or_else(||ServiceError::InternalError("validated credential disappeared".into()))?.secret_value,
            };
            let extensions=if for_abort {vec![]} else {card.agent_card.pointer("/capabilities/extensions").and_then(serde_json::Value::as_array)
                .into_iter().flatten().map(|value|serde_json::from_value(value.clone())).collect::<Result<Vec<_>,_>>()?};
            return Ok(BotDeliveryTarget::A2a {bot_id:bot.bot_uuid,provider_id:provider.provider_id,
                provider_bot_ref:binding.provider_bot_ref,interface:self.select_a2a_route(&card.agent_card)?,
                credential_kind:auth.credential_kind().into(),bearer:RedactedToken::new(bearer),card_revision:card.revision,extensions});
        }
        let credential=credential.filter(|value|!value.disabled).ok_or_else(||ServiceError::InvalidOperation {
            message:"Provider downlink credential unavailable".into(),request_id:None})?;
        let webhook_url = binding.webhook_url.as_ref().or(downlink.webhook_url.as_ref())
            .ok_or_else(|| ServiceError::InvalidOperation {
                message: "missing_delivery_endpoint: configure a Bot or Provider webhook_url".to_string(),
                request_id: None,
            })?.clone();
        info!(
            bot_id = %bot_id,
            provider_id = %provider.provider_id,
            provider_bot_ref = %binding.provider_bot_ref,
            protocol_version = %downlink.protocol_version,
            "resolve_delivery_target: resolved http provider target"
        );
        Ok(BotDeliveryTarget::HttpProvider {
            bot_id: bot.bot_uuid,
            provider_id: provider.provider_id,
            provider_bot_ref: binding.provider_bot_ref,
            webhook_url,
            bcs_to_provider_token: RedactedToken::new(credential.secret_value),
            protocol_version: downlink.protocol_version,
        })
    }

    pub(super) async fn try_runtime_activity_for_impl(
        &self,
        bot_ids: &[String],
    ) -> ServiceResult<RuntimeActivitySnapshot> {
        let observed_at_ms = unix_millis_now();
        // ONE observation of the current instance's WS
        // connection set.
        let ws_connected = self
            .repo
            .list_connected()
            .await
            .into_iter()
            .collect::<HashSet<_>>();
        let mut active: HashSet<String> = bot_ids
            .iter()
            .filter(|bot_id| ws_connected.contains(*bot_id))
            .cloned()
            .collect();
        let mut provider_candidates = bot_ids
            .iter()
            .filter(|bot_id| !ws_connected.contains(*bot_id))
            .cloned()
            .collect::<Vec<_>>();
        // The core NEVER returns duplicates regardless of
        // caller input.
        provider_candidates.dedup();

        let Some(provider_bindings) = &self.provider_bindings else {
            return Ok(self.activity_snapshot(observed_at_ms, bot_ids, active));
        };
        let Some(provider_repo) = &self.provider_repo else {
            return Ok(self.activity_snapshot(observed_at_ms, bot_ids, active));
        };
        let Some(provider_credentials) = &self.provider_credentials else {
            return Ok(self.activity_snapshot(observed_at_ms, bot_ids, active));
        };

        // Bounded provider resolution: at most
        // AUTHORITY_QUERY_CHUNK ids per bindings query (spec
        // §8.0: 有界块数而非 N 次 DB 往返).
        let mut bindings = Vec::new();
        for chunk in provider_candidates.chunks(
            bcs_service_api::types::bot_authority::AUTHORITY_QUERY_CHUNK,
        ) {
            bindings.extend(
                provider_bindings
                    .list_bindings_by_bot_uuids(chunk)
                    .await?,
            );
        }
        let provider_ids = bindings
            .iter()
            .filter(|binding| !binding.disabled)
            .map(|binding| binding.provider_id.clone())
            .collect::<HashSet<_>>()
            .into_iter()
            .collect::<Vec<_>>();
        if provider_ids.is_empty() {
            return Ok(self.activity_snapshot(observed_at_ms, bot_ids, active));
        }

        let providers = provider_repo
            .list_providers_by_ids(&provider_ids)
            .await?
            .into_iter()
            .map(|provider| (provider.provider_id.clone(), provider))
            .collect::<HashMap<_, _>>();
        let credentials = provider_credentials
            .list_credentials_by_kind_for_providers(
                &provider_ids,
                "downlink_bcs_to_provider",
            )
            .await?
            .into_iter()
            .map(|credential| (credential.provider_id.clone(), credential))
            .collect::<HashMap<_, _>>();

        let a2a = self.a2a_availability(&provider_candidates).await?;
        // Same routability predicates as the legacy
        // per-bot target resolution: binding, provider and
        // credential enabled, downlink enabled and one
        // delivery endpoint resolvable.
        for binding in bindings {
            if binding.disabled {
                continue;
            }
            let card = a2a.get(&binding.bot_uuid);
            if card.is_some_and(|card| !card.ready || card.provider_id != binding.provider_id
                || card.provider_bot_ref != binding.provider_bot_ref) { continue; }
            let Some(provider) = providers.get(&binding.provider_id) else {
                continue;
            };
            if provider.disabled {
                continue;
            }
            let Ok(downlink) = parse_downlink_config(&provider.config) else {
                continue;
            };
            if !downlink.enabled
                || (card.is_none() && binding.webhook_url.as_ref().or(downlink.webhook_url.as_ref()).is_none())
            {
                continue;
            }
            let credential=credentials.get(&binding.provider_id);
            if let Some(card)=card {
                let ready=credential.is_some_and(|value|!value.disabled && !value.secret_value.trim().is_empty());
                if bcs_service_api::types::a2a_auth::select_authentication(&card.authentication,true,ready).is_err() {continue;}
            } else if !credential.is_some_and(|value|!value.disabled) {continue;}
            active.insert(binding.bot_uuid);
        }
        Ok(self.activity_snapshot(observed_at_ms, bot_ids, active))
    }

    pub(super) async fn list_runtime_active_bot_ids_impl(
        &self,
        bot_ids: &[String],
    ) -> Vec<String> {
        let mut active = HashSet::new();
        let mut provider_candidates = Vec::new();
        for bot_id in bot_ids {
            if self.repo.is_connected(bot_id).await {
                active.insert(bot_id.clone());
            } else {
                provider_candidates.push(bot_id.clone());
            }
        }

        let a2a = match self.a2a_availability(&provider_candidates).await {
            Ok(states) => states,
            Err(error) => {
                warn!(%error, "A2A availability read failed");
                return active.into_iter().collect();
            }
        };
        let Some(provider_bindings) = &self.provider_bindings else {
            return active.into_iter().collect();
        };
        let Some(provider_repo) = &self.provider_repo else {
            return active.into_iter().collect();
        };
        let Some(provider_credentials) = &self.provider_credentials else {
            return active.into_iter().collect();
        };

        let bindings = match provider_bindings
            .list_bindings_by_bot_uuids(&provider_candidates)
            .await
        {
            Ok(bindings) => bindings,
            Err(error) => {
                warn!(request_id = %bcs_observability::CurrentRequestId, error = %error, "list_runtime_active_bot_ids: failed to list provider bindings");
                return active.into_iter().collect();
            }
        };
        let provider_ids = bindings
            .iter()
            .filter(|binding| !binding.disabled)
            .map(|binding| binding.provider_id.clone())
            .collect::<HashSet<_>>()
            .into_iter()
            .collect::<Vec<_>>();
        if provider_ids.is_empty() {
            return active.into_iter().collect();
        }

        let providers = match provider_repo.list_providers_by_ids(&provider_ids).await {
            Ok(providers) => providers,
            Err(error) => {
                warn!(request_id = %bcs_observability::CurrentRequestId, error = %error, "list_runtime_active_bot_ids: failed to list providers");
                return active.into_iter().collect();
            }
        };
        let credentials = match provider_credentials
            .list_credentials_by_kind_for_providers(
                &provider_ids,
                "downlink_bcs_to_provider",
            )
            .await
        {
            Ok(credentials) => credentials,
            Err(error) => {
                warn!(request_id = %bcs_observability::CurrentRequestId, error = %error, "list_runtime_active_bot_ids: failed to list provider credentials");
                return active.into_iter().collect();
            }
        };

        let providers = providers
            .into_iter()
            .map(|provider| (provider.provider_id.clone(), provider))
            .collect::<HashMap<_, _>>();
        let credentials = credentials
            .into_iter()
            .map(|credential| (credential.provider_id.clone(), credential))
            .collect::<HashMap<_, _>>();

        for binding in bindings {
            if binding.disabled {
                continue;
            }
            let card = a2a.get(&binding.bot_uuid);
            if card.is_some_and(|card| !card.ready || card.provider_id != binding.provider_id
                || card.provider_bot_ref != binding.provider_bot_ref) { continue; }
            let Some(provider) = providers.get(&binding.provider_id) else {
                continue;
            };
            if provider.disabled {
                continue;
            }
            let Ok(downlink) = parse_downlink_config(&provider.config) else {
                continue;
            };
            if !downlink.enabled
                || (card.is_none() && binding.webhook_url.as_ref().or(downlink.webhook_url.as_ref()).is_none())
            {
                continue;
            }
            let credential=credentials.get(&binding.provider_id);
            if let Some(card)=card {
                let ready=credential.is_some_and(|value|!value.disabled && !value.secret_value.trim().is_empty());
                if bcs_service_api::types::a2a_auth::select_authentication(&card.authentication,true,ready).is_err() {continue;}
            } else if !credential.is_some_and(|value|!value.disabled) {continue;}
            active.insert(binding.bot_uuid);
        }

        active.into_iter().collect()
    }
    fn select_a2a_route(&self, card:&serde_json::Value)->ServiceResult<bcs_service_api::types::a2a_bot::A2aInterface> {
        use bcs_service_api::types::a2a_bot::{select_a2a_interface,A2aBinding};
        let projected = bcs_a2a_binding_api::registry().project(card).map_err(|_|ServiceError::InvalidOperation {
            message:"A2A custom interface is unavailable".into(),request_id:None})?;
        select_a2a_interface(&projected,|binding,url|match binding {
            A2aBinding::Custom=>bcs_a2a_binding_api::registry().fingerprint(url).is_ok(),
            A2aBinding::HttpJson|A2aBinding::JsonRpc=>bcs_service_api::types::a2a_bot::http_interface_address_allowed(url)
                && self.a2a_url_guard.validate_configured_http_url(url).is_ok(),
            A2aBinding::Grpc=>self.a2a_grpc_urls.iter().any(|allowed|allowed==url),
        }).map_err(|_|ServiceError::InvalidOperation {message:"A2A Card has no interface allowed by current deployment policy".into(),request_id:None})
    }
    async fn a2a_availability(&self, ids: &[String]) -> ServiceResult<HashMap<String, bcs_service_api::types::a2a_bot::A2aBotAvailability>> {
        let mut result = HashMap::new();
        if let Some(cards) = &self.a2a_cards {
            for chunk in ids.chunks(256) {
                result.extend(cards.availability_many(chunk).await?.into_iter().map(|mut state| {
                    state.ready=state.ready && self.select_a2a_route(&serde_json::json!({"supportedInterfaces":state.interfaces})).is_ok();
                    (state.bot_uuid.clone(),state)
                }));
            }
        }
        Ok(result)
    }
}
