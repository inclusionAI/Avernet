use std::sync::Arc;
use bcs_bridge_core::{AppState, config::ProviderConfig, engine::EngineRegistry, runtime::{dispatch, DownstreamRequest, RuntimeReply}};
use serde_json::json;

fn state() -> (tempfile::TempDir, Arc<AppState>) {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("config.toml");
    std::fs::write(&path, format!(r#"
provider_id = "bridge-1"
listen = "127.0.0.1:0"
bcs_to_provider_token = "test-only"
state_path = {:?}
[[bot]]
provider_bot_ref = "worker"
engine = "claude-code"
cwd = "/tmp"
"#, dir.path().join("state.sqlite3"))).unwrap();
    let state = Arc::new(AppState::new(ProviderConfig::load(&path).unwrap(), &EngineRegistry::builtin()).unwrap());
    (dir, state)
}

fn abort(id: &str, target: &str) -> DownstreamRequest {
    serde_json::from_value(json!({"id": id, "method": "chat.abort", "session_id": "session",
        "to_bot": {"provider_id": "bridge-1", "provider_bot_ref": "worker"}, "params": {"run_id": target}})).unwrap()
}

#[tokio::test]
async fn targeted_abort_never_cancels_a_newer_active_run() {
    let (_dir, state) = state();
    state.runs.begin("old", "old".into());
    state.runs.record_session("old", "worker", "session");
    state.runs.finish("old");
    let (new, _) = state.runs.begin("new", "new".into());
    state.runs.record_session("new", "worker", "session");
    state.sessions.try_start_run("worker", "session", "new").await.unwrap();
    let reply = dispatch(state.clone(), abort("abort-1", "old")).await.unwrap();
    assert!(matches!(reply, RuntimeReply::Json { status: 410, .. }));
    assert!(!new.abort.is_cancelled());
    let error = match dispatch(state.clone(), abort("abort-1", "new")).await {
        Err(error) => error,
        Ok(_) => panic!("target is part of the idempotency fingerprint"),
    };
    assert_eq!(error.code, "conflict");
    assert!(!new.abort.is_cancelled());
    assert!(matches!(dispatch(state, abort("abort-2", "new")).await.unwrap(), RuntimeReply::Json { status: 200, .. }));
    assert!(new.abort.is_cancelled());
}

#[tokio::test]
async fn targeted_abort_rejects_another_session_and_ignores_unknown_run() {
    let (_dir, state) = state();
    let (other, _) = state.runs.begin("other", "fp".into());
    state.runs.record_session("other", "worker", "different-session");
    let reply = dispatch(state.clone(), abort("abort-1", "other")).await;
    assert!(matches!(reply, Err(error) if error.code == "invalid_request"));
    assert!(!other.abort.is_cancelled());
    let reply = dispatch(state, abort("abort-2", "unknown")).await.unwrap();
    match reply {
        RuntimeReply::Json { status, body } => { assert_eq!(status, 200); assert_eq!(body["aborted"], false); }
        _ => panic!("abort must return an ordinary reply"),
    }
}

#[tokio::test]
async fn companion_shares_session_exclusion_and_history_but_scopes_decisions() {
    use bcs_protocol::stream::InteractionKind;
    use bcs_bridge_core::interaction::ResolveOutcome;

    let (_dir, original) = state();
    let extra = Arc::new(original.companion_runtime());
    assert!(Arc::ptr_eq(&extra.engine("worker").unwrap(), &original.engine("worker").unwrap()));
    assert!(extra.trace.is_none());
    assert_eq!(extra.config.state_path, original.config.state_path);
    original.sessions.try_start_run("worker", "session", "primary").await.unwrap();
    assert!(extra.sessions.try_start_run("worker", "session", "other").await.is_err());
    original.sessions.set_engine_session_id("worker", "session", "original").await.unwrap();
    original.sessions.finish_run("worker", "session", "primary").await;
    assert_eq!(extra.sessions.mapping("worker", "session").await.unwrap().engine_session_id.as_deref(), Some("original"));
    extra.sessions.try_start_run("worker", "session", "extra").await.unwrap();
    assert!(original.sessions.try_start_run("worker", "session", "primary").await.is_err());

    let (handle, _) = extra.runs.begin("extra", "fp".into());
    extra.runs.record_session("extra", "worker", "session");
    let (id, rx) = extra.interactions.register("extra", InteractionKind::Exec, "native".into());
    assert_eq!(original.interactions.resolve(&id, "a", json!(1)), ResolveOutcome::Unknown);
    assert_eq!(extra.interactions.resolve(&id, "a", json!(2)), ResolveOutcome::Delivered);
    assert_eq!(rx.await.unwrap(), json!(2));
    dispatch(original.clone(), abort("cancel", "extra")).await.unwrap();
    assert!(!handle.abort.is_cancelled());
    dispatch(extra.clone(), abort("cancel", "extra")).await.unwrap();
    assert!(handle.abort.is_cancelled());
    extra.shutdown_engines().await;
}

#[tokio::test]
async fn session_abort_never_uses_an_unrelated_local_run_with_the_same_id() {
    use bcs_protocol::stream::InteractionKind;
    let (_dir, original) = state();
    let extra = original.companion_runtime();
    let (local, _) = original.runs.begin("same", "local".into());
    original.runs.record_session("same", "worker", "different");
    original.sessions.try_start_run("worker", "different", "same").await.unwrap();
    let (other, _) = extra.runs.begin("same", "other".into());
    extra.runs.record_session("same", "worker", "session");
    extra.sessions.try_start_run("worker", "session", "same").await.unwrap();
    let (id, receiver) = original.interactions.register("same", InteractionKind::Exec, "native".into());

    let mut request = abort("untargeted", "same");
    request.params = None;
    let reply = dispatch(original.clone(), request).await.unwrap();
    assert!(matches!(reply, RuntimeReply::Json { body, .. } if body["aborted"] == false));
    assert!(!local.abort.is_cancelled() && !other.abort.is_cancelled());
    original.interactions.resolve(&id, "answer", json!({"decision":"allow-once"}));
    assert_eq!(receiver.await.unwrap()["decision"], "allow-once");
}
