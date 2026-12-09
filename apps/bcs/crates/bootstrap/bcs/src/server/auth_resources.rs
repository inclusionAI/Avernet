//! Extracted verbatim from `server_infrastructure.rs`: authentication
//! resource construction owned by the bootstrap composition root — the
//! gateway-principal secret/verifier assembly, the auth-plugin-chain build,
//! and the explicit `[api.auth]` selection (V1 API auth plan, Task 12).
use super::*;

/// Gateway-principal auth material shared across the server bootstrap:
/// the secret access backing group-session tokens and the invite-token
/// secret. The V1 principal verifier comes ONLY from the explicit
/// `[api.auth]` chain; the legacy `[gateway_principal]` signing key is never
/// read for V1 (N4) — only the friend-auth-sync resigner keeps its own,
/// independent contract.
pub(super) struct GatewayPrincipalAuthResources {
    pub(super) group_session_secret_access: Arc<dyn SecretAccessPort>,
    pub(super) invite_token_secret: Vec<u8>,
}

pub(super) async fn build_gateway_principal_auth_resources(
    config: &BcsConfig,
) -> crate::Result<GatewayPrincipalAuthResources> {
    let group_session_secret_access = crate::http_adapter::build_secret_access(&config).await?;
    let invite_token_secret = resolve_invite_token_secret(&config);
    Ok(GatewayPrincipalAuthResources {
        group_session_secret_access,
        invite_token_secret,
    })
}

/// Auth-plugin-chain resources carried by `BcsServerState`.
pub(super) struct AuthChainResources {
    pub(super) auth_config: bcs_auth_api::AuthConfig,
    pub(super) user_identity_port: Option<Arc<dyn bcs_auth_api::UserIdentityPort>>,
    /// Strict session identity port over the SAME store as
    /// `user_identity_port`: session issuance/rotation/revocation for both
    /// HTTP login entries, and the seed handle for integration tests.
    pub(super) auth_session_identity: Option<Arc<dyn bcs_auth_api::session::AuthSessionIdentityPort>>,
    pub(super) auth_chain: Arc<bcs_auth_api::AuthPluginChain>,
}

pub(super) fn build_auth_chain_resources(
    config: &BcsConfig,
    infrastructure_plugins: &InfrastructurePlugins,
    extensions: &BcsServerExtensions,
    bot_registry: &Arc<dyn BotRegistryCoreService>,
) -> crate::Result<AuthChainResources> {
    let auth_config = crate::auth_wiring::resolve_auth_config(
        &config.auth,
        crate::config_loader::Environment::resolve().as_str(),
    );
    // One identity build over ONE store instance: the legacy display port
    // and the strict session port share the same in-memory map / DB rows,
    // so sessions installed through the strict port are visible to the
    // display readers.
    let identity_ports = match infrastructure_plugins.db() {
        Some(db) => crate::identity_wiring::db_identity_ports(
            infrastructure_plugins.db_kind(),
            db,
        ),
        None => crate::identity_wiring::memory_identity_ports(),
    };
    let user_identity_port = Some(identity_ports.user_identity.clone());
    let auth_session_identity = Some(identity_ports.auth_session_identity.clone());
    let auth_chain = Arc::new(
        crate::auth_wiring::try_build_auth_chain_with_factories(
            &auth_config,
            Arc::clone(bot_registry),
            Some(identity_ports.user_identity.clone()),
            Some(identity_ports.auth_session_identity.clone()),
            &extensions.auth_plugin_factories,
        )
        .map_err(crate::BcsError::InvalidConfig)?,
    );
    Ok(AuthChainResources {
        auth_config,
        user_identity_port,
        auth_session_identity,
        auth_chain,
    })
}

/// The complete authentication selection for one server startup: the legacy
/// plugin chain (native Human router falls back to it unchanged) plus the
/// V1 principal verifier that ends up as the ONE Stateful-wrapped Arc shared
/// by the main ApiState and the group-session connection-token router.
pub(super) struct AuthenticationSelection {
    pub(super) auth_config: bcs_auth_api::AuthConfig,
    pub(super) user_identity_port: Option<Arc<dyn bcs_auth_api::UserIdentityPort>>,
    pub(super) auth_session_identity:
        Option<Arc<dyn bcs_auth_api::session::AuthSessionIdentityPort>>,
    pub(super) auth_chain: Arc<bcs_auth_api::AuthPluginChain>,
    /// The final V1 principal verifier: the ordered composite assembled from
    /// the explicit `[api.auth]` chain (later Stateful-wrapped once).
    pub(super) principal_verifier: Arc<dyn PrincipalVerifier>,
    pub(super) origins: Option<bcs_api_http::TrustedBrowserOrigins>,
    /// The explicit-chain V1 auth facade for the login-family routes; absent
    /// when the chain enables no OAuth source (`None` keeps the `/user`
    /// projection and answers the login family with `auth_not_configured`).
    pub(super) explicit_api_auth: Option<crate::api_auth_wiring::ExplicitApiAuthFacade>,
}

impl AuthenticationSelection {
    /// Attach the composed per-actual-source CSRF origins (explicit
    /// cookie-source chains only) to the V1 state.
    pub(super) fn apply_origins(&self, state: bcs_api_http::ApiState) -> bcs_api_http::ApiState {
        match &self.origins {
            Some(origins) => state.with_trusted_browser_origins(origins.clone()),
            None => state,
        }
    }
}

/// Split the assembled explicit V1 chain into the pieces the server state and
/// routers consume: the final principal verifier (ONE Arc later wrapped by
/// the Stateful outer gate), the composed CSRF origins, and the OAuth
/// facade (`None` for an OAuth-less chain, which keeps the `/user`
/// projection).
pub(super) fn resolve_v1_selection(
    built: crate::api_auth_wiring::BuiltApiAuth,
) -> (
    Arc<dyn PrincipalVerifier>,
    Option<bcs_api_http::TrustedBrowserOrigins>,
    Option<crate::api_auth_wiring::ExplicitApiAuthFacade>,
) {
    let facade = match (&built.auth_service, &built.public_base_url) {
        (Some(auth_service), Some(public_base_url)) => {
            Some(crate::api_auth_wiring::ExplicitApiAuthFacade {
                auth_service: Arc::clone(auth_service),
                public_base_url: public_base_url.clone(),
            })
        }
        _ => None,
    };
    (built.verifier, built.origins, facade)
}

/// Select and assemble the whole V1 authentication surface in one pass:
/// the legacy auth chain resources, and the fully assembled explicit
/// `[api.auth]` chain. An absent section is startup-fatal (see
/// [`crate::api_auth_wiring::select_v1_authentication`]); there is no
/// compat verifier to fall back to.
pub(super) async fn build_authentication_selection(
    config: &BcsConfig,
    infrastructure_plugins: &InfrastructurePlugins,
    extensions: &BcsServerExtensions,
    bot_registry: &Arc<dyn BotRegistryCoreService>,
    group_session_secret_access: Arc<dyn SecretAccessPort>,
) -> crate::Result<AuthenticationSelection> {
    let auth_chain = build_auth_chain_resources(
        config,
        infrastructure_plugins,
        extensions,
        bot_registry,
    )?;
    let built = crate::api_auth_wiring::select_v1_authentication(
        config,
        auth_chain.auth_session_identity.clone(),
        group_session_secret_access,
    )
    .await?;
    let (principal_verifier, origins, explicit_api_auth) = resolve_v1_selection(built);
    Ok(AuthenticationSelection {
        auth_config: auth_chain.auth_config,
        user_identity_port: auth_chain.user_identity_port,
        auth_session_identity: auth_chain.auth_session_identity,
        auth_chain: auth_chain.auth_chain,
        principal_verifier,
        origins,
        explicit_api_auth,
    })
}

/// Sync wrapper over [`crate::api_auth_wiring::select_v1_authentication`]
/// for the in-memory server constructor paths, which run without a runtime
/// on the calling stack. An absent `[api.auth]` is rejected by the shared
/// required-auth check, exactly like the async path.
#[cfg(any(test, feature = "test-utils"))]
pub(super) fn select_v1_authentication_blocking(
    config: &BcsConfig,
    auth_session_identity: Option<Arc<dyn bcs_auth_api::session::AuthSessionIdentityPort>>,
    secret_access: Arc<dyn SecretAccessPort>,
) -> crate::Result<crate::api_auth_wiring::BuiltApiAuth> {
    crate::api_auth_wiring::required_api_auth(config)?;
    std::thread::scope(|scope| {
        scope
            .spawn(|| {
                tokio::runtime::Runtime::new()
                    .expect("temp runtime for api auth selection")
                    .block_on(crate::api_auth_wiring::select_v1_authentication(
                        config,
                        auth_session_identity,
                        secret_access,
                    ))
            })
            .join()
            .expect("api auth selection thread panicked")
    })
}
