//! Real-HTTP evidence for the dedicated Owner-only public-group policy and
//! AC-03: ordinary Session/Channel/message flows never consult it.
//!
//! The fixture in this module observes the SQL the server actually issues
//! through a delegating `DbPlugin`, so "zero policy reads/writes" is proven
//! from the wire-level storage traffic rather than from an injected mock.
//! SQL classification maps one-to-one onto `BotPolicyRepoPort` operations:
//! the facts JOIN is `facts`, the conditional seed / bot-locked policy read
//! is `ensure`, and the exact-text UPDATE or explicit INSERT is `save`.

use std::path::Path;
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};

use async_trait::async_trait;
use bcs::{
    BcsServer, BcsServerExtensions, CachePluginKind, DbPluginKind, InfrastructurePlugins,
};
use bcs_db_api::{
    DbExecuteResult, DbHealth, DbPlugin, DbResult, DbRow, DbStatement, DbTransactionOptions,
    DbTransactionStep, DbTransactionStepResult,
};
use bcs_db_local::LocalSqliteDbPlugin;

use super::*;

// ── test-only channel provider ───────────────────────────────────────────────
//
// The AC-03 "Channel create" case must exercise the real binding use case.
// Registering a minimal provider through the production plugin boundary keeps
// the route mounted and validation real without contacting any network.

struct PolicyTestDelivery;

#[async_trait]
impl bcs_service_api::port::channel_delivery::ChannelDeliveryPort for PolicyTestDelivery {
    async fn is_available(
        &self,
        _binding: &bcs_service_api::port::channel_delivery::ChannelBindingRef,
    ) -> bool {
        true
    }

    async fn deliver_event(
        &self,
        _event: bcs_service_api::port::channel_delivery::ChannelOutboundEvent,
    ) -> bcs_service_api::ServiceResult<
        bcs_service_api::port::channel_delivery::ChannelDeliveryResult,
    > {
        Ok(
            bcs_service_api::port::channel_delivery::ChannelDeliveryResult {
                delivered: true,
                provider_message_ref: None,
                error: None,
            },
        )
    }
}

struct PolicyTestChannel;

#[async_trait]
impl bcs_channel_api::ChannelProvider for PolicyTestChannel {
    fn channel_type(&self) -> &'static str {
        "policy-test-channel"
    }

    fn validate_config(
        &self,
        _config: &serde_json::Value,
    ) -> bcs_channel_api::ChannelProviderResult<()> {
        Ok(())
    }

    fn redact_config(&self, config: &serde_json::Value) -> serde_json::Value {
        config.clone()
    }

    fn delivery(
        &self,
    ) -> Arc<dyn bcs_service_api::port::channel_delivery::ChannelDeliveryPort> {
        Arc::new(PolicyTestDelivery)
    }

    fn http_ingress(&self) -> Option<Arc<dyn bcs_channel_api::ChannelHttpIngressPort>> {
        None
    }

    fn stream_lifecycle(
        &self,
        _sink: Arc<dyn bcs_channel_api::ChannelInboundSink>,
    ) -> Option<Arc<dyn bcs_service_api::lifecycle::ServiceLifecycle>> {
        None
    }
}

inventory::submit! {
    bcs::plugins::ChannelProviderFactory {
        name: "policy-test-channel",
        build: |_context| Ok(Arc::new(PolicyTestChannel)),
    }
}

// ── recording fixture ────────────────────────────────────────────────────────

#[derive(Default)]
struct PolicyTraffic {
    facts: AtomicUsize,
    ensure: AtomicUsize,
    save: AtomicUsize,
    reads: AtomicUsize,
    writes: AtomicUsize,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct TrafficSnapshot {
    facts: usize,
    ensure: usize,
    save: usize,
    reads: usize,
    writes: usize,
}

impl PolicyTraffic {
    fn record_statement(&self, sql: &str) {
        let lower = sql.to_ascii_lowercase();
        if !lower.contains("permission_profiles") || !lower.contains("bot_policy") {
            return;
        }
        // `facts_statement` is the only projection with the raw policy text
        // joined to `bcs_bots`; it is exactly `BotPolicyRepoPort::facts`.
        if lower.contains("select b.bot_uuid,p.rules_template")
            && lower.contains("join permission_profiles")
        {
            self.facts.fetch_add(1, Ordering::SeqCst);
            self.reads.fetch_add(1, Ordering::SeqCst);
            return;
        }
        let write = lower.contains("insert into permission_profiles")
            || lower.contains("update permission_profiles")
            || lower.contains("delete from permission_profiles");
        if !write {
            // Bot-locked policy read used by `ensure`/verify-only `save`.
            self.ensure.fetch_add(1, Ordering::SeqCst);
            self.reads.fetch_add(1, Ordering::SeqCst);
            return;
        }
        self.writes.fetch_add(1, Ordering::SeqCst);
        if lower.contains("insert into permission_profiles")
            && lower.contains("select b.bot_uuid")
        {
            // Conditional initialization seed (`ensure` or startup backfill).
            self.ensure.fetch_add(1, Ordering::SeqCst);
        } else {
            // Exact-text UPDATE or explicit owner INSERT (`save`).
            self.save.fetch_add(1, Ordering::SeqCst);
        }
    }

    fn snapshot(&self) -> TrafficSnapshot {
        TrafficSnapshot {
            facts: self.facts.load(Ordering::SeqCst),
            ensure: self.ensure.load(Ordering::SeqCst),
            save: self.save.load(Ordering::SeqCst),
            reads: self.reads.load(Ordering::SeqCst),
            writes: self.writes.load(Ordering::SeqCst),
        }
    }

    fn reset(&self) {
        for counter in [
            &self.facts,
            &self.ensure,
            &self.save,
            &self.reads,
            &self.writes,
        ] {
            counter.store(0, Ordering::SeqCst);
        }
    }
}

struct RecordingDb {
    inner: Arc<dyn DbPlugin>,
    traffic: Arc<PolicyTraffic>,
}

#[async_trait]
impl DbPlugin for RecordingDb {
    async fn query(&self, statement: DbStatement) -> DbResult<Vec<DbRow>> {
        self.traffic.record_statement(statement.sql());
        self.inner.query(statement).await
    }

    async fn execute(&self, statement: DbStatement) -> DbResult<DbExecuteResult> {
        self.traffic.record_statement(statement.sql());
        self.inner.execute(statement).await
    }

    async fn transaction(
        &self,
        steps: Vec<DbTransactionStep>,
    ) -> DbResult<Vec<DbTransactionStepResult>> {
        for step in &steps {
            let statement = match step {
                DbTransactionStep::Query(statement)
                | DbTransactionStep::Execute(statement)
                | DbTransactionStep::ExecuteChecked { statement, .. } => statement,
            };
            self.traffic.record_statement(statement.sql());
        }
        self.inner.transaction(steps).await
    }

    async fn transaction_with_options(
        &self,
        steps: Vec<DbTransactionStep>,
        options: DbTransactionOptions,
    ) -> DbResult<Vec<DbTransactionStepResult>> {
        for step in &steps {
            let statement = match step {
                DbTransactionStep::Query(statement)
                | DbTransactionStep::Execute(statement)
                | DbTransactionStep::ExecuteChecked { statement, .. } => statement,
            };
            self.traffic.record_statement(statement.sql());
        }
        self.inner.transaction_with_options(steps, options).await
    }

    async fn health_check(&self) -> DbResult<DbHealth> {
        self.inner.health_check().await
    }
}

struct RecordedServer {
    addr: std::net::SocketAddr,
    task: tokio::task::JoinHandle<Result<(), bcs::BcsError>>,
    stop: Stop,
    db: Arc<dyn DbPlugin>,
    traffic: Arc<PolicyTraffic>,
    _dir: tempfile::TempDir,
}

impl RecordedServer {
    async fn shutdown(self) {
        self.stop.0.abort();
        self.task.abort();
        let _ = self.task.await;
    }
}

async fn open_db(path: &Path) -> Arc<dyn DbPlugin> {
    Arc::new(
        LocalSqliteDbPlugin::new_file(path.to_str().expect("sqlite path utf8"))
            .expect("open sqlite file"),
    )
}

async fn boot_recorded(
    config: bcs::BcsConfig,
    dir: tempfile::TempDir,
    db_path: &Path,
) -> RecordedServer {
    let inner = open_db(db_path).await;
    let traffic = Arc::new(PolicyTraffic::default());
    let recorder: Arc<dyn DbPlugin> = Arc::new(RecordingDb {
        inner: inner.clone(),
        traffic: traffic.clone(),
    });
    let plugins = InfrastructurePlugins::from_parts(
        CachePluginKind::LocalMemory,
        DbPluginKind::LocalSqlite,
        Arc::new(bcs_cache_local::InMemoryCachePlugin::new()),
        recorder,
    );
    let server = BcsServer::new_with_infrastructure(
        config,
        plugins,
        BcsServerExtensions::default(),
    )
    .await
    .expect("recorded server boots");
    let (addr, task, _state) = server
        .run_on_random_port_with_state()
        .await
        .expect("recorded server runs");
    let stop = Stop(task.abort_handle());
    RecordedServer {
        addr,
        task,
        stop,
        db: inner,
        traffic,
        _dir: dir,
    }
}

// ── HTTP helpers ─────────────────────────────────────────────────────────────

fn http() -> reqwest::Client {
    reqwest::Client::builder()
        .no_proxy()
        .timeout(std::time::Duration::from_secs(20))
        .build()
        .unwrap()
}

fn principal_header(user: &str) -> String {
    principal(user)
}

async fn register_owned_bot_with_token(
    addr: std::net::SocketAddr,
    owner: &str,
    name: &str,
) -> (String, String) {
    let client = http();
    let token_response = client
        .get(format!("http://{addr}/openapi/v1/collaboration/register/token"))
        .header("x-avernet-principal", principal_header(owner))
        .send()
        .await
        .expect("register token request");
    let token_body: serde_json::Value = token_response.json().await.expect("register token body");
    let register_token = token_body["data"]["token"].as_str().expect("register token");
    let registration = client
        .post(format!("http://{addr}/openapi/v1/collaboration/register"))
        .query(&[("token", register_token), ("bot-name", name)])
        .send()
        .await
        .expect("registration request");
    let status = registration.status();
    let body: serde_json::Value = registration.json().await.expect("registration body");
    assert_eq!(status, reqwest::StatusCode::CREATED, "body: {body}");
    (
        body["data"]["bot_uuid"].as_str().expect("bot uuid").to_string(),
        body["data"]["bot_token"].as_str().expect("bot token").to_string(),
    )
}

async fn patch_policy(
    http: &reqwest::Client,
    addr: std::net::SocketAddr,
    owner: &str,
    bot: &str,
    value: bool,
) -> (reqwest::StatusCode, serde_json::Value) {
    let response = http
        .patch(format!(
            "http://{addr}/openapi/v1/collaboration/bots/{bot}/policy"
        ))
        .header("x-avernet-principal", principal_header(owner))
        .json(&json!({"allow_public_workflow_usage":value}))
        .send()
        .await
        .expect("policy patch");
    let status = response.status();
    let body: serde_json::Value = response.json().await.expect("policy patch body");
    (status, body)
}

async fn get_policy(
    http: &reqwest::Client,
    addr: std::net::SocketAddr,
    owner: &str,
    bot: &str,
) -> (reqwest::StatusCode, serde_json::Value) {
    let response = http
        .get(format!(
            "http://{addr}/openapi/v1/collaboration/bots/{bot}/policy"
        ))
        .header("x-avernet-principal", principal_header(owner))
        .send()
        .await
        .expect("policy get");
    let status = response.status();
    let body: serde_json::Value = response.json().await.expect("policy get body");
    (status, body)
}

async fn create_group(
    http: &reqwest::Client,
    addr: std::net::SocketAddr,
    owner: &str,
    driver: &str,
    consultant: &str,
    name: &str,
) -> (reqwest::StatusCode, serde_json::Value) {
    let response = http
        .post(format!("http://{addr}/openapi/v1/collaboration/groups"))
        .header("x-avernet-principal", principal_header(owner))
        .json(&json!({
            "group_kind":"normal",
            "name": name,
            "driver_bot_uuid": driver,
            "participants":[
                {"actor_id":driver,"role":"driver"},
                {"actor_id":consultant,"role":"consultant"}
            ],
            "collaboration":{"strategy":"chat"}
        }))
        .send()
        .await
        .expect("create group");
    let status = response.status();
    let body: serde_json::Value = response.json().await.expect("create group body");
    (status, body)
}

async fn patch_group_visibility(
    http: &reqwest::Client,
    addr: std::net::SocketAddr,
    owner: &str,
    group_id: &str,
    visibility: &str,
) -> (reqwest::StatusCode, serde_json::Value) {
    let response = http
        .patch(format!(
            "http://{addr}/openapi/v1/collaboration/groups/{group_id}"
        ))
        .header("x-avernet-principal", principal_header(owner))
        .json(&json!({"visibility":visibility}))
        .send()
        .await
        .expect("patch group visibility");
    let status = response.status();
    let body: serde_json::Value = response.json().await.expect("patch group body");
    (status, body)
}

async fn get_group(
    http: &reqwest::Client,
    addr: std::net::SocketAddr,
    owner: &str,
    group_id: &str,
) -> serde_json::Value {
    let response = http
        .get(format!(
            "http://{addr}/openapi/v1/collaboration/groups/{group_id}"
        ))
        .header("x-avernet-principal", principal_header(owner))
        .send()
        .await
        .expect("get group");
    assert_eq!(response.status(), reqwest::StatusCode::OK);
    response.json().await.expect("group body")
}

fn roster(body: &serde_json::Value) -> Vec<String> {
    let mut ids = body["data"]["participants"]
        .as_array()
        .expect("participants")
        .iter()
        .map(|participant| {
            participant["actor_id"]
                .as_str()
                .or_else(|| participant["bot_uuid"].as_str())
                .expect("participant id")
                .to_string()
        })
        .collect::<Vec<_>>();
    ids.sort();
    ids
}

async fn create_session(
    http: &reqwest::Client,
    addr: std::net::SocketAddr,
    caller: Caller<'_>,
    group_id: &str,
) -> (reqwest::StatusCode, serde_json::Value) {
    let request = http.post(format!(
        "http://{addr}/openapi/v1/collaboration/groups/{group_id}/sessions"
    ));
    let request = match caller {
        Caller::Human(owner) => request.header("x-avernet-principal", principal_header(owner)),
    };
    let response = request.json(&json!({})).send().await.expect("create session");
    let status = response.status();
    let body: serde_json::Value = response.json().await.expect("session body");
    (status, body)
}

enum Caller<'a> {
    Human(&'a str),
}

async fn add_group_participant(
    http: &reqwest::Client,
    addr: std::net::SocketAddr,
    owner: &str,
    group_id: &str,
    actor_id: &str,
) -> (reqwest::StatusCode, serde_json::Value) {
    let response = http
        .post(format!(
            "http://{addr}/openapi/v1/collaboration/groups/{group_id}/participants"
        ))
        .header("x-avernet-principal", principal_header(owner))
        .json(&json!({"actor_id":actor_id}))
        .send()
        .await
        .expect("add group participant");
    let status = response.status();
    let body: serde_json::Value = response.json().await.expect("add participant body");
    (status, body)
}

async fn remove_group_participant(
    http: &reqwest::Client,
    addr: std::net::SocketAddr,
    owner: &str,
    group_id: &str,
    actor_id: &str,
) -> reqwest::StatusCode {
    http.delete(format!(
        "http://{addr}/openapi/v1/collaboration/groups/{group_id}/participants/{actor_id}"
    ))
    .header("x-avernet-principal", principal_header(owner))
    .send()
    .await
    .expect("remove participant")
    .status()
}

async fn set_bot_visibility(
    http: &reqwest::Client,
    addr: std::net::SocketAddr,
    token: &str,
    bot: &str,
    visibility: &str,
) -> reqwest::StatusCode {
    http.put(format!("http://{addr}/bots/{bot}/visibility"))
        .bearer_auth(token)
        .json(&json!({"visibility": visibility}))
        .send()
        .await
        .expect("set visibility")
        .status()
}

async fn send_session_message(
    http: &reqwest::Client,
    addr: std::net::SocketAddr,
    token: &str,
    session_id: &str,
    message: &str,
) -> reqwest::StatusCode {
    // codeql[rust/cleartext-transmission] test-only loopback URL with throwaway session IDs
    http.post(format!(
        "http://{addr}/sessions/{session_id}/chat"
    ))
        .bearer_auth(token)
        .json(&json!({"message": message}))
        .send()
        .await
        .expect("session chat")
        .status()
}

async fn add_session_participant(
    http: &reqwest::Client,
    addr: std::net::SocketAddr,
    owner: &str,
    session_id: &str,
    bot_uuid: &str,
) -> reqwest::StatusCode {
    // codeql[rust/cleartext-transmission] test-only loopback URL with throwaway session IDs
    http.post(format!(
        "http://{addr}/openapi/v1/collaboration/sessions/{session_id}/participants"
    ))
    .header("x-avernet-principal", principal_header(owner))
    .json(&json!({"bot_uuid": bot_uuid}))
    .send()
    .await
    .expect("add session participant")
    .status()
}

async fn create_channel_binding(
    http: &reqwest::Client,
    addr: std::net::SocketAddr,
    owner: &str,
    group_id: &str,
) -> (reqwest::StatusCode, serde_json::Value) {
    let response = http
        .post(format!(
            "http://{addr}/openapi/v1/collaboration/channels/bindings"
        ))
        .header("x-avernet-principal", principal_header(owner))
        .json(&json!({
            "channel_type":"policy-test-channel",
            "account_ref":"acct-policy-test",
            "target":{"group":{"group_id":group_id}},
            "outbound_visibility":"full_transcript",
            "config":{}
        }))
        .send()
        .await
        .expect("create channel binding");
    let status = response.status();
    let body: serde_json::Value = response.json().await.expect("channel body");
    (status, body)
}

/// Minimal one-shot state machine bound to a session participant. Used to
/// produce a REAL failed run, then rerun it with the policy closed.
const RERUN_DEFINITION: &str = r#"
name: Policy rerun
participants:
  worker:
    required: true
runtime:
  kind: state_machine
  state_machine:
    version: 1
    graph_mode: acyclic
    defaults:
      node_timeout_ms: 60000
      max_attempts: 1
    nodes:
      answer:
        kind: bot_task
        display_name: Answer
        assignee:
          type: bot_binding
          binding: worker
        instruction: Answer the user request.
        final_output: true
"#;

/// Wait for the next `chat.send` dispatch on a connected bot.
async fn next_chat_send(bot: &mut helpers::MockBot) -> serde_json::Value {
    loop {
        match bot.recv_frame().await {
            Some(frame) if frame["method"] == "chat.send" => return frame,
            Some(_) => continue,
            None => panic!("bot never received a chat.send dispatch"),
        }
    }
}

async fn wait_run_status(
    http: &reqwest::Client,
    addr: std::net::SocketAddr,
    owner: &str,
    run_id: &str,
    expected: &str,
) -> serde_json::Value {
    let mut last = serde_json::Value::Null;
    for _ in 0..200 {
        let response = http
            .get(format!("http://{addr}/state-machine-runs/{run_id}"))
            .header("x-avernet-principal", principal_header(owner))
            .send()
            .await
            .expect("get state-machine run");
        let status = response.status();
        let body: serde_json::Value = response.json().await.expect("run body");
        assert!(status.is_success(), "get run: {status} {body}");
        if body["run"]["status"] == expected {
            return body;
        }
        last = body;
        tokio::time::sleep(std::time::Duration::from_millis(25)).await;
    }
    panic!("run {run_id} never reached {expected}: {last}");
}

async fn list_my_groups(
    http: &reqwest::Client,
    addr: std::net::SocketAddr,
    token: &str,
) -> (reqwest::StatusCode, serde_json::Value) {
    let response = http
        .get(format!("http://{addr}/groups/my"))
        .bearer_auth(token)
        .send()
        .await
        .expect("groups/my");
    let status = response.status();
    let body: serde_json::Value = response.json().await.expect("groups/my body");
    (status, body)
}

// ── raw SQL fixtures ─────────────────────────────────────────────────────────

async fn insert_bot(
    db: &dyn DbPlugin,
    bot_uuid: &str,
    env: &str,
    visibility: &str,
    actor_kind: &str,
    is_deleted: i64,
) {
    db.execute(DbStatement::with_params(
        "INSERT INTO bcs_bots \
           (bot_uuid,name,env,visibility,actor_kind,is_deleted,status,created_by) \
         VALUES (?,?,?,?,?,?, 'online', 'alice')",
        vec![
            DbValue::from(bot_uuid),
            DbValue::from(format!("name-{bot_uuid}")),
            DbValue::from(env),
            DbValue::from(visibility),
            DbValue::from(actor_kind),
            DbValue::from(is_deleted),
        ],
    ))
    .await
    .expect("insert bot fixture");
}

async fn insert_policy(db: &dyn DbPlugin, env: &str, bot_uuid: &str, raw: &str) {
    db.execute(DbStatement::with_params(
        "INSERT INTO permission_profiles \
           (bot_id,env,name,is_default,status,rules_template,revision,digest,\
            created_by,updated_by) \
         VALUES (?,?,'bot_policy',0,'active',?,1,'fixture-digest','system','system')",
        vec![
            DbValue::from(bot_uuid),
            DbValue::from(env),
            DbValue::from(raw),
        ],
    ))
    .await
    .expect("insert policy fixture");
}

async fn policy_rows(db: &dyn DbPlugin, env: &str, bot_uuid: &str) -> Vec<String> {
    db.query(DbStatement::with_params(
        "SELECT rules_template FROM permission_profiles \
         WHERE env=? AND bot_id=? AND name='bot_policy' AND is_default=0 \
         ORDER BY id",
        vec![DbValue::from(env), DbValue::from(bot_uuid)],
    ))
    .await
    .expect("policy rows")
    .iter()
    .map(|row| row.get_string("rules_template").unwrap().expect("rules text"))
    .collect()
}

async fn delete_policy(db: &dyn DbPlugin, env: &str, bot_uuid: &str) {
    let result = db
        .execute(DbStatement::with_params(
            "DELETE FROM permission_profiles WHERE env=? AND bot_id=? AND name='bot_policy'",
            vec![DbValue::from(env), DbValue::from(bot_uuid)],
        ))
        .await
        .expect("delete policy");
    assert_eq!(result.affected_rows, 1, "exactly one policy row removed");
}

/// Evict every SQL connection held by a completed server before the next
/// boot opens the same file. The runner owns the file, so no external
/// process can interleave.
async fn fresh_db(path: &Path) -> Arc<dyn DbPlugin> {
    let db = open_db(path).await;
    bcs::migrations::run_sqlite_migrations(db.as_ref())
        .await
        .expect("apply the sqlite chain");
    db
}

async fn boot_expect_err(config: bcs::BcsConfig) -> bcs::BcsError {
    match BcsServer::new_with_storage(config).await {
        Ok(_) => panic!("server boot must fail on an invalid bot_policy page"),
        Err(error) => error,
    }
}

// ── 11.1 + 11.4 HTTP story ───────────────────────────────────────────────────

#[tokio::test]
async fn owner_policy_round_trip() {
    ensure_test_secrets();
    let dir = helpers::create_temp_bots_dir();
    let (addr, task) = boot(test_config(&dir.path().join("policy.sqlite"), dir.path())).await;
    let _stop = Stop(task.abort_handle());
    let id = register_owned_bot(addr, "alice", "Policy Bot").await;
    let http = reqwest::Client::builder().no_proxy().build().unwrap();
    let url = format!("http://{addr}/openapi/v1/collaboration/bots/{id}/policy");
    for value in [true, false] {
        let expected = json!({"bot_id":id,"allow_public_workflow_usage":value});
        let write = http
            .patch(&url)
            .header("x-avernet-principal", principal("alice"))
            .json(&json!({"allow_public_workflow_usage":value}))
            .send()
            .await
            .unwrap();
        assert_eq!(write.status().as_u16(), 200);
        assert_eq!(write.json::<serde_json::Value>().await.unwrap()["data"], expected);
        let read = http
            .get(&url)
            .header("x-avernet-principal", principal("alice"))
            .send()
            .await
            .unwrap();
        assert_eq!(read.status().as_u16(), 200);
        assert_eq!(read.headers()["cache-control"], "no-store");
        assert_eq!(read.json::<serde_json::Value>().await.unwrap()["data"], expected);
    }
}

#[tokio::test]
async fn policy_controls_public_group_admission_and_participant_adds() {
    ensure_test_secrets();
    let dir = helpers::create_temp_bots_dir();
    let db_path = dir.path().join("policy-story.sqlite");
    let (addr, task) = boot(test_config(&db_path, dir.path())).await;
    let _stop = Stop(task.abort_handle());
    let http = http();
    let (a, a_token) = register_owned_bot_with_token(addr, "alice", "Policy A").await;
    let (b, b_token) = register_owned_bot_with_token(addr, "alice", "Policy B").await;

    // Owner-controlled booleans, established ONLY through `/policy`.
    assert_eq!(patch_policy(&http, addr, "alice", &a, true).await.0, 200);
    assert_eq!(patch_policy(&http, addr, "alice", &b, false).await.0, 200);

    let (status, g1) = create_group(&http, addr, "alice", &a, &b, "group-one").await;
    assert_eq!(status, 201, "{g1}");
    let group_one = g1["data"]["group_id"].as_str().unwrap().to_string();
    let (status, g2) = create_group(&http, addr, "alice", &a, &b, "group-two").await;
    assert_eq!(status, 201, "{g2}");
    let group_two = g2["data"]["group_id"].as_str().unwrap().to_string();

    // Private -> public discloses ONLY the blocking Bot; A already grants.
    let (status, denial) = patch_group_visibility(&http, addr, "alice", &group_one, "public").await;
    assert_eq!(status, 409, "{denial}");
    assert_eq!(denial["data"]["error_code"], "non_public_participant");
    assert_eq!(denial["data"]["details"]["blocking_bot_ids"], json!([b]));

    assert_eq!(patch_policy(&http, addr, "alice", &b, true).await.0, 200);
    let (status, opened) = patch_group_visibility(&http, addr, "alice", &group_one, "public").await;
    assert_eq!(status, 200, "{opened}");

    // A Human non-member may open a session on the now-public group.
    let (status, session) = create_session(&http, addr, Caller::Human("alice"), &group_one).await;
    assert_eq!(status, 201, "{session}");
    let _session_id = session["data"]["session_id"].as_str().unwrap().to_string();

    // Closing B afterwards is an incremental change: the already-public
    // group keeps its roster and a resumed session still opens...
    assert_eq!(patch_policy(&http, addr, "alice", &b, false).await.0, 200);
    let (status, resumed) = create_session(&http, addr, Caller::Human("alice"), &group_one).await;
    assert_eq!(status, 201, "{resumed}");
    // ...while the still-private second group cannot newly admit B.
    let (status, denial) = patch_group_visibility(&http, addr, "alice", &group_two, "public").await;
    assert_eq!(status, 409, "{denial}");
    assert_eq!(denial["data"]["details"]["blocking_bot_ids"], json!([b]));

    // Same visibility, different policy: C (public + granted) joins, D
    // (public + denied) is the ONLY blocking Bot reported.
    let (c, c_token) = register_owned_bot_with_token(addr, "alice", "Policy C").await;
    let (d, d_token) = register_owned_bot_with_token(addr, "alice", "Policy D").await;
    assert_eq!(patch_policy(&http, addr, "alice", &c, true).await.0, 200);
    assert_eq!(set_bot_visibility(&http, addr, &c_token, &c, "public").await, 200);
    assert_eq!(set_bot_visibility(&http, addr, &d_token, &d, "public").await, 200);
    // Visibility never changed D's stored boolean.
    let (status, d_policy) = get_policy(&http, addr, "alice", &d).await;
    assert_eq!(status, 200);
    assert_eq!(d_policy["data"]["allow_public_workflow_usage"], false);

    let (status, added_c) =
        add_group_participant(&http, addr, "alice", &group_one, &c).await;
    assert_eq!(status, 200, "{added_c}");
    let (status, denied_d) =
        add_group_participant(&http, addr, "alice", &group_one, &d).await;
    assert_eq!(status, 409, "{denied_d}");
    assert_eq!(denied_d["data"]["error_code"], "non_public_participant");
    assert_eq!(denied_d["data"]["details"]["blocking_bot_ids"], json!([d]));

    // Removing and re-inviting re-evaluates the NEW stored value. C is a
    // public Bot, so only the policy (not friendship) can deny the re-add.
    assert_eq!(
        remove_group_participant(&http, addr, "alice", &group_one, &c).await,
        200
    );
    assert_eq!(patch_policy(&http, addr, "alice", &c, false).await.0, 200);
    let (status, denied_re_add) =
        add_group_participant(&http, addr, "alice", &group_one, &c).await;
    assert_eq!(status, 409, "{denied_re_add}");
    assert_eq!(denied_re_add["data"]["details"]["blocking_bot_ids"], json!([c]));
    assert_eq!(patch_policy(&http, addr, "alice", &c, true).await.0, 200);
    let (status, re_added) =
        add_group_participant(&http, addr, "alice", &group_one, &c).await;
    assert_eq!(status, 200, "{re_added}");

    // Friend-request flows are untouched by the policy surface and remain
    // pending until the receiver decides.
    let friend = http
        .post(format!(
            "http://{addr}/openapi/v1/collaboration/friend-connections/requests"
        ))
        .header("x-avernet-principal", principal_header("bob"))
        .json(&json!({"to_actor": {"type": "bot", "id": a}}))
        .send()
        .await
        .expect("friend request");
    assert_eq!(friend.status(), 201);
    let friend_body: serde_json::Value = friend.json().await.unwrap();
    assert_eq!(friend_body["data"]["status"], "pending");
    // Bot-originated requests use the same edge-owned flow and stay pending.
    let bot_friend = http
        .post(format!("http://{addr}/friends/request"))
        .bearer_auth(&c_token)
        .json(&json!({"to_bot": a}))
        .send()
        .await
        .expect("bot friend request");
    assert!(
        bot_friend.status().is_success(),
        "bot friend request: {}",
        bot_friend.status()
    );
    let pending: serde_json::Value = http
        .get(format!(
            "http://{addr}/friends/requests?direction=sent"
        ))
        .bearer_auth(&c_token)
        .send()
        .await
        .expect("bot sent requests")
        .json()
        .await
        .unwrap();
    let pending = pending["data"].as_array().or_else(|| pending["requests"].as_array());
    assert!(
        pending.is_some_and(|requests| !requests.is_empty()),
        "the bot friend request must remain pending: {pending:?}"
    );

    // Post-boot deleted policy re-seeds on authenticated GET only, from the
    // CURRENT stored visibility; an explicit false is never overwritten and
    // switching visibility never changes the boolean.
    let fixture_db = open_db(&db_path).await;
    assert_eq!(set_bot_visibility(&http, addr, &a_token, &a, "public").await, 200);
    delete_policy(fixture_db.as_ref(), &bcs::resolve_env(), &a).await;
    let (status, seeded) = get_policy(&http, addr, "alice", &a).await;
    assert_eq!(status, 200);
    assert_eq!(seeded["data"]["allow_public_workflow_usage"], true);

    assert_eq!(patch_policy(&http, addr, "alice", &b, false).await.0, 200);
    assert_eq!(set_bot_visibility(&http, addr, &b_token, &b, "public").await, 200);
    let (status, kept) = get_policy(&http, addr, "alice", &b).await;
    assert_eq!(status, 200);
    assert_eq!(kept["data"]["allow_public_workflow_usage"], false);
    assert_eq!(set_bot_visibility(&http, addr, &b_token, &b, "protected").await, 200);
    let (_, still) = get_policy(&http, addr, "alice", &b).await;
    assert_eq!(still["data"]["allow_public_workflow_usage"], false);

    assert_eq!(patch_policy(&http, addr, "alice", &a, true).await.0, 200);
    assert_eq!(set_bot_visibility(&http, addr, &a_token, &a, "protected").await, 200);
    let (_, unchanged) = get_policy(&http, addr, "alice", &a).await;
    assert_eq!(unchanged["data"]["allow_public_workflow_usage"], true);

    // Keep the session variable live: a later session create still resolves.
    let (status, _) = create_session(&http, addr, Caller::Human("alice"), &group_one).await;
    assert_eq!(status, 201);
}

// ── 11.5 AC-03 zero-read evidence ────────────────────────────────────────────

#[tokio::test]
async fn ordinary_flows_never_read_the_policy() {
    ensure_test_secrets();
    let dir = helpers::create_temp_bots_dir();
    let db_path = dir.path().join("policy-ac03.sqlite");
    let mut config = test_config(&db_path, dir.path());
    config.channels.enabled = true;
    config.channels.providers.insert(
        "policy-test-channel".to_string(),
        bcs_config_api::ChannelProviderConfig {
            enabled: true,
            options: Default::default(),
        },
    );
    let server = boot_recorded(config, dir, &db_path).await;
    let addr = server.addr;
    let http = http();
    let env = bcs::resolve_env();

    let (a, a_token) = register_owned_bot_with_token(addr, "alice", "Ac03 A").await;
    let (b, b_token) = register_owned_bot_with_token(addr, "alice", "Ac03 B").await;
    let (c, _c_token) = register_owned_bot_with_token(addr, "alice", "Ac03 C").await;
    assert_eq!(patch_policy(&http, addr, "alice", &a, true).await.0, 200);
    assert_eq!(patch_policy(&http, addr, "alice", &b, true).await.0, 200);
    assert_eq!(patch_policy(&http, addr, "alice", &c, true).await.0, 200);

    let (status, g1) = create_group(&http, addr, "alice", &a, &b, "ac03-one").await;
    assert_eq!(status, 201, "{g1}");
    let group_one = g1["data"]["group_id"].as_str().unwrap().to_string();
    let (status, g2) = create_group(&http, addr, "alice", &a, &b, "ac03-two").await;
    assert_eq!(status, 201, "{g2}");
    let group_two = g2["data"]["group_id"].as_str().unwrap().to_string();
    assert_eq!(
        patch_group_visibility(&http, addr, "alice", &group_one, "public").await.0,
        200
    );
    assert_eq!(
        patch_group_visibility(&http, addr, "alice", &group_two, "public").await.0,
        200
    );

    // Validate the counters against one REAL public admission: a private
    // group becoming public performs the batched policy read.
    let (status, g3) = create_group(&http, addr, "alice", &a, &c, "ac03-control").await;
    assert_eq!(status, 201, "{g3}");
    let control_group = g3["data"]["group_id"].as_str().unwrap().to_string();
    server.traffic.reset();
    let (status, _) =
        patch_group_visibility(&http, addr, "alice", &control_group, "public").await;
    assert_eq!(status, 200);
    let validated = server.traffic.snapshot();
    assert!(
        validated.facts >= 1 && validated.reads >= 1 && validated.writes == 0,
        "real admission must read the policy exactly through facts: {validated:?}"
    );

    // B is now denied in TWO public groups; close it.
    assert_eq!(patch_policy(&http, addr, "alice", &b, false).await.0, 200);

    let roster_one = roster(&get_group(&http, addr, "alice", &group_one).await);
    let roster_two = roster(&get_group(&http, addr, "alice", &group_two).await);
    let (status, session) = create_session(&http, addr, Caller::Human("alice"), &group_one).await;
    assert_eq!(status, 201, "{session}");
    let session_id = session["data"]["session_id"].as_str().unwrap().to_string();

    // Per-case evidence: business result + unchanged fixed roster + zero
    // policy reads/writes.
    server.traffic.reset();
    let (status, _) = create_session(&http, addr, Caller::Human("alice"), &group_one).await;
    assert_eq!(status, 201, "non-member session create");
    assert_eq!(server.traffic.snapshot(), zero_traffic(), "session create");

    server.traffic.reset();
    assert_eq!(
        send_session_message(&http, addr, &a_token, &session_id, "resume message").await,
        200,
        "message continue/resume"
    );
    assert_eq!(server.traffic.snapshot(), zero_traffic(), "message resume");

    server.traffic.reset();
    let (status, _) = create_session(&http, addr, Caller::Human("alice"), &group_one).await;
    assert_eq!(status, 201, "session resume");
    assert_eq!(server.traffic.snapshot(), zero_traffic(), "session resume");

    server.traffic.reset();
    assert_eq!(
        add_session_participant(&http, addr, "alice", &session_id, &c).await,
        200,
        "temporary session member add"
    );
    assert_eq!(server.traffic.snapshot(), zero_traffic(), "temp member add");

    server.traffic.reset();
    let (status, binding) = create_channel_binding(&http, addr, "alice", &group_one).await;
    assert_eq!(status, 201, "channel create: {binding}");
    assert_eq!(server.traffic.snapshot(), zero_traffic(), "channel create");

    // 11.5 rerun: a REAL failed run whose only node is bound to the closed
    // B (a member of the public group), then the real rerun path. The run
    // must inherit the historical plan/bindings and re-dispatch to B while
    // reading zero policy rows.
    let mut b_ws = helpers::MockBot::reconnect(addr, &b_token).await;
    let started = http
        // codeql[rust/cleartext-transmission] test-only loopback URL with throwaway session IDs
        .post(format!(
            "http://{addr}/sessions/{session_id}/state-machine-runs"
        ))
        .bearer_auth(&a_token)
        .json(&json!({
            "definition_yaml": RERUN_DEFINITION,
            "participant_bindings": {
                "worker": {"source": "manual", "bot_ids": [b]}
            },
            "input": {"question": "policy rerun"}
        }))
        .send()
        .await
        .expect("start session state machine");
    let started_status = started.status();
    let started: serde_json::Value = started.json().await.unwrap();
    assert_eq!(started_status, 202, "{started}");
    let source_run = started["run"]["run_id"].as_str().unwrap().to_string();
    let dispatch = next_chat_send(&mut b_ws).await;
    let dispatch_id = dispatch["id"].as_str().unwrap().to_string();
    b_ws.send_chat_error(&group_one, &dispatch_id, "policy rerun failure")
        .await;
    let failed = wait_run_status(&http, addr, "alice", &source_run, "failed").await;
    assert_eq!(failed["run"]["status"], "failed");

    server.traffic.reset();
    let rerun = http
        .post(format!(
            "http://{addr}/state-machine-runs/{source_run}/reruns"
        ))
        .header("x-avernet-principal", principal_header("alice"))
        .send()
        .await
        .expect("rerun");
    let rerun_status = rerun.status();
    let rerun: serde_json::Value = rerun.json().await.unwrap();
    assert!(rerun_status.is_success(), "rerun: {rerun_status} {rerun}");
    let rerun_id = rerun["run"]["run_id"].as_str().unwrap().to_string();
    assert_ne!(rerun_id, source_run, "rerun creates a new run");
    assert_eq!(rerun["run"]["status"], "running");
    // The historical plan/bindings were inherited: every node starts at a
    // fresh attempt with no artifact, and the dispatch reaches the same B.
    assert!(rerun["nodes"]
        .as_array()
        .expect("rerun nodes")
        .iter()
        .all(|node| node["artifact_text"].is_null() && node["attempt"] == 0));
    let redispatch = next_chat_send(&mut b_ws).await;
    assert_eq!(redispatch["method"], "chat.send");
    assert_ne!(
        redispatch["id"].as_str(),
        Some(dispatch_id.as_str()),
        "the rerun must issue a fresh dispatch"
    );
    assert_eq!(
        server.traffic.snapshot(),
        zero_traffic(),
        "real state-machine rerun with a closed policy B"
    );

    server.traffic.reset();
    let (status, mine) = list_my_groups(&http, addr, &a_token).await;
    assert_eq!(status, 200, "groups/my: {mine}");
    assert_eq!(server.traffic.snapshot(), zero_traffic(), "groups/my");

    // The fixed rosters never changed.
    assert_eq!(roster(&get_group(&http, addr, "alice", &group_one).await), roster_one);
    assert_eq!(roster(&get_group(&http, addr, "alice", &group_two).await), roster_two);

    // The fixture counters themselves are exercised off the hot path too.
    assert_eq!(
        policy_rows(server.db.as_ref(), &env, &b).await.len(),
        1,
        "B keeps exactly one stored policy row"
    );
    server.shutdown().await;
}

fn zero_traffic() -> TrafficSnapshot {
    TrafficSnapshot {
        facts: 0,
        ensure: 0,
        save: 0,
        reads: 0,
        writes: 0,
    }
}

// ── 11.3 boot-upgrade / backfill ─────────────────────────────────────────────

const BACKFILL_BOTS: usize = 101;

fn backfill_id(index: usize) -> String {
    format!("backfill-{index:03}")
}

#[tokio::test]
async fn boot_backfills_101_bots_across_two_pages_and_first_admission() {
    ensure_test_secrets();
    let dir = helpers::create_temp_bots_dir();
    let db_path = dir.path().join("backfill.sqlite");
    let env = bcs::resolve_env();
    let db = fresh_db(&db_path).await;

    let mut public_ids = Vec::new();
    let mut protected_ids = Vec::new();
    for index in 0..BACKFILL_BOTS {
        let id = backfill_id(index);
        let visibility = if index % 2 == 0 { "public" } else { "protected" };
        insert_bot(db.as_ref(), &id, &env, visibility, "bot", 0).await;
        if visibility == "public" {
            public_ids.push(id);
        } else {
            protected_ids.push(id);
        }
        // Non-qualifying controls interleave but never consume a page slot.
        if index == 25 {
            insert_bot(db.as_ref(), "human_control", &env, "public", "human", 0).await;
        }
        if index == 50 {
            insert_bot(db.as_ref(), "tombstone-control", &env, "public", "bot", 1).await;
        }
        if index == 75 {
            insert_bot(db.as_ref(), "other-env-control", "prod", "public", "bot", 0).await;
        }
    }

    let (addr, task) = boot(test_config(&db_path, dir.path())).await;
    let _stop = Stop(task.abort_handle());

    // Verify completeness BEFORE any policy GET: the LIBRARY state must hold
    // every live env Bot's fact, and the first public-group admission must
    // see the same values.
    let store = Arc::new(bcs_edge_permission_store::DbBotPolicyStore::sqlite(
        db.clone(),
        env.clone(),
    ));
    let mut expected = Vec::new();
    for index in 0..BACKFILL_BOTS {
        let id = backfill_id(index);
        expected.push(bcs_service_api::types::bot_policy::BotPolicyFact {
            id,
            granted: index % 2 == 0,
        });
    }
    // The Core batches at POLICY_BATCH, exactly like every admission caller.
    let policy = bcs_edge_permission::BotPolicyCore::new(store);
    use bcs_service_api::core::bot_policy::BotPolicyCoreService;
    let facts = policy
        .facts(&expected.iter().map(|fact| fact.id.clone()).collect::<Vec<_>>())
        .await
        .expect("library facts");
    let mut facts = facts;
    facts.sort_by(|left, right| left.id.cmp(&right.id));
    assert_eq!(facts, expected, "backfill covers every live env Bot exactly once");

    // Controls are never seeded.
    assert!(policy_rows(db.as_ref(), &env, "human_control").await.is_empty());
    assert!(policy_rows(db.as_ref(), &env, "tombstone-control").await.is_empty());
    assert!(policy_rows(db.as_ref(), "prod", "other-env-control").await.is_empty());

    // A first public-group admission (application precheck + facts) agrees
    // with the library state; no authenticated GET ran.
    assert!(policy.blocking(&public_ids).await.expect("public pass").is_empty());
    let blocked = policy.blocking(&protected_ids).await.expect("protected block");
    assert_eq!(blocked.len(), protected_ids.len());
    assert_eq!(blocked, protected_ids);

    // A second boot preserves every value (idempotent conditional inserts).
    let before = policy_rows(db.as_ref(), &env, &backfill_id(0)).await;
    drop(_stop);
    task.abort();
    let _ = task.await;
    let (addr2, task2) = boot(test_config(&db_path, dir.path())).await;
    let _stop2 = Stop(task2.abort_handle());
    assert!(addr2.ip().is_loopback());
    assert_eq!(policy_rows(db.as_ref(), &env, &backfill_id(0)).await, before);
    let _ = addr;
}

#[tokio::test]
async fn boot_preserves_explicit_false_and_recovers_an_interrupted_backfill() {
    ensure_test_secrets();
    let dir = helpers::create_temp_bots_dir();
    let db_path = dir.path().join("interrupt.sqlite");
    let env = bcs::resolve_env();
    let db = fresh_db(&db_path).await;
    for index in 0..BACKFILL_BOTS {
        insert_bot(
            db.as_ref(),
            &backfill_id(index),
            &env,
            if index % 2 == 0 { "public" } else { "protected" },
            "bot",
            0,
        )
        .await;
    }

    // Model an interrupted earlier boot: the first page committed, the second
    // page never ran, and an explicitly-false public Bot must survive.
    for index in 0..100 {
        let id = backfill_id(index);
        let raw = if index == 10 {
            r#"{"allow_public_workflow_usage":false}"#
        } else if index % 2 == 0 {
            r#"{"allow_public_workflow_usage":true}"#
        } else {
            r#"{"allow_public_workflow_usage":false}"#
        };
        insert_policy(db.as_ref(), &env, &id, raw).await;
    }
    assert!(policy_rows(db.as_ref(), &env, &backfill_id(100)).await.is_empty());

    let (addr, task) = boot(test_config(&db_path, dir.path())).await;
    let _stop = Stop(task.abort_handle());
    assert!(addr.ip().is_loopback());

    // The missing second-page row is filled from its visibility, and the
    // explicit false on a public Bot is never overwritten by the seed.
    assert_eq!(
        policy_rows(db.as_ref(), &env, &backfill_id(100)).await,
        vec![r#"{"allow_public_workflow_usage":true}"#.to_string()]
    );
    assert_eq!(
        policy_rows(db.as_ref(), &env, &backfill_id(10)).await,
        vec![r#"{"allow_public_workflow_usage":false}"#.to_string()]
    );

    // A repeated boot changes nothing.
    let mut values = Vec::with_capacity(BACKFILL_BOTS);
    for index in 0..BACKFILL_BOTS {
        values.push(policy_rows(db.as_ref(), &env, &backfill_id(index)).await);
    }
    drop(_stop);
    task.abort();
    let _ = task.await;
    let (addr2, task2) = boot(test_config(&db_path, dir.path())).await;
    let _stop2 = Stop(task2.abort_handle());
    assert!(addr2.ip().is_loopback());
    for index in 0..BACKFILL_BOTS {
        assert_eq!(
            policy_rows(db.as_ref(), &env, &backfill_id(index)).await,
            values[index]
        );
    }
}

#[tokio::test]
async fn boot_fails_fast_on_corrupt_or_duplicate_policy_then_recovers() {
    ensure_test_secrets();
    let env = bcs::resolve_env();

    for (label, raw) in [
        ("corrupt-json", r#"{"allow_public_workflow_usage":"#),
        (
            "duplicate-keys",
            r#"{"allow_public_workflow_usage":true,"allow_public_workflow_usage":false}"#,
        ),
    ] {
        let dir = helpers::create_temp_bots_dir();
        let db_path = dir.path().join(format!("{label}.sqlite"));
        let db = fresh_db(&db_path).await;
        insert_bot(db.as_ref(), "bad-policy-bot", &env, "public", "bot", 0).await;
        insert_policy(db.as_ref(), &env, "bad-policy-bot", raw).await;
        let error = boot_expect_err(test_config(&db_path, dir.path())).await;
        let message = error.to_string();
        assert!(
            message.contains("bot policy"),
            "{label}: boot must fail in the bot policy startup backfill, got: {message}"
        );

        // Repair, then restart: the page re-scans from scratch and fills.
        db.execute(DbStatement::with_params(
            "DELETE FROM permission_profiles WHERE env=? AND bot_id=? AND name='bot_policy'",
            vec![DbValue::from(env.as_str()), DbValue::from("bad-policy-bot")],
        ))
        .await
        .expect("repair corrupt policy");
        let (addr, task) = boot(test_config(&db_path, dir.path())).await;
        let _stop = Stop(task.abort_handle());
        assert!(addr.ip().is_loopback());
        assert_eq!(
            policy_rows(db.as_ref(), &env, "bad-policy-bot").await,
            vec![r#"{"allow_public_workflow_usage":true}"#.to_string()]
        );
    }
}

#[tokio::test]
async fn boot_fails_when_the_last_backfill_page_cannot_write_then_recovers() {
    ensure_test_secrets();
    let dir = helpers::create_temp_bots_dir();
    let db_path = dir.path().join("last-page.sqlite");
    let env = bcs::resolve_env();
    let db = fresh_db(&db_path).await;
    for index in 0..BACKFILL_BOTS {
        insert_bot(
            db.as_ref(),
            &backfill_id(index),
            &env,
            if index % 2 == 0 { "public" } else { "protected" },
            "bot",
            0,
        )
        .await;
    }
    let last = backfill_id(100);
    db.execute(DbStatement::new(format!(
        "CREATE TRIGGER reject_last_page BEFORE INSERT ON permission_profiles \
         WHEN NEW.bot_id = '{last}' BEGIN SELECT RAISE(ABORT, 'last page write failure'); END"
    )))
    .await
    .expect("install last-page rejection trigger");

    let error = boot_expect_err(test_config(&db_path, dir.path())).await;
    assert!(
        error.to_string().contains("bot policy"),
        "last-page failure must surface as a bot policy boot failure, got: {error}"
    );
    assert!(policy_rows(db.as_ref(), &env, &last).await.is_empty());

    db.execute(DbStatement::new("DROP TRIGGER reject_last_page"))
        .await
        .expect("drop rejection trigger");
    let (addr, task) = boot(test_config(&db_path, dir.path())).await;
    let _stop = Stop(task.abort_handle());
    assert!(addr.ip().is_loopback());
    assert_eq!(
        policy_rows(db.as_ref(), &env, &last).await,
        vec![r#"{"allow_public_workflow_usage":true}"#.to_string()]
    );
}

// ── Provider same-UUID resurrection ─────────────────────────────────────────

/// A Provider Bot retired and re-registered with the same stable
/// `provider_bot_ref` is resurrected under the SAME UUID, and its old Group
/// keeps opening Sessions. The resurrected registration resets its own policy
/// row, but no Session path reads it.
#[tokio::test]
async fn provider_same_uuid_resurrection_keeps_old_group_sessions() {
    ensure_test_secrets();
    let dir = helpers::create_temp_bots_dir();
    let db_path = dir.path().join("provider-resurrect.sqlite");
    let (addr, task) = boot(test_config(&db_path, dir.path())).await;
    let _stop = Stop(task.abort_handle());
    let http = http();

    let provider = http
        .post(format!("http://{addr}/providers"))
        .header("X-Mock-User-Id", "11111111")
        .json(&json!({
            "name": "Policy resurrection provider",
            "protocol_version": "2.0",
            "auth": {"mode": "static_bearer"},
            "webhook_url": "https://example.test/policy-provider"
        }))
        .send()
        .await
        .expect("register provider");
    assert!(provider.status().is_success(), "provider: {}", provider.status());
    let provider: serde_json::Value = provider.json().await.unwrap();
    let provider_id = provider["provider_id"].as_str().unwrap().to_string();
    let provider_admin_token = provider["provider_admin_token"].as_str().unwrap().to_string();

    // Provider-management registration owns same-ref reactivation; the
    // dedicated `/register` token flow intentionally rejects an existing ID.
    let register_with = || {
        http.post(format!(
            "http://{addr}/providers/{provider_id}/bots"
        ))
        .bearer_auth(&provider_admin_token)
        .json(&json!({
            "provider_bot_ref": "survivor-ref",
            "name": "Provider Survivor",
            "owners": ["11111111"]
        }))
        .send()
    };
    let first = register_with()
        .await
        .expect("first provider registration");
    let first_status = first.status();
    let first: serde_json::Value = first.json().await.unwrap();
    assert!(first_status.is_success(), "first: {first_status} {first}");
    let provider_bot = first["bot_uuid"].as_str().unwrap().to_string();
    let first_token = first["bot_runtime_token"].as_str().unwrap().to_string();

    // A public, policy-granted participant so the Legacy Group can be formed.
    let (participant, participant_token) =
        register_owned_bot_with_token(addr, "11111111", "Survivor Partner").await;
    assert_eq!(
        patch_policy(&http, addr, "11111111", &participant, true).await.0,
        200
    );
    assert_eq!(
        set_bot_visibility(&http, addr, &participant_token, &participant, "public").await,
        200
    );

    let created = http
        .post(format!("http://{addr}/groups"))
        .bearer_auth(&first_token)
        .json(&json!({
            "driver_bot": provider_bot,
            "participants": [{"bot_uuid": participant, "role": "consultant"}],
            "group_strategy": "chat",
            "visibility": "private",
            "create_initial_session": false
        }))
        .send()
        .await
        .expect("provider group create");
    assert!(created.status().is_success(), "group: {}", created.status());
    let created: serde_json::Value = created.json().await.unwrap();
    let group_id = created["id"]
        .as_str()
        .or_else(|| created["data"]["group_id"].as_str())
        .expect("group id")
        .to_string();
    let first_session = http
        .post(format!("http://{addr}/groups/{group_id}/sessions"))
        .bearer_auth(&first_token)
        .json(&json!({}))
        .send()
        .await
        .expect("provider session");
    assert!(first_session.status().is_success(), "session: {}", first_session.status());

    // Retire the provider Bot, then re-register the same stable ref.
    let retired = http
        .delete(format!(
            "http://{addr}/providers/{provider_id}/bots/survivor-ref"
        ))
        .bearer_auth(&provider_admin_token)
        .send()
        .await
        .expect("retire provider bot");
    assert!(retired.status().is_success(), "retire: {}", retired.status());
    let retired: serde_json::Value = retired.json().await.unwrap();
    assert_eq!(retired["deleted"], true, "retirement must commit: {retired}");
    assert_eq!(retired["bot_uuid"], provider_bot);

    let second = register_with()
        .await
        .expect("resurrection registration");
    let second_status = second.status();
    let second: serde_json::Value = second.json().await.unwrap();
    assert!(second_status.is_success(), "resurrection status: {second}");
    assert_eq!(
        second["bot_uuid"], provider_bot,
        "same provider_bot_ref must resurrect the SAME UUID: {second}"
    );
    let second_token = second["bot_runtime_token"].as_str().unwrap().to_string();
    assert_ne!(second_token, first_token, "resurrection rotates the runtime token");

    // The old Group still has the same driver and still opens Sessions.
    let resumed = http
        .post(format!("http://{addr}/groups/{group_id}/sessions"))
        .bearer_auth(&second_token)
        .json(&json!({}))
        .send()
        .await
        .expect("resurrected session");
    assert!(
        resumed.status().is_success(),
        "old-group session after resurrection: {}",
        resumed.status()
    );
    let detail = get_group(&http, addr, "11111111", &group_id).await;
    assert!(
        roster(&detail).contains(&provider_bot),
        "the old Group keeps the resurrected UUID: {detail}"
    );
}
