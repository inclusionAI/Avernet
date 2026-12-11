use super::*;

pub(super) enum RoutePurpose<'a> {
    Chat(Option<bcs_service_api::A2aGrayScene>),
    TestUser(&'a bcs_service_api::a2a_test_user::A2aTestUserConfig),
    Abort(&'a bcs_service_api::BotRunTransportOwner),
    Distributed,
}

pub(super) fn test_user_denied() -> ServiceError {
    ServiceError::Forbidden("A2A test user destination is outside its configured scope".into())
}

impl BotCore {
    pub(super) async fn resolve_delivery_target_impl(&self, bot_id: &str, purpose: RoutePurpose<'_>) -> ServiceResult<BotDeliveryTarget> {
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
            if matches!(purpose, RoutePurpose::TestUser(_)) { return Err(test_user_denied()); }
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

        let test_user = match &purpose {
            RoutePurpose::TestUser(config) if config.provider_id == binding.provider_id => Some(*config),
            RoutePurpose::TestUser(_) => return Err(test_user_denied()),
            _ => None,
        };
        let sdk_invoker = match (&purpose, &self.sdk_routing) {
            (RoutePurpose::TestUser(_), Some((_, invoker))) => Some(invoker),
            (RoutePurpose::Chat(Some(scene)), Some((policy, invoker))) if policy.matches_scene(*scene, bot_id).await => Some(invoker),
            (RoutePurpose::Abort(bcs_service_api::BotRunTransportOwner::A2a { .. }), Some((_, invoker))) => Some(invoker),
            _ => None,
        };
        let distributed = matches!(purpose, RoutePurpose::Distributed);
        let card = match &self.a2a_cards {
            Some(cards) if distributed || sdk_invoker.is_some() => cards.get(bot_id).await?,
            _ => None,
        };
        if let Some(card) = &card {
            if card.provider_id != binding.provider_id || card.provider_bot_ref != binding.provider_bot_ref {
                return Err(ServiceError::InvalidOperation {
                    message: "A2A configuration unavailable or binding changed".into(), request_id: None });
            }
        }
        let credential_kind = bcs_service_api::types::a2a_auth::PROVIDER_BEARER;
        let credentials = self.provider_credentials.as_ref().ok_or_else(|| {
            ServiceError::InternalError("provider credential repo not configured".to_string())
        })?;
        let credential = credentials.get_credential_by_kind(&provider.provider_id, credential_kind).await?;
        if let Some(record) = card {
            let sdk_target = if let Some(config) = test_user {
                use bcs_service_api::types::a2a_bot::{select_a2a_interface, A2aBinding, A2aUpdateMode};
                let interface = select_a2a_interface(&record.agent_card, |binding, url| {
                    binding == A2aBinding::JsonRpc && url == config.interface_url
                        && self.a2a_url_guard.validate_configured_http_url(url).is_ok()
                }).map_err(|_| test_user_denied())?;
                if interface.update_mode != A2aUpdateMode::Stream { return Err(test_user_denied()); }
                let target = sdk_invoker.ok_or_else(test_user_denied)?
                    .prepare_test_target(&record.agent_card.to_string(), &config.interface_url)
                    .map_err(|_| test_user_denied())?;
                if target.selected_url != config.interface_url || target.protocol_binding != "JSONRPC" {
                    return Err(test_user_denied());
                }
                Some(target)
            } else {
                sdk_invoker.and_then(|invoker| invoker.prepare_target(&record.agent_card.to_string()).ok())
            };
            if distributed || sdk_target.is_some() {
                let ready = credential.as_ref().is_some_and(|c| !c.disabled && !c.secret_value.trim().is_empty());
                let auth = bcs_service_api::types::a2a_auth::select_authentication(&record.agent_card, true, ready)
                    .map_err(|reason| ServiceError::InvalidOperation { message: reason.into(), request_id: None })?;
                if test_user.is_some() && auth != bcs_service_api::types::a2a_auth::A2aAuthentication::Anonymous {
                    return Err(test_user_denied());
                }
                let bearer = match auth {
                    bcs_service_api::types::a2a_auth::A2aAuthentication::Anonymous => RedactedToken::new(""),
                    bcs_service_api::types::a2a_auth::A2aAuthentication::ProviderBearer => RedactedToken::new(
                        credential.ok_or_else(|| ServiceError::InternalError("validated credential disappeared".into()))?.secret_value
                    ),
                };
                if let Some(target) = sdk_target {
                    return Ok(BotDeliveryTarget::A2aSdk {
                        bot_id: bot.bot_uuid, provider_id: binding.provider_id, provider_bot_ref: binding.provider_bot_ref,
                        card_revision: record.revision, bearer, target,
                    });
                }
                let extensions = record.agent_card.pointer("/capabilities/extensions").and_then(serde_json::Value::as_array)
                    .into_iter().flatten().map(|value| serde_json::from_value(value.clone())).collect::<Result<Vec<_>, _>>()?;
                return Ok(BotDeliveryTarget::A2a {
                    bot_id: bot.bot_uuid, provider_id: binding.provider_id, provider_bot_ref: binding.provider_bot_ref,
                    interface: self.select_a2a_route(&record.agent_card)?, credential_kind: auth.credential_kind().into(),
                    bearer, card_revision: record.revision, extensions,
                });
            }
        }
        if test_user.is_some() { return Err(test_user_denied()); }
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
            let Some(provider) = providers.get(&binding.provider_id) else {
                continue;
            };
            if provider.disabled {
                continue;
            }
            let Ok(downlink) = parse_downlink_config(&provider.config) else {
                continue;
            };
            if !downlink.enabled { continue; }
            let credential = credentials.get(&binding.provider_id).filter(|credential| !credential.disabled);
            let webhook_ready = credential.is_some() && binding.webhook_url.as_ref().or(downlink.webhook_url.as_ref()).is_some();
            let sdk_ready = a2a.get(&binding.bot_uuid).is_some_and(|card| {
                card.ready && card.provider_id == binding.provider_id && card.provider_bot_ref == binding.provider_bot_ref
                    && bcs_service_api::types::a2a_auth::select_authentication(&card.authentication, true,
                        credential.is_some_and(|c| !c.secret_value.trim().is_empty())).is_ok()
            });
            if !webhook_ready && !sdk_ready { continue; }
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
            let Some(provider) = providers.get(&binding.provider_id) else {
                continue;
            };
            if provider.disabled {
                continue;
            }
            let Ok(downlink) = parse_downlink_config(&provider.config) else {
                continue;
            };
            if !downlink.enabled { continue; }
            let credential = credentials.get(&binding.provider_id).filter(|credential| !credential.disabled);
            let webhook_ready = credential.is_some() && binding.webhook_url.as_ref().or(downlink.webhook_url.as_ref()).is_some();
            let sdk_ready = a2a.get(&binding.bot_uuid).is_some_and(|card| {
                card.ready && card.provider_id == binding.provider_id && card.provider_bot_ref == binding.provider_bot_ref
                    && bcs_service_api::types::a2a_auth::select_authentication(&card.authentication, true,
                        credential.is_some_and(|c| !c.secret_value.trim().is_empty())).is_ok()
            });
            if !webhook_ready && !sdk_ready { continue; }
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
        let (Some(cards), Some((policy, invoker))) = (&self.a2a_cards, &self.sdk_routing) else { return Ok(result); };
        use bcs_service_api::A2aGrayScene::{DirectA2a, Group};
        if [DirectA2a, Group].iter().all(|scene| policy.scene_mode(*scene) == bcs_config_api::CliChatA2aGrayMode::Disable) {
            return Ok(result);
        }
        for chunk in ids.chunks(256) {
            for card in cards.availability_many(chunk).await? {
                if invoker.supports_chat_interfaces(&card.interfaces)
                    && (policy.matches_scene(DirectA2a, &card.bot_uuid).await || policy.matches_scene(Group, &card.bot_uuid).await) {
                    result.insert(card.bot_uuid.clone(), card);
                }
            }
        }
        Ok(result)
    }
}
