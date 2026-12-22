use std::time::Duration;

use bcs_protocol::{BcsFrame, RequestFrame, ResponseFrame};
use bcs_service_api::{
    BotAbortDeliveryCommand, BotDeliveryCommand, BotDeliveryKind, BotDeliveryPort,
    BotDeliveryTarget, ServiceError,
};
use bcs_ws::bot::BotConnectionRegistry;
use tokio::sync::mpsc;

#[tokio::test]
async fn pinned_operations_never_cross_a_bot_reconnection() {
    let registry = BotConnectionRegistry::new();
    let target = BotDeliveryTarget::WebSocket { bot_id: "pinned-bot".into() };
    let (old_tx, mut old_rx) = mpsc::channel(2);
    registry.connect("pinned-bot".into(), old_tx).await;
    let old_id = registry.connection_identity(&target).await.unwrap();
    let (new_tx, mut new_rx) = mpsc::channel(2);
    registry.connect("pinned-bot".into(), new_tx).await;
    let new_id = registry.connection_identity(&target).await.unwrap();
    assert_ne!(old_id, new_id);
    let command = || BotDeliveryCommand {
        target: target.clone(), run_id: "run-pinned".into(),
        frame: BcsFrame::Request(RequestFrame::new("request-pinned", "chat.send", None)),
        delivery_kind: BotDeliveryKind::Send,
        provider_transport: Default::default(), provider_bypass_headers: Vec::new(),
    };
    assert!(!registry.deliver_on_connection(command(), &old_id).await.unwrap().delivered);
    let aborted = registry.abort_on_connection(BotAbortDeliveryCommand {
        target: target.clone(), command_id: "abort-pinned".into(), group_id: "g".into(),
        session_id: "original-session-key".into(), run_id: Some("run-pinned".into()),
        provider_bypass_headers: Vec::new(), timeout_ms: 100,
    }, &old_id).await;
    assert!(aborted.is_err());
    assert!(new_rx.try_recv().is_err());
    assert!(old_rx.try_recv().is_err());
    assert!(registry.deliver_on_connection(command(), &new_id).await.unwrap().delivered);
    assert!(new_rx.recv().await.unwrap().contains("request-pinned"));
}

#[tokio::test]
async fn bot_registry_delivers_frame_to_connected_bot() {
    let registry = BotConnectionRegistry::new();
    let (tx, mut rx) = mpsc::channel(1);
    registry.connect("bot-1".to_string(), tx).await;

    let frame = BcsFrame::Request(RequestFrame::new("run-1", "chat.send", None));
    let result = registry
        .deliver(BotDeliveryCommand {
            target: BotDeliveryTarget::WebSocket {
                bot_id: "bot-1".to_string(),
            },
            run_id: "run-1".to_string(),
            frame,
            delivery_kind: BotDeliveryKind::Send,
            provider_transport: Default::default(),
            provider_bypass_headers: Vec::new(),
        })
        .await
        .unwrap();

    assert!(result.delivered);
    let delivered = tokio::time::timeout(Duration::from_secs(1), rx.recv())
        .await
        .unwrap()
        .unwrap();
    assert!(delivered.contains("chat.send"));
}

#[tokio::test]
async fn bot_registry_returns_not_delivered_when_bot_disconnected() {
    let registry = BotConnectionRegistry::new();

    let frame = BcsFrame::Request(RequestFrame::new("run-1", "chat.send", None));
    let result = registry
        .deliver(BotDeliveryCommand {
            target: BotDeliveryTarget::WebSocket {
                bot_id: "missing-bot".to_string(),
            },
            run_id: "run-1".to_string(),
            frame,
            delivery_kind: BotDeliveryKind::Send,
            provider_transport: Default::default(),
            provider_bypass_headers: Vec::new(),
        })
        .await
        .unwrap();

    assert!(!result.delivered);
    assert_eq!(result.target_bot_id, "missing-bot");
}

#[tokio::test]
async fn bot_registry_sends_request_and_resolves_response() {
    let registry = std::sync::Arc::new(BotConnectionRegistry::new());
    let (tx, mut rx) = mpsc::channel(1);
    registry.connect("bot-1".to_string(), tx).await;

    let request_registry = registry.clone();
    let response_handle = tokio::spawn(async move {
        request_registry
            .send_request(
                "bot-1",
                "chat.history",
                serde_json::json!({"session_key": "group-1"}),
                1000,
            )
            .await
    });

    let delivered = tokio::time::timeout(Duration::from_secs(1), rx.recv())
        .await
        .unwrap()
        .unwrap();
    let frame: BcsFrame = serde_json::from_str(&delivered).unwrap();
    let request_id = match frame {
        BcsFrame::Request(req) => {
            assert_eq!(req.method, "chat.history");
            req.id
        }
        _ => panic!("expected request frame"),
    };

    let payload = serde_json::json!({"messages": []});
    registry
        .resolve_pending_request(&request_id, payload.clone())
        .await;

    let response = response_handle.await.unwrap().unwrap();
    assert_eq!(response, payload);
}

#[tokio::test]
async fn bot_registry_abort_waits_for_matching_response_and_validates_exact_run() {
    let registry = std::sync::Arc::new(BotConnectionRegistry::new());
    let (tx, mut rx) = mpsc::channel(1);
    registry.connect("bot-1".to_string(), tx).await;

    let abort_registry = registry.clone();
    let abort_handle = tokio::spawn(async move {
        abort_registry
            .abort(BotAbortDeliveryCommand {
                target: BotDeliveryTarget::WebSocket {
                    bot_id: "bot-1".to_string(),
                },
                command_id: "abort-command".to_string(),
                group_id: "group-1".to_string(),
                session_id: "session-1".to_string(),
                run_id: Some("plugin-run-1".to_string()),
                provider_bypass_headers: Vec::new(),
                timeout_ms: 1_000,
            })
            .await
    });

    let delivered = tokio::time::timeout(Duration::from_secs(1), rx.recv())
        .await
        .unwrap()
        .unwrap();
    let frame: BcsFrame = serde_json::from_str(&delivered).unwrap();
    match frame {
        BcsFrame::Request(request) => {
            assert_eq!(request.id, "abort-command");
            assert_eq!(request.method, "chat.abort");
            assert_eq!(request.params.as_ref().unwrap()["session_key"], "session-1");
            assert_eq!(request.params.as_ref().unwrap()["run_id"], "plugin-run-1");
        }
        _ => panic!("expected chat.abort RequestFrame"),
    }
    tokio::task::yield_now().await;
    assert!(
        !abort_handle.is_finished(),
        "mpsc write is not an abort acknowledgement"
    );

    assert!(
        registry
            .resolve_pending_abort_request(
                "abort-command",
                ResponseFrame::ok(
                    "abort-command",
                    serde_json::json!({
                        "aborted": true,
                        "aborted_run_ids": ["plugin-run-1"]
                    }),
                ),
            )
            .await
    );
    let result = abort_handle.await.unwrap().unwrap();
    assert_eq!(result.aborted_run_ids, ["plugin-run-1"]);
}

#[tokio::test]
async fn bot_registry_abort_maps_legacy_unknown_method_to_capability_error() {
    let registry = std::sync::Arc::new(BotConnectionRegistry::new());
    let (tx, mut rx) = mpsc::channel(1);
    registry.connect("legacy-bot".to_string(), tx).await;

    let abort_registry = registry.clone();
    let abort_handle = tokio::spawn(async move {
        abort_registry
            .abort(BotAbortDeliveryCommand {
                target: BotDeliveryTarget::WebSocket {
                    bot_id: "legacy-bot".to_string(),
                },
                command_id: "abort-legacy".to_string(),
                group_id: "group-1".to_string(),
                session_id: "session-1".to_string(),
                run_id: Some("plugin-run-1".to_string()),
                provider_bypass_headers: Vec::new(),
                timeout_ms: 1_000,
            })
            .await
    });

    let _ = tokio::time::timeout(Duration::from_secs(1), rx.recv())
        .await
        .expect("chat.abort request")
        .expect("bot channel");
    assert!(
        registry
            .resolve_pending_abort_request(
                "abort-legacy",
                ResponseFrame::error(
                    "abort-legacy",
                    "NOT_FOUND",
                    "Unknown method: chat.abort",
                ),
            )
            .await
    );

    let error = abort_handle.await.unwrap().unwrap_err();
    assert!(matches!(
        error,
        ServiceError::BotMethodUnsupported { bot_id, method }
            if bot_id == "legacy-bot" && method == "chat.abort"
    ));
}

#[tokio::test]
async fn kick_sends_event_and_closes_connection() {
    use bcs_service_api::{BotConnectionControlPort, KickReason};
    use serde_json::Value;
    use tokio::sync::mpsc;

    let registry = BotConnectionRegistry::new();
    let (tx, mut rx) = mpsc::channel::<String>(8);
    registry.connect("bot-x".to_string(), tx).await;
    assert!(registry.is_connected("bot-x").await);

    let kicked = registry
        .kick("bot-x", KickReason::DeliverySwitchedToProvider)
        .await;
    assert!(kicked, "kick should report that a connection was torn down");

    let frame = rx.recv().await.expect("kick frame must be sent");
    let parsed: Value = serde_json::from_str(&frame).expect("frame is JSON");
    assert_eq!(parsed["type"], "event");
    assert_eq!(parsed["event"], "bot.kicked");
    assert_eq!(parsed["payload"]["reason"], "delivery_switched_to_provider");

    assert!(rx.recv().await.is_none(), "channel should be closed");
    assert!(!registry.is_connected("bot-x").await);
}

#[tokio::test]
async fn kick_returns_false_when_bot_not_connected() {
    use bcs_service_api::{BotConnectionControlPort, KickReason};
    let registry = BotConnectionRegistry::new();
    let kicked = registry
        .kick("nobody", KickReason::DeliverySwitchedToProvider)
        .await;
    assert!(!kicked);
}

fn interaction_resolve_command(bot_id: &str, run_id: &str, interaction_id: &str) -> bcs_service_api::InteractionProviderCommand {
    bcs_service_api::InteractionProviderCommand {
        target: BotDeliveryTarget::WebSocket {
            bot_id: bot_id.to_string(),
        },
        provider_bypass_headers: Vec::new(),
        bcs_run_id: run_id.to_string(),
        provider_run_id: run_id.to_string(),
        bcs_session_id: "group-1:aaaaaaaa".to_string(),
        group_id: "group-1".to_string(),
        bot_id: bot_id.to_string(),
        interaction_id: interaction_id.to_string(),
        kind: bcs_service_api::InteractionKind::Exec,
        idempotency_key: format!("idem-{interaction_id}"),
        resolution: serde_json::json!({}),
    }
}

#[tokio::test]
async fn resolve_interaction_returns_ack_on_success_response() {
    use bcs_service_api::InteractionProviderPort;

    let registry = std::sync::Arc::new(BotConnectionRegistry::new());
    let (tx, mut rx) = mpsc::channel(8);
    registry.connect("bot-resolve-1".to_string(), tx).await;

    let responder_registry = registry.clone();
    let responder = tokio::spawn(async move {
        let sent = rx.recv().await.expect("frame sent to bot");
        let frame: serde_json::Value = serde_json::from_str(&sent).unwrap();
        assert_eq!(frame["method"], "interaction.resolve");
        assert_eq!(frame["params"]["bcsRunId"], "run-1");
        assert_eq!(frame["params"]["runId"], "run-1");
        assert_eq!(frame["params"]["interactionId"], "int-1");
        assert_eq!(frame["params"]["kind"], "exec");
        assert_eq!(frame["params"]["idempotencyKey"], "idem-int-1");
        let request_id = frame["id"].as_str().unwrap().to_string();
        responder_registry
            .resolve_pending_interaction_request(
                &request_id,
                ResponseFrame::ok(request_id.clone(), serde_json::Value::Null),
            )
            .await;
    });

    let command = {
        let mut command = interaction_resolve_command("bot-resolve-1", "run-1", "int-1");
        command.resolution = serde_json::json!({"approved": true});
        command
    };
    let ack = registry.resolve_interaction(command).await.unwrap();
    assert!(ack.ok);
    assert_eq!(ack.retryable, None);
    assert_eq!(ack.error, None);

    responder.await.unwrap();
}

#[tokio::test]
async fn resolve_interaction_fails_immediately_when_bot_not_connected() {
    use bcs_service_api::InteractionProviderPort;

    let registry = BotConnectionRegistry::new();

    let command = interaction_resolve_command("bot-never-connected", "run-disconnected", "int-disconnected");
    let error = registry
        .resolve_interaction(command)
        .await
        .expect_err("unconnected bot must fail immediately, without waiting for the transport timeout");
    assert!(matches!(error, ServiceError::BotNotConnected(_)));
}

#[tokio::test(start_paused = true)]
async fn resolve_interaction_times_out_when_bot_does_not_respond() {
    use bcs_service_api::InteractionProviderPort;

    let registry = BotConnectionRegistry::new();
    let (tx, _rx) = mpsc::channel(8);
    registry.connect("bot-resolve-timeout".to_string(), tx).await;

    // Bot is connected but never replies. `start_paused = true` runs the
    // test on a paused tokio clock: the 15s `tokio::time::timeout` inside
    // `resolve_interaction` is auto-advanced without real waiting.
    let command = interaction_resolve_command("bot-resolve-timeout", "run-timeout", "int-timeout");
    let error = registry
        .resolve_interaction(command)
        .await
        .expect_err("must time out when the bot never sends a ResponseFrame");
    assert!(matches!(error, ServiceError::InternalError(_)));
    assert!(error.to_string().contains("timed out"));
}

#[tokio::test]
async fn resolve_interaction_maps_unknown_method_to_non_retryable() {
    use bcs_service_api::InteractionProviderPort;

    let registry = std::sync::Arc::new(BotConnectionRegistry::new());
    let (tx, mut rx) = mpsc::channel(8);
    registry.connect("bot-resolve-unsupported".to_string(), tx).await;

    let responder_registry = registry.clone();
    let responder = tokio::spawn(async move {
        let sent = rx.recv().await.expect("frame sent to bot");
        let frame: serde_json::Value = serde_json::from_str(&sent).unwrap();
        let request_id = frame["id"].as_str().unwrap().to_string();
        responder_registry
            .resolve_pending_interaction_request(
                &request_id,
                ResponseFrame::error(
                    request_id.clone(),
                    "unknown_method",
                    "interaction.resolve is not supported",
                ),
            )
            .await;
    });

    let command = interaction_resolve_command("bot-resolve-unsupported", "run-unsupported", "int-unsupported");
    let ack = registry.resolve_interaction(command).await.unwrap();
    assert!(!ack.ok);
    assert_eq!(ack.retryable, Some(false));

    responder.await.unwrap();
}

#[tokio::test]
async fn resolve_interaction_maps_business_rejection_to_retryable() {
    use bcs_service_api::InteractionProviderPort;

    let registry = std::sync::Arc::new(BotConnectionRegistry::new());
    let (tx, mut rx) = mpsc::channel(8);
    registry.connect("bot-resolve-rejected".to_string(), tx).await;

    let responder_registry = registry.clone();
    let responder = tokio::spawn(async move {
        let sent = rx.recv().await.expect("frame sent to bot");
        let frame: serde_json::Value = serde_json::from_str(&sent).unwrap();
        let request_id = frame["id"].as_str().unwrap().to_string();
        responder_registry
            .resolve_pending_interaction_request(
                &request_id,
                ResponseFrame::error(
                    request_id.clone(),
                    "resolution_conflict",
                    "another resolution is already in flight",
                ),
            )
            .await;
    });

    let command = interaction_resolve_command("bot-resolve-rejected", "run-rejected", "int-rejected");
    let ack = registry.resolve_interaction(command).await.unwrap();
    assert!(!ack.ok);
    assert_eq!(ack.retryable, Some(true));

    responder.await.unwrap();
}

#[tokio::test]
async fn only_pinned_state_machine_dispatch_reports_proven_non_enqueue() {
    let registry = BotConnectionRegistry::new();
    let target = BotDeliveryTarget::WebSocket { bot_id: "pin".into() };
    let (tx, rx) = mpsc::channel(1);
    registry.connect("pin".into(), tx).await;
    let id = registry.connection_identity(&target).await.unwrap();
    let command = |group_type: &str| BotDeliveryCommand {
        target: target.clone(), run_id: "request".into(),
        frame: BcsFrame::Request(RequestFrame::new("request", "chat.send", Some(serde_json::json!({
            "session_context": {"group_type": group_type}
        })))),
        delivery_kind: BotDeliveryKind::TaskDispatch,
        provider_transport: Default::default(), provider_bypass_headers: Vec::new(),
    };
    drop(rx);
    for connection in [&id[..], "other"] {
        let result = registry.deliver_on_connection(command("state_machine"), connection).await.unwrap();
        assert!(!result.delivered);
        assert!(matches!(result.error, Some(ServiceError::DeliveryNotSent { retryable: true, .. })));
        let task = registry.deliver_on_connection(command("task"), connection).await.unwrap();
        assert!(matches!(task.error, Some(ServiceError::BotNotConnected(_))));
    }
    let unpinned = registry.deliver(command("state_machine")).await.unwrap();
    assert!(matches!(unpinned.error, Some(ServiceError::BotNotConnected(_))));
}

#[tokio::test]
async fn pinned_state_machine_send_distinguishes_non_enqueue_from_submission() {
    let registry = BotConnectionRegistry::new();
    let target = BotDeliveryTarget::WebSocket { bot_id: "creator".into() };
    let (old, mut old_rx) = mpsc::channel(1);
    registry.connect("creator".into(), old).await;
    let pinned = registry.connection_identity(&target).await.unwrap();
    let (current, mut current_rx) = mpsc::channel(1);
    registry.connect("creator".into(), current).await;
    let replacement = registry.connection_identity(&target).await.unwrap();
    let send = |sender: &str| BotDeliveryCommand {
        target: target.clone(), run_id: "notice".into(),
        frame: BcsFrame::Request(RequestFrame::new("attempt", "chat.send", Some(serde_json::json!({
            "channel": {"actor_id": sender, "actor_name": bcs_domain::BCS_STATE_MACHINE_MESSAGE_SENDER_NAME},
            "message": {"content": "[State Machine Run Result]"}
        })))),
        delivery_kind: BotDeliveryKind::Send,
        provider_transport: Default::default(), provider_bypass_headers: Vec::new(),
    };
    let notice = || send(bcs_domain::BCS_STATE_MACHINE_MESSAGE_SENDER);
    let stale = registry.deliver_on_connection(notice(), &pinned).await.unwrap();
    assert!(!stale.delivered);
    assert!(matches!(stale.error, Some(ServiceError::DeliveryNotSent { code: "state_machine_send_not_enqueued", retryable: true })));
    let ordinary = registry.deliver_on_connection(send("human"), &pinned).await.unwrap();
    assert!(matches!(ordinary.error, Some(ServiceError::BotNotConnected(_))));
    let mut forwarded = notice();
    let BcsFrame::Request(request) = &mut forwarded.frame else { unreachable!() };
    request.params.as_mut().unwrap()["channel"]["identity_forwarding"] = true.into();
    let forwarded = registry.deliver_on_connection(forwarded, &pinned).await.unwrap();
    assert!(matches!(forwarded.error, Some(ServiceError::BotNotConnected(_))));
    assert!(old_rx.try_recv().is_err() && current_rx.try_recv().is_err());
    assert!(registry.deliver_on_connection(notice(), &replacement).await.unwrap().delivered);
    assert!(current_rx.try_recv().unwrap().contains("attempt"));
    drop(current_rx);
    let closed = registry.deliver_on_connection(notice(), &replacement).await.unwrap();
    assert!(matches!(closed.error, Some(ServiceError::DeliveryNotSent { code: "state_machine_send_not_enqueued", retryable: true })));
    let direct = registry.deliver(notice()).await.unwrap();
    assert!(matches!(direct.error, Some(ServiceError::BotNotConnected(_))));
}
