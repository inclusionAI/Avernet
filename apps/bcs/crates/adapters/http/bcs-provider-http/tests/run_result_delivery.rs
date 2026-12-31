use std::{io, sync::Arc, time::Duration};

use axum::{Json, Router, body::Body, extract::State, http::header, routing::post};
use bcs_domain::{BotDeliveryTarget, RedactedToken};
use bcs_protocol::{
    BcsFrame, BotDeliveryKind, GroupContextInput, GroupContextParticipant, ProviderWebhookRequest,
    build_chat_send_frame,
};
use bcs_provider_http::HttpProviderTransport;
use bcs_service_api::{BCS_SYSTEM_MESSAGE, BotDeliveryCommand, BotDeliveryPort, ServiceError};
use futures::{StreamExt, stream};
use tokio::{net::TcpListener, sync::Mutex, time::timeout};

#[derive(Default)]
struct Provider {
    requests: Vec<ProviderWebhookRequest>,
    interrupted: usize,
}

async fn interrupt_ack(
    State(provider): State<Arc<Mutex<Provider>>>,
    Json(request): Json<ProviderWebhookRequest>,
) -> impl axum::response::IntoResponse {
    provider.lock().await.requests.push(request);
    // Send valid JSON, then break the chunked response before its final chunk.
    let chunks = stream::once(async { Ok(r#"{"ok":true}"#) }).chain(stream::once(async move {
        tokio::task::yield_now().await;
        provider.lock().await.interrupted += 1;
        Err(io::Error::from(io::ErrorKind::ConnectionReset))
    }));
    (
        [(header::CONTENT_TYPE, "application/json")],
        Body::from_stream(chunks),
    )
}

#[tokio::test]
async fn lost_run_result_ack_stays_ambiguous_without_repost() -> Result<(), Box<dyn std::error::Error>> {
    // The Provider sees the wire envelope, independent of the storage contract.
    let text = format!("[State Machine Run Result]\n{}", serde_json::json!({
        "schema_version": 1, "run_id": "workflow-run", "workflow_name": "vote",
        "status": "failed", "failed_node_id": "tally", "attempt": 1,
        "reason_category": "node_failed", "completed_node_ids": ["vote"],
    }));
    let group = GroupContextInput {
        session_id: "group".into(),
        bcs_session_id: Some("group:game".into()),
        driver_bot: "creator".into(),
        originator: "creator".into(),
        participants: vec![GroupContextParticipant {
            id: "creator".into(),
            name: None,
            role: None,
            is_bot: true,
        }],
    };
    let mut frame = build_chat_send_frame(
        "delivery-run", "group", &group, &text, "system", BCS_SYSTEM_MESSAGE, &[], "creator",
        &[], &None, &None, false, 3, None, None, group.bcs_session_id.as_deref(),
    );
    // The scheduler replaces only the frame id at send-start.
    let BcsFrame::Request(request) = &mut frame else {
        return Err("expected chat.send".into());
    };
    request.id = "attempt-1".into();

    for version in ["1.0", "2.0"] {
        let provider = Arc::new(Mutex::new(Provider::default()));
        let app = Router::new()
            .route("/webhook", post(interrupt_ack))
            .with_state(provider.clone());
        let listener = TcpListener::bind("127.0.0.1:0").await?;
        let webhook_url = format!("http://{}/webhook", listener.local_addr()?);
        let server = tokio::spawn(async move { axum::serve(listener, app).await });
        let transport = HttpProviderTransport::allowing_private_networks_for_tests();
        let delivery = transport.deliver(BotDeliveryCommand {
            target: BotDeliveryTarget::HttpProvider {
                bot_id: "creator".into(),
                provider_id: "provider".into(),
                provider_bot_ref: "creator-ref".into(),
                webhook_url,
                bcs_to_provider_token: RedactedToken::new("test-only"),
                protocol_version: version.into(),
            },
            run_id: "delivery-run".into(),
            frame: frame.clone(),
            delivery_kind: BotDeliveryKind::Send,
            provider_transport: Default::default(),
            provider_bypass_headers: vec![],
        });
        let result = timeout(Duration::from_secs(5), delivery).await?;
        server.abort();

        let provider = provider.lock().await;
        assert_eq!(provider.requests.len(), 1, "Provider {version} POST count");
        assert_eq!(provider.interrupted, 1, "Provider {version} ACK interruption");
        let request = &provider.requests[0];
        assert_eq!(request.method, "chat.send");
        assert_eq!(request.id, "delivery-run");
        assert_eq!(request.session_id, "group:game");
        assert_eq!(request.to_bot.provider_bot_ref, "creator-ref");
        let message = request.message.as_ref().ok_or("missing RunResult message")?;
        assert!(message["content"][0]["text"]
            .as_str()
            .is_some_and(|s| s.ends_with(&text)));
        assert!(
            matches!(result, Err(ServiceError::InternalError(_))),
            "Provider {version}: {result:?}"
        );
    }
    Ok(())
}
