//! The real driver against a deterministic native SDK protocol peer.
use std::sync::Arc;
use bcs_bridge_core::engine::{claude_code::{ClaudeCode, ClaudeCodeFactory}, Engine, EngineFactory, SessionObserver, TurnRequest};
use tokio_util::sync::CancellationToken;

struct Observer;
#[async_trait::async_trait]
impl SessionObserver for Observer {
    async fn established(&self, _: &str) -> Result<(), String> { Ok(()) }
}

async fn run_case(case: &str, mode: &str) -> Result<bcs_bridge_core::engine::TurnOutcome, String> {
    run_case_traced(case, Some(mode), None).await
}
async fn run_case_traced(case: &str, mode: Option<&str>, trace: Option<bcs_bridge_core::engine::trace::TraceContext>) -> Result<bcs_bridge_core::engine::TurnOutcome, String> {
    run_case_with_init(case, mode, trace, None).await
}
async fn run_case_with_init(case: &str, mode: Option<&str>, trace: Option<bcs_bridge_core::engine::trace::TraceContext>, init: Option<serde_json::Value>) -> Result<bcs_bridge_core::engine::TurnOutcome, String> {
    let script = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/mock_cc_hook_idle.py");
    let mut args = vec![script.into(), case.into()];
    if let Some(init) = init { args.extend(["--init-fields".into(), init.to_string()]); }
    let factory = ClaudeCodeFactory::custom("fixture", "python3", args);
    let mut options = toml::Table::new();
    if let Some(mode) = mode { options.insert("completion_mode".into(), mode.into()); }
    let engine = factory.build("python3".into(), &options)?;
    run_engine_case(case, engine, trace, Vec::new()).await
}
async fn run_engine_case(case: &str, engine: Arc<dyn Engine>, trace: Option<bcs_bridge_core::engine::trace::TraceContext>, env: Vec<(String, String)>) -> Result<bcs_bridge_core::engine::TurnOutcome, String> {
    let cwd = tempfile::tempdir().unwrap();
    let mut req = TurnRequest::new("run-completion", "test", cwd.path(), Arc::new(Observer));
    req.trace = trace;
    req.env = env;
    req.idle_timeout = Some(std::time::Duration::from_secs(2));
    let (tx, mut rx) = tokio::sync::mpsc::channel(32);
    let drain = tokio::spawn(async move { while rx.recv().await.is_some() {} });
    let abort = CancellationToken::new();
    if case == "nonreading_callback" {
        let token = abort.clone();
        tokio::spawn(async move { tokio::time::sleep(std::time::Duration::from_millis(200)).await; token.cancel(); });
    }
    let result = tokio::time::timeout(std::time::Duration::from_secs(5),
        engine.run_turn(req, tx, abort)).await
        .expect("driver must not hang").map_err(|e| e.to_string());
    drain.await.unwrap();
    result
}

#[tokio::test]
async fn omitted_completion_mode_uses_hook_idle() {
    let result = run_case_traced("midturn", None, None).await.unwrap();
    assert_eq!(result.final_text.as_deref(), Some("DONE"));
}

#[tokio::test]
async fn native_versions_at_or_above_minimum_accept_correct_completion() {
    for version in ["2.1.199", "2.1.200", "2.1.248", "2.1.258", "2.1.1000", "2.2.0", "2.10.0", "3.0.0", "10.0.0", "2.1.199+build.1", "2.1.200-rc.1"] {
        for mode in [None, Some("hook_idle")] {
            let result = run_case_with_init("basic", mode, None,
                Some(serde_json::json!({"claude_code_version": version}))).await.expect(version);
            assert_eq!(result.final_text.as_deref(), Some("DONE"), "{version} {mode:?}");
        }
    }
}

#[tokio::test]
async fn older_or_invalid_native_versions_are_rejected() {
    let mut inputs: Vec<serde_json::Value> = ["0.0.0", "1.99.999", "2.0.9999", "2.1.9", "2.1.198", "2.1.199-rc.1", "", "unknown", "2.1", "2.1.199.1", "v2.1.258", "2.01.258", " 2.1.258", "18446744073709551616.1.199"]
        .into_iter().map(|version| serde_json::json!({"claude_code_version": version})).collect();
    inputs.extend([
        serde_json::json!({}), serde_json::json!({"claude_code_version": null}),
        serde_json::json!({"claude_code_version": 258}), serde_json::json!({"claude_code_version": true}),
        serde_json::json!({"claude_code_version": [2, 1, 258]}),
    ]);
    for init in inputs {
        for mode in [None, Some("hook_idle")] {
            let error = run_case_with_init("basic", mode, None, Some(init.clone())).await.expect_err("must reject native version");
            assert_eq!(error, "engine protocol error: version_too_low", "{init} {mode:?}");
        }
    }
}

#[tokio::test]
async fn newer_native_versions_preserve_completion_order() {
    for case in ["alive", "queued", "blocked", "midturn"] {
        let result = run_case_with_init(case, None, None,
            Some(serde_json::json!({"claude_code_version": "2.1.258"}))).await.expect(case);
        assert_eq!(result.final_text.as_deref(), Some("DONE"), "{case}");
    }
}

#[tokio::test]
async fn newer_native_versions_do_not_bypass_evidence_checks() {
    for (case, expected) in [
        ("missing_hook", "completion_evidence_unavailable"),
        ("missing_tasks", "completion_evidence_unavailable"),
        ("wrong_session", "completion_evidence_conflict"),
        ("duplicate_result", "completion_evidence_conflict"),
        ("unknown_task", "completion_capability_unavailable"),
        ("scheduled", "completion_capability_unavailable"),
        ("no_idle", "completion_evidence_unavailable"),
    ] {
        let error = run_case_with_init(case, None, None,
            Some(serde_json::json!({"claude_code_version": "2.1.258"}))).await.expect_err(case);
        assert_eq!(error, format!("engine protocol error: {expected}"), "{case}");
    }
}

#[tokio::test]
async fn init_failures_are_classified_by_cause() {
    // A launcher with a missing engine build writes installer progress: not
    // JSON at all, and no reason to wait for the handshake deadline.
    let error = run_case("init_non_json", "hook_idle").await.expect_err("non-JSON stdout");
    assert!(error.starts_with("engine protocol error: non_json_stdout: "), "{error}");
    // The offending first line is carried, bounded, for diagnosis.
    assert!(error.contains("Downloading engine build 2.1.199"), "{error}");
    assert!(error.len() < 1024, "diagnostic excerpt is unbounded: {error}");
    // A peer that answers with an error response is a rejection, not a timeout.
    let error = run_case("observe_init_failure", "hook_idle").await.expect_err("init rejected");
    assert!(error.starts_with("engine protocol error: init_rejected: "), "{error}");
    // An older native build is its own class: the peer speaks the protocol.
    let error = run_case_with_init("basic", Some("hook_idle"), None,
        Some(serde_json::json!({"claude_code_version": "2.1.198"}))).await.expect_err("old version");
    assert_eq!(error, "engine protocol error: version_too_low", "{error}");
    // And a peer that never answers times out under its own code.
    let error = run_case("observe_init_timeout", "hook_idle").await.expect_err("init timeout");
    assert!(error.starts_with("engine protocol error: timeout: "), "{error}");
}

#[tokio::test]
async fn long_stdout_excerpts_are_cut_visibly() {
    // A banner longer than the diagnostic bound is cut on a char boundary, and
    // the error says how much was dropped.
    let error = run_case("init_non_json_long", "hook_idle").await.expect_err("long banner");
    assert!(error.starts_with("engine protocol error: non_json_stdout: "), "{error}");
    assert!(error.contains("…(+"), "the excerpt must report what it cut: {error}");
    assert!(error.len() < 1024, "diagnostic excerpt is unbounded: {error}");
}

#[tokio::test]
async fn stdout_excerpts_never_carry_tokens() {
    // A banner that echoes an env credential must not reach the error text.
    let error = run_case_with_init("init_non_json_token", Some("hook_idle"), None, None)
        .await.expect_err("token banner");
    assert!(error.starts_with("engine protocol error: non_json_stdout: "), "{error}");
    assert!(!error.contains("sk-ant-secret-value-that-must-not-leak"), "credential leaked: {error}");
    assert!(error.contains("<redacted>"), "token was not masked: {error}");
}

#[tokio::test]
async fn default_mode_native_auth_failure_does_not_wait_for_completion_hooks() {
    let error = run_case_traced("authentication_error", None, None).await
        .expect_err("native authentication failure must terminate without Stop/idle");
    assert_eq!(error,
        "engine exited: upstream authentication_error (HTTP 401): model provider authentication failed; check credentials");
}

#[tokio::test]
async fn direct_constructor_uses_hook_idle() {
    let script = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/mock_cc_hook_idle.py");
    let engine = Arc::new(ClaudeCode::new("python3".into(), vec![script.into(), "alive".into()]));
    let result = run_engine_case("alive", engine, None, Vec::new()).await.unwrap();
    assert_eq!(result.final_text.as_deref(), Some("DONE"));
}

#[tokio::test]
async fn default_mode_never_falls_back_to_legacy() {
    for (case, expected) in [("missing_hook", "completion_evidence_unavailable"),
        ("unknown_version", "version_too_low"),
        ("observe_init_failure", "init_rejected")] {
        let error = run_case_traced(case, None, None).await.expect_err(case);
        assert!(error.contains(expected), "{case}: {error}");
    }
}

#[tokio::test]
async fn explicit_legacy_skips_hook_initialization() {
    assert_eq!(run_case("legacy", "legacy").await.unwrap().final_text.as_deref(), Some("DONE"));
}

#[tokio::test]
async fn completed_agents_without_delivery_frames_finalize() {
    let result = run_case("midturn", "hook_idle").await.expect("completed work must finalize");
    assert_eq!(result.final_text.as_deref(), Some("DONE"));
}

#[tokio::test]
async fn idle_with_live_background_waits_for_a_fresh_empty_stop() {
    let result = run_case("alive", "hook_idle").await.unwrap();
    assert_eq!(result.final_text.as_deref(), Some("DONE"));
}

#[tokio::test]
async fn queued_notification_discards_the_intermediate_result() {
    let result = run_case("queued", "hook_idle").await.unwrap();
    assert_eq!(result.final_text.as_deref(), Some("DONE"));
}

#[tokio::test]
async fn blocked_stop_requires_a_new_snapshot_after_continuation() {
    let result = run_case("blocked", "hook_idle").await.unwrap();
    assert_eq!(result.final_text.as_deref(), Some("DONE"));
}

#[tokio::test]
async fn unavailable_or_conflicting_evidence_never_returns_success() {
    for case in ["missing_hook", "missing_tasks", "wrong_session", "wrong_callback", "late_task", "unknown_version", "duplicate_hook", "no_idle", "null_tasks", "unknown_task", "scheduled", "too_many_tasks", "old_idle", "late_hook", "duplicate_result", "unbounded_line", "replayed_idle"] {
        let error = run_case(case, "hook_idle").await.expect_err(case);
        assert!(error.contains("completion_evidence_")
            || error.contains("completion_capability_")
            || error.contains("init_rejected")
            || error.contains("non_json_stdout")
            || error.contains("version_too_low")
            || error.contains("timeout"), "{case}: {error}");
        assert!(!error.contains("PRIVATE"), "untrusted hook content leaked: {error}");
    }
}

#[tokio::test]
async fn empty_final_text_is_still_a_success() {
    assert_eq!(run_case("empty", "hook_idle").await.unwrap().final_text.as_deref(), Some(""));
}

#[tokio::test]
async fn observe_preserves_the_legacy_completion_point() {
    assert_eq!(run_case("observe", "observe").await.unwrap().final_text.as_deref(), Some("INTERMEDIATE"));
}

#[test]
fn completion_configuration_is_optional_and_validated() {
    let factory = ClaudeCodeFactory::default();
    assert!(factory.build("unused".into(), &toml::Table::new()).is_ok());
    for mode in ["legacy", "observe", "hook_idle"] {
        let mut options = toml::Table::new(); options.insert("completion_mode".into(), mode.into());
        assert!(factory.build("unused".into(), &options).is_ok());
    }
    assert!(factory.build("unused".into(), &toml::toml! { unknown = true }).is_err());
    for value in [toml::Value::Boolean(true), toml::Value::String("auto".into())] {
        let mut options = toml::Table::new(); options.insert("completion_mode".into(), value);
        assert!(factory.build("unused".into(), &options).is_err());
    }
}

#[tokio::test]
async fn pre_canceled_turn_cannot_report_success() {
    let factory = ClaudeCodeFactory::default();
    let mut options = toml::Table::new(); options.insert("completion_mode".into(), "hook_idle".into());
    let engine = factory.build("python3".into(), &options).unwrap();
    let cancel = CancellationToken::new(); cancel.cancel();
    let (tx, _rx) = tokio::sync::mpsc::channel(1);
    let req = TurnRequest::new("cancel", "hello", ".", Arc::new(Observer));
    let error = engine.run_turn(req, tx, cancel).await.unwrap_err();
    assert!(matches!(error, bcs_bridge_core::engine::TurnError::Aborted));
}

#[tokio::test]
async fn callback_private_fields_and_malformed_lines_never_enter_trace() {
    use bcs_bridge_core::engine::trace::{TraceStore, TraceContext};
    for case in ["midturn", "malformed"] {
        let dir = tempfile::tempdir().unwrap();
        let trace = TraceContext::new(TraceStore::open(dir.path()).unwrap(), "fixture", "run");
        let result = run_case_traced(case, Some("hook_idle"), Some(trace)).await;
        if case == "midturn" { assert!(result.is_ok()); } else { assert!(result.is_err()); }
        let text = std::fs::read_to_string(dir.path().join("engine.raw.ndjson")).unwrap();
        assert!(!text.contains("PRIVATE"), "hook fields must be redacted before raw tracing");
    }
}

#[tokio::test]
async fn observe_failures_do_not_change_legacy_output_acceptance() {
    for case in ["observe_large", "observe_init_failure", "observe_init_timeout"] {
        assert_eq!(run_case(case, "observe").await.expect(case).final_text.as_deref(), Some("DONE"));
    }
}

#[tokio::test]
async fn init_eof_and_frames_before_the_response_are_classified() {
    // A peer that exits before writing any frame must not wait for the deadline.
    let error = run_case("init_stdout_closed", "hook_idle").await.expect_err("closed stdout");
    assert!(error.starts_with("engine protocol error: non_json_stdout: "), "{error}");
    assert!(error.contains("closed before the init response"), "{error}");
    // A non-init frame before the response is not a rejection by itself: the
    // handshake keeps reading and fails on the response that follows.
    let error = run_case("init_frame_before_reject", "hook_idle").await.expect_err("rejected after a frame");
    assert!(error.starts_with("engine protocol error: init_rejected: "), "{error}");
    assert!(error.contains("init response rejected"), "{error}");
}

/// A launcher named `cfuse…` (the only binaries the availability probe
/// inspects) that answers the version query and otherwise runs the protocol
/// fixture. `calls` records every invocation so a test can prove the turn was
/// stopped before spawn.
///
/// The script is renamed into place and executed once before the test uses it:
/// a file that was just written can fail `exec` with `ETXTBSY` while a
/// concurrently forked test child still holds an inherited descriptor, and the
/// probe would read that as "the launcher cannot report its versions". The
/// warm-up is killed at once, and its record is dropped so the caller counts
/// only the turn's own invocations.
#[cfg(unix)]
fn launcher_fixture(dir: &std::path::Path, builtin: &str, case: &str) -> (std::path::PathBuf, std::path::PathBuf) {
    use std::os::unix::fs::PermissionsExt;
    let stub = dir.join("cfuse-stub");
    let staging = dir.join("cfuse-stub.tmp");
    let calls = dir.join("calls");
    let script = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/mock_cc_hook_idle.py");
    std::fs::write(&staging, format!(
        "#!/bin/sh\necho \"$@\" >> {calls}\nif [ \"$1\" = \"builtin-engine-versions\" ]; then echo '{{\"cc\":\"{builtin}\"}}'; exit 0; fi\nexec python3 {script} {case}\n",
        calls = calls.display(),
    )).unwrap();
    std::fs::set_permissions(&staging, std::fs::Permissions::from_mode(0o755)).unwrap();
    std::fs::rename(&staging, &stub).unwrap();
    for _ in 0..1000 {
        let warm_up = std::process::Command::new(&stub)
            .arg("builtin-engine-versions")
            .stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null())
            .spawn();
        match warm_up {
            Ok(mut child) => {
                let _ = child.kill();
                let _ = child.wait();
                break;
            }
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                panic!("launcher fixture is missing: {error}")
            }
            Err(_) => std::thread::sleep(std::time::Duration::from_millis(2)),
        }
    }
    let _ = std::fs::remove_file(&calls);
    (stub, calls)
}

#[cfg(unix)]
#[tokio::test]
async fn launcher_probe_selects_the_build_before_the_turn_spawns() {
    let dir = tempfile::tempdir().unwrap();
    let (stub, calls) = launcher_fixture(dir.path(), "2.1.199", "basic");
    let bin = stub.to_str().unwrap().to_owned();
    let engine = ClaudeCodeFactory::custom("fixture", bin.clone(), Vec::new())
        .build(bin.into(), &toml::Table::new()).unwrap();
    // An explicit build above the gate is used as the launcher honors it itself.
    let result = run_engine_case("basic", engine, None,
        vec![("CFUSE_CC_VERSION".into(), "2.1.293".into())]).await.expect("healthy turn");
    assert_eq!(result.final_text.as_deref(), Some("DONE"));
    let invocations = std::fs::read_to_string(&calls).unwrap();
    assert!(invocations.contains("builtin-engine-versions --json"), "{invocations}");
    assert_eq!(invocations.lines().count(), 2, "probe then exactly one spawn: {invocations}");
    assert!(!invocations.contains("--engine-version"), "an explicit build needs no argv pin: {invocations}");
}

#[cfg(unix)]
#[tokio::test]
async fn launcher_probe_pins_the_selected_build_on_the_argv() {
    let dir = tempfile::tempdir().unwrap();
    let (stub, calls) = launcher_fixture(dir.path(), "2.1.199", "basic");
    // The launcher's own build is not installed under the turn's home, a newer
    // one is: the turn must ask for that build explicitly.
    let home = dir.path().join("home");
    std::fs::create_dir_all(home.join(".codefuse/fuse/engine/bin/claude/2.1.293")).unwrap();
    let bin = stub.to_str().unwrap().to_owned();
    let engine = ClaudeCodeFactory::custom("fixture", bin.clone(), Vec::new())
        .build(bin.into(), &toml::Table::new()).unwrap();
    let result = run_engine_case("basic", engine, None,
        vec![("HOME".into(), home.display().to_string())]).await.expect("pinned turn");
    assert_eq!(result.final_text.as_deref(), Some("DONE"));
    let invocations = std::fs::read_to_string(&calls).unwrap();
    assert!(invocations.contains("--engine-version 2.1.293"), "{invocations}");
}

#[cfg(unix)]
#[tokio::test]
async fn a_launcher_below_the_protocol_gate_fails_before_spawn() {
    let dir = tempfile::tempdir().unwrap();
    let (stub, calls) = launcher_fixture(dir.path(), "2.1.199", "basic");
    let bin = stub.to_str().unwrap().to_owned();
    let engine = ClaudeCodeFactory::custom("fixture", bin.clone(), Vec::new())
        .build(bin.into(), &toml::Table::new()).unwrap();
    let error = run_engine_case("basic", engine, None,
        vec![("CFUSE_CC_VERSION".into(), "2.1.100".into())]).await.expect_err("unusable build");
    assert!(error.contains("engine_unavailable: missing Claude Code 2.1.199"), "{error}");
    assert!(error.contains("CFUSE_CC_VERSION=2.1.100 is below the protocol gate"), "{error}");
    // The turn must fail on the probe, never on the handshake deadline.
    let invocations = std::fs::read_to_string(&calls).unwrap();
    assert_eq!(invocations.lines().count(), 1, "no spawn after a failed probe: {invocations}");
}

#[tokio::test]
async fn rejected_observer_callback_cannot_block_cancellation() {
    let error = run_case("nonreading_callback", "observe").await.expect_err("must cancel");
    assert!(error.contains("aborted"), "{error}");
}
