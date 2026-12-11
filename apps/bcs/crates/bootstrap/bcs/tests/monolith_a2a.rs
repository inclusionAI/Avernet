//! An unextended production bootstrap must not dial standard A2A HTTP targets.
mod helpers;

#[tokio::test]
async fn public_monolith_leaves_standard_http_delivery_unconfigured() {
    use bcs_service_api::{
        BotDeliveryTarget,
        types::a2a_bot::{A2aBinding, A2aInterface, A2aUpdateMode},
    };
    let dir = tempfile::tempdir().unwrap();
    let mut config = helpers::create_test_config(&dir.path().to_path_buf());
    config.database.sqlite.path = dir.path().join("bcs.db").display().to_string();
    config.secret.provider = "env".into();
    let secret = "bcs-api-principal-signing-key";
    // This integration binary has a single test and starts the server after setting the secret.
    unsafe {
        std::env::set_var(
            "BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY",
            "local-a2a-test-signing-key",
        );
    }
    config.gateway_principal.signing_key_secret = Some(secret.into());
    config.group_session_ws.signing_key_secret = secret.into();
    config.session_files.backend.insert(
        "data_dir".into(),
        toml::Value::String(dir.path().join("files").display().to_string()),
    );
    let server = bcs::BcsServer::new_with_storage(config).await.unwrap();
    let (_, task, state) = server.run_on_random_port_with_state().await.unwrap();
    for binding in [A2aBinding::JsonRpc, A2aBinding::HttpJson] {
        let target = BotDeliveryTarget::A2a {
            bot_id: "bot".into(),
            provider_id: "provider".into(),
            provider_bot_ref: "agent".into(),
            interface: A2aInterface {
                url: "https://agent.example".into(),
                tenant: None,
                protocol_version: "1.0".into(),
                binding,
                update_mode: A2aUpdateMode::Stream,
            },
            credential_kind: bcs_service_api::types::a2a_auth::ANONYMOUS.into(),
            bearer: bcs_domain::RedactedToken::new(""),
            card_revision: 1,
            extensions: vec![],
        };
        assert!(
            !state.services.bot_delivery.is_available(&target).await,
            "standard HTTP delivery requires a host"
        );
        let error = state
            .services
            .bot_delivery
            .deliver(bcs_service_api::BotDeliveryCommand {
                target,
                run_id: "run".into(),
                frame: bcs_protocol::BcsFrame::Request(bcs_protocol::RequestFrame::new(
                    "attempt",
                    "chat.send",
                    None,
                )),
                delivery_kind: bcs_service_api::BotDeliveryKind::Send,
                provider_transport: Default::default(),
                provider_bypass_headers: vec![],
                a2a_test_user: None,
            })
            .await
            .unwrap_err();
        assert!(
            matches!(error, bcs_service_api::ServiceError::InvalidOperation { message, .. } if message == "A2A transport is not configured")
        );
    }
    task.abort();
}
