#[test]
fn ws_handlers_use_hooks_without_metrics_context_in_dispatch_state() {
    let bot_dispatcher = [
        include_str!("../src/bot/dispatcher/mod.rs"),
        include_str!("../src/bot/dispatcher/connect.rs"),
        include_str!("../src/bot/dispatcher/error.rs"),
        include_str!("../src/bot/dispatcher/event.rs"),
        include_str!("../src/bot/dispatcher/response.rs"),
        include_str!("../src/bot/dispatcher/routing.rs"),
        include_str!("../src/bot/dispatcher/tasks.rs"),
        include_str!("../src/bot/dispatcher/trace.rs"),
    ]
    .concat();
    let web_dispatcher = include_str!("../src/web/dispatcher.rs");
    let bot_handler = include_str!("../src/bot/handler.rs");
    let web_handler = include_str!("../src/web/handler.rs");

    assert!(bot_handler.contains("metrics_hook"));
    assert!(web_handler.contains("metrics_hook"));
    assert!(web_dispatcher.contains("WebDispatchOutcome"));
    assert!(!web_handler.contains("is_client_connect_frame"));
    assert!(!bot_dispatcher.contains("metrics_hook"));
    assert!(!web_dispatcher.contains("metrics_hook"));
    assert!(!bot_dispatcher.contains("metrics::counter!"));
    assert!(!bot_handler.contains("metrics::counter!"));
    assert!(!web_dispatcher.contains("metrics::counter!"));
    assert!(!web_handler.contains("metrics::counter!"));
}

#[test]
fn ws_handlers_record_lifecycle_events_and_idle_timeout_reason() {
    let bot_handler = include_str!("../src/bot/handler.rs");
    let web_handler = include_str!("../src/web/handler.rs");

    for source in [bot_handler, web_handler] {
        assert!(source.contains(".accepted("));
        assert!(source.contains(".registered("));
        assert!(source.contains(".error("));
        assert!(source.contains(".closed("));
        assert!(source.contains("connected_at.elapsed()"));
    }

    assert!(web_handler.contains("close_reason = WsCloseReason::IdleTimeout"));
}

#[test]
fn ws_handlers_classify_reset_without_close_handshake_as_client_close() {
    // Regression: an abrupt peer TCP reset (no close handshake) is an
    // expected client disconnect on BOTH WS peers — it must not surface as
    // an ERROR-level "WebSocket error" nor inflate the ProtocolError
    // metric (the recurring external alarm-log source for this class).
    let bot_handler = include_str!("../src/bot/handler.rs");
    let web_handler = include_str!("../src/web/handler.rs");

    for source in [bot_handler, web_handler] {
        assert!(source.contains("is_connection_reset_without_closing_handshake"));
        assert!(source.contains("close_reason = WsCloseReason::ClientClose"));
        assert!(source.contains("WebSocket connection reset without close frame"));
    }

    // The handler keeps the ERROR path for every other transport error.
    assert!(web_handler.contains(r#""WebSocket error""#));
    assert!(web_handler.contains("WsErrorKind::ProtocolError"));
}
