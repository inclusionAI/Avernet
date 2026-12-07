use super::root::BcsConfig;

fn validate_http_base_url(value: &str, field_name: &str) -> Result<(), String> {
    let raw = value.trim();
    if raw.is_empty() {
        return Err(format!("{field_name} must not be blank"));
    }
    let url = url::Url::parse(raw)
        .map_err(|error| format!("{field_name} must be an absolute HTTP(S) URL: {error}"))?;
    if !matches!(url.scheme(), "http" | "https") || url.host_str().is_none() {
        return Err(format!(
            "{field_name} must be an absolute HTTP(S) URL"
        ));
    }
    if !url.username().is_empty() || url.password().is_some() {
        return Err(format!("{field_name} must not contain userinfo"));
    }
    if url.query().is_some() || url.fragment().is_some() {
        return Err(format!("{field_name} must not contain query or fragment"));
    }
    Ok(())
}

pub(super) fn validate_loaded_config(config: &BcsConfig) -> Result<(), Box<dyn std::error::Error>> {
    // Readiness is code-owned; other business flows retain legacy delivery.
    config.message_delivery.validate_ready_flows(&[bcs_config_api::message_delivery::DeliveryFlowKey::Group])?;
    if config.provider_chat_run_timeout_ms == 0 {
        return Err(Box::new(std::io::Error::new(
            std::io::ErrorKind::InvalidInput,
            "provider_chat_run_timeout_ms must be greater than zero",
        )));
    }
    config.eventing.validate().map_err(|e| {
        Box::new(std::io::Error::new(std::io::ErrorKind::InvalidInput, e))
            as Box<dyn std::error::Error>
    })?;
    config.gateway_principal.validate().map_err(|e| {
        Box::new(std::io::Error::new(std::io::ErrorKind::InvalidInput, e))
            as Box<dyn std::error::Error>
    })?;
    // Trusted-app authority scope: unknown actions,
    // wildcard strings, duplicate rule keys, and shape
    // errors abort startup (spec §3.1).
    config.bot_authority.validate().map_err(|e| {
        Box::new(std::io::Error::new(std::io::ErrorKind::InvalidInput, e))
            as Box<dyn std::error::Error>
    })?;
    config.group_session_ws.validate().map_err(|e| {
        Box::new(std::io::Error::new(std::io::ErrorKind::InvalidInput, e))
            as Box<dyn std::error::Error>
    })?;
    // Owner→caller relay is default-on with a single boolean opt-out, whose
    // strict table (`deny_unknown_fields`) is validated at parse time; the
    // shape has no cross-field policy left to check here.
    config.bot_ws_admission.validate().map_err(|e| {
        Box::new(std::io::Error::new(std::io::ErrorKind::InvalidInput, e))
            as Box<dyn std::error::Error>
    })?;
    config.telemetry.validate().map_err(|e| {
        Box::new(std::io::Error::new(std::io::ErrorKind::InvalidInput, e))
            as Box<dyn std::error::Error>
    })?;
    config.collaboration.fixed_loop_limits.validate().map_err(|e| {
        Box::new(std::io::Error::new(std::io::ErrorKind::InvalidInput, e))
            as Box<dyn std::error::Error>
    })?;
    if config.collaboration.nested_loop_execution_enabled
        && !config.collaboration.loop_execution_enabled
    {
        return Err(Box::new(std::io::Error::new(
            std::io::ErrorKind::InvalidInput,
            "collaboration.nested_loop_execution_enabled requires collaboration.loop_execution_enabled=true",
        )));
    }
    config.a2a_input.validate().map_err(crate::BcsError::InvalidConfig)?;
    if let Some(grpc)=&config.a2a_grpc { grpc.validate().map_err(crate::BcsError::InvalidConfig)?; }
    config.provider_http.validate().map_err(|e| {
        Box::new(std::io::Error::new(std::io::ErrorKind::InvalidInput, e))
            as Box<dyn std::error::Error>
    })?;
    if let Some(base_url) = config.friend_work_order_base_url.as_deref() {
        validate_http_base_url(base_url, "friend_work_order_base_url").map_err(|e| {
            Box::new(std::io::Error::new(std::io::ErrorKind::InvalidInput, e))
                as Box<dyn std::error::Error>
        })?;
    }
    config
        .openapi_v1
        .validated_public_collaboration_base_url()
        .map_err(|e| {
            Box::new(std::io::Error::new(std::io::ErrorKind::InvalidInput, e))
                as Box<dyn std::error::Error>
        })?;
    config.validate_metrics().map_err(|e| {
        Box::new(std::io::Error::new(std::io::ErrorKind::InvalidInput, e))
            as Box<dyn std::error::Error>
    })?;
    config.validate_api_keys().map_err(|e| {
        Box::new(std::io::Error::new(std::io::ErrorKind::InvalidInput, e))
            as Box<dyn std::error::Error>
    })?;
    if let Some(oauth) = config.auth.oauth.as_ref() {
        oauth.validate().map_err(|e| {
            Box::new(std::io::Error::new(std::io::ErrorKind::InvalidInput, e))
                as Box<dyn std::error::Error>
        })?;
    }
    // Common-layer [api.auth] chain-shape check (registry-independent). The
    // registry phase (source registration, plugin schema validation, public
    // format normalization) runs in the api.auth registry after the final
    // deep-merge and env expansion.
    if let Some(api_auth) = config.api.auth.as_ref() {
        api_auth.validate_chain_shape().map_err(|e| {
            Box::new(std::io::Error::new(std::io::ErrorKind::InvalidInput, e))
                as Box<dyn std::error::Error>
        })?;
    }
    Ok(())
}

pub(super) fn validate_loaded_config_for_environment(
    config: &BcsConfig,
    environment: crate::config_loader::Environment,
) -> Result<(), Box<dyn std::error::Error>> {
    validate_loaded_config(config)?;
    validate_group_publication_environment_policy(config, environment).map_err(|error| {
        Box::new(std::io::Error::new(
            std::io::ErrorKind::InvalidInput,
            error,
        ))
            as Box<dyn std::error::Error>
    })?;
    if let Some(test_user) = &config.a2a_test_user {
        if !matches!(environment, crate::config_loader::Environment::Pre) {
            return Err(crate::BcsError::InvalidConfig("a2a_test_user is pre-release only".into()).into());
        }
        test_user.validate().map_err(|message| crate::BcsError::InvalidConfig(message.into()))?;
        if config.provider_http.bypass_headers.iter().any(|name| name.trim().eq_ignore_ascii_case(&test_user.header_name)) {
            return Err(crate::BcsError::InvalidConfig("A2A test user header conflicts with Provider bypass configuration".into()).into());
        }
        if !bcs_service_api::types::a2a_bot::http_interface_address_allowed(&test_user.interface_url) {
            return Err(crate::BcsError::InvalidConfig("invalid a2a_test_user HTTP(S) interface URL".into()).into());
        }
    }
    validate_eventing_environment_policy(config, environment).map_err(|error| {
        Box::new(std::io::Error::new(std::io::ErrorKind::InvalidInput, error))
            as Box<dyn std::error::Error>
    })
}

/// Validate the trusted group A2A publication addresses per deployment
/// profile (group A2A publication spec §4). Local/development keeps the
/// lexical URL shape but may serve loopback `http` (the explicit test
/// profile); pre/prod/gray additionally require an external `https` base
/// with no userinfo, query or fragment and no loopback or intranet IP
/// host, plus an `https` documentation URL.
pub(super) fn validate_group_publication_environment_policy(
    config: &BcsConfig,
    environment: crate::config_loader::Environment,
) -> Result<(), String> {
    let publication = &config.group_publication;
    if !publication.enabled {
        return Ok(());
    }
    let production = matches!(
        environment,
        crate::config_loader::Environment::Pre
            | crate::config_loader::Environment::Prod
            | crate::config_loader::Environment::Gray
    );
    let base = publication
        .public_base_url
        .as_deref()
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .ok_or_else(|| {
            "group_publication.public_base_url is required when the entry is enabled".to_string()
        })?;
    let base_url = url::Url::parse(base)
        .map_err(|error| format!("group_publication.public_base_url must be an absolute http(s) URL: {error}"))?;
    if !matches!(base_url.scheme(), "http" | "https") || base_url.host_str().is_none() {
        return Err(
            "group_publication.public_base_url must be an absolute http(s) URL".to_string(),
        );
    }
    if !base_url.username().is_empty() || base_url.password().is_some() {
        return Err(
            "group_publication.public_base_url must not contain userinfo".to_string(),
        );
    }
    if base_url.query().is_some() || base_url.fragment().is_some() {
        return Err(
            "group_publication.public_base_url must not contain query or fragment".to_string(),
        );
    }
    if base_url.scheme() == "http" {
        let loopback = match base_url.host() {
            Some(url::Host::Domain(host)) => host.eq_ignore_ascii_case("localhost"),
            Some(url::Host::Ipv4(ip)) => ip.is_loopback(),
            Some(url::Host::Ipv6(ip)) => ip.is_loopback(),
            None => false,
        };
        if production || !loopback {
            return Err(
                "group_publication.public_base_url must be https except for loopback in local/development"
                    .to_string(),
            );
        }
    }
    if production {
        // Host-literal policy check only (DNS is resolved per outbound
        // attempt, never at startup): rejects loopback and intranet IP
        // bases and `localhost` names through the shared outbound guard.
        bcs_route_security::OutboundUrlGuard::strict()
            .validate_configured_http_url(base)
            .map_err(|_| {
                "group_publication.public_base_url must be an external address outside local/development"
                    .to_string()
            })?;
    }
    let documentation_url = publication
        .documentation_url
        .as_deref()
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .ok_or_else(|| {
            "group_publication.documentation_url is required when the entry is enabled".to_string()
        })?;
    validate_http_base_url(documentation_url, "group_publication.documentation_url")?;
    let documentation_url = url::Url::parse(documentation_url).map_err(|error| {
        format!("group_publication.documentation_url must be an absolute URL: {error}")
    })?;
    if production && documentation_url.scheme() != "https" {
        return Err(
            "group_publication.documentation_url must be https outside local/development"
                .to_string(),
        );
    }
    Ok(())
}

pub(super) fn validate_eventing_environment_policy(
    config: &BcsConfig,
    environment: crate::config_loader::Environment,
) -> Result<(), String> {
    if !config.eventing.enabled
        || !matches!(
            environment,
            crate::config_loader::Environment::Pre
                | crate::config_loader::Environment::Prod
                | crate::config_loader::Environment::Gray
        )
    {
        return Ok(());
    }
    if config.eventing.webhook.allow_http_loopback {
        return Err(
            "eventing.webhook.allow_http_loopback must be false outside local/development"
                .to_string(),
        );
    }
    Ok(())
}
