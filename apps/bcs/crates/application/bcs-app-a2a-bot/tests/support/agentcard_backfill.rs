//! Real SQLite/provider/core stack reused by the backfill application tests.
use std::sync::Arc;

use async_trait::async_trait;
use bcs_bot_store::{MemoryProviderStore, a2a::DbA2aBotStore};
use bcs_bot::{ProviderCore, core::a2a_bot::A2aBotCore};
use bcs_app_a2a_bot::{A2aBotManagement, v1::A2aApiService};
use bcs_service_api::port::CatalogChangePort;
use bcs_db_api::{
    DbError, DbExecuteResult, DbHealth, DbPlugin, DbResult, DbRow, DbStatement, DbTransactionStep,
    DbTransactionStepResult,
};
use bcs_service_api::application::v1::a2a::A2aService;
use bcs_service_api::port::a2a_card::{A2aCardPort, ValidatedA2aCard};
use bcs_service_api::types::generated_agent_card::AgentCardTemplate;
use bcs_service_api::{ProviderCredential, ProviderCredentialRepoPort, ServiceResult};
use bcs_test_support::contract::a2a_catalog_stack::{
    A2aCatalogStack, build_a2a_catalog_stack_with_template,
    build_a2a_catalog_stack_with_template_and_card_db,
};
use bcs_test_support::contract::bot_registration_chain::{RegistrationChain, registration_chain};
use serde_json::Value;

pub const TOKEN: &str = "test-token";

pub struct NoCardFetch;
#[async_trait]
impl A2aCardPort for NoCardFetch {
    async fn validate(&self, _: Value, _: bool) -> ServiceResult<ValidatedA2aCard> {
        panic!("backfill must not validate a remote Card")
    }
    async fn fetch(&self, _: &str, _: bool) -> ServiceResult<ValidatedA2aCard> {
        panic!("backfill must not fetch a remote Card")
    }
}

pub struct Fixture {
    pub chain: RegistrationChain,
    pub stack: A2aCatalogStack,
    credentials: Arc<MemoryProviderStore>,
}
impl Fixture {
    pub fn api(&self) -> &dyn A2aService {
        &self.stack.api
    }
    pub async fn seed(&self, id: &str, provider: &str, info: Option<&str>) {
        let env = bcs_config::resolve_env_str();
        self.chain.db.execute(DbStatement::with_params(
            "INSERT INTO bcs_bots (bot_uuid,env,name,provider_id,provider_bot_ref,connection_mode,bot_info) VALUES (?,?,?, ?,?,'gateway',?)",
            vec![id.into(),env.clone().into(),format!("Name {id}").into(),provider.into(),id.into(), info.into()],
        )).await.unwrap();
        self.chain.db.execute(DbStatement::with_params(
            "INSERT INTO bcs_provider_bot_bindings (bot_uuid,env,provider_id,provider_bot_ref) VALUES (?,?,?,?)",
            vec![id.into(),env.into(),provider.into(),id.into()],
        )).await.unwrap();
    }
    /// Plugin affiliation is stored on bcs_bots itself and intentionally has
    /// no gateway-only bcs_provider_bot_bindings row.
    pub async fn seed_plugin_without_gateway_binding(&self, id: &str, info: &str) {
        self.chain.db.execute(DbStatement::with_params(
            "INSERT INTO bcs_bots (bot_uuid,env,name,provider_id,provider_bot_ref,connection_mode,bot_info) VALUES (?,?,?,'provider-a',?,'plugin',?)",
            vec![id.into(),bcs_config::resolve_env_str().into(),format!("Plugin {id}").into(),id.into(),info.into()],
        )).await.unwrap();
    }
    pub async fn field(&self, id: &str, column: &str) -> Option<String> {
        assert!(
            [
                "agent_card",
                "bot_info",
                "agent_card_url",
                "catalog_labels",
                "name",
                "provider_id",
                "provider_bot_ref",
                "connection_mode",
                "visibility",
                "status",
                "user_visibility",
                "agent_code",
                "webhook_url",
                "session_token"
            ]
            .contains(&column)
        );
        let rows = self
            .chain
            .db
            .query(DbStatement::with_params(
                format!("SELECT {column} FROM bcs_bots WHERE bot_uuid=? AND env=?"),
                vec![id.into(), bcs_config::resolve_env_str().into()],
            ))
            .await
            .unwrap();
        rows.first().and_then(|row| row.get_string(column).unwrap())
    }
    pub async fn revision(&self, id: &str) -> i64 {
        let rows = self
            .chain
            .db
            .query(DbStatement::with_params(
                "SELECT agent_card_revision FROM bcs_bots WHERE bot_uuid=? AND env=?",
                vec![id.into(), bcs_config::resolve_env_str().into()],
            ))
            .await
            .unwrap();
        rows[0]
            .get_i64("agent_card_revision")
            .unwrap()
            .unwrap_or_default()
    }
}

pub async fn fixture() -> Fixture {
    fixture_with_counter(false).await.0
}

pub async fn fixture_with_counter(counted: bool) -> (Fixture, Option<Arc<CountingCardDb>>) {
    fixture_with_counter_from_chain(registration_chain().await, counted).await
}

pub async fn fixture_with_counter_from_chain(
    chain: RegistrationChain,
    counted: bool,
) -> (Fixture, Option<Arc<CountingCardDb>>) {
    // The Fuse worker reads these control-plane columns on a real publication.
    for column in [
        "task_claim_mode INTEGER DEFAULT 0",
        "task_dream_mode INTEGER DEFAULT 0",
        "friend_ext TEXT",
        "friend_check_in_strategy TEXT",
    ] {
        chain
            .db
            .execute(DbStatement::new(format!(
                "ALTER TABLE bcs_bots ADD COLUMN {column}"
            )))
            .await
            .unwrap();
    }
    let credentials = Arc::new(MemoryProviderStore::new());
    for (kind, secret) in [
        ("provider_admin", TOKEN),
        ("downlink_bcs_to_provider", "runtime-only-test"),
    ] {
        credentials
            .insert_credential(ProviderCredential {
                provider_id: "provider-a".into(),
                credential_kind: kind.into(),
                secret_value: secret.into(),
                disabled: false,
                created_at: 0,
                updated_at: 0,
            })
            .await
            .unwrap();
    }
    let template = AgentCardTemplate::new("https://runtime.example.test/a2a/agents/{bot_id}".into(), "https://example.org/a2a/rpc".into()).unwrap();
    let counter = counted.then(|| Arc::new(CountingCardDb::new(chain.db.clone())));
    let stack = if let Some(counter) = &counter {
        build_a2a_catalog_stack_with_template_and_card_db(
            &chain,
            credentials.clone(),
            Arc::new(NoCardFetch),
            template,
            counter.clone(),
        )
    } else {
        build_a2a_catalog_stack_with_template(&chain, credentials.clone(), Arc::new(NoCardFetch), template)
    };
    (Fixture { chain, stack, credentials }, counter)
}

/// An observation port at the real Core's post-commit notification boundary.
/// It forwards to the production coalescing queue; notifications, unlike
/// network PUTs, must happen once per successfully committed item.
pub struct ObservedChanges {
    delegate: Arc<dyn CatalogChangePort>,
    events: std::sync::Mutex<Vec<String>>,
    abort_on_nth: std::sync::Mutex<Option<(usize, tokio::task::AbortHandle)>>,
}
impl ObservedChanges {
    pub fn events(&self) -> Vec<String> { self.events.lock().unwrap().clone() }
    pub fn abort_on(&self, nth: usize, handle: tokio::task::AbortHandle) {
        *self.abort_on_nth.lock().unwrap() = Some((nth, handle));
    }
}
impl CatalogChangePort for ObservedChanges {
    fn agent_changed(&self, id: &str) {
        let count = {
            let mut events = self.events.lock().unwrap();
            events.push(id.to_owned());
            events.len()
        };
        self.delegate.agent_changed(id);
        let mut abort = self.abort_on_nth.lock().unwrap();
        if abort.as_ref().is_some_and(|(nth, _)| *nth == count) {
            abort.take().unwrap().1.abort();
        }
    }
    fn group_changed(&self, id: &str) { self.delegate.group_changed(id); }
}

/// Recompose the actual Provider Core + SQLite Card store + A2A Bot Core for
/// post-commit observation; the existing shared contract fixture still owns
/// the DB, credentials and Fuse queue, with no mock Core or altered store.
pub fn observed_api(f: &Fixture, card_db: Option<Arc<dyn DbPlugin>>) -> (A2aApiService, Arc<ObservedChanges>) {
    let changes = Arc::new(ObservedChanges {
        delegate: f.stack.queue.clone(), events: Default::default(), abort_on_nth: Default::default(),
    });
    let providers = Arc::new(ProviderCore::new(
        f.chain.provider_repo.clone(), f.credentials.clone(), f.chain.provider_repo.clone(),
        f.chain.registry_core.clone(),
    ).with_bot_provider_repo(f.chain.provider_repo.clone()));
    let cards = Arc::new(DbA2aBotStore::sqlite(
        card_db.unwrap_or_else(|| f.chain.db.clone()), bcs_config::resolve_env_str(),
    ).with_registry(&f.chain.bot_repo));
    let core = Arc::new(A2aBotCore::new(cards, f.chain.provider_repo.clone())
        .with_catalog_changes(Some(changes.clone())));
    let service = A2aBotManagement::new(providers, core, Arc::new(NoCardFetch))
        .with_agent_card_template(Some(AgentCardTemplate::new("https://runtime.example.test/a2a/agents/{bot_id}".into(), "https://example.org/a2a/rpc".into()).unwrap()));
    (A2aApiService::new(Arc::new(service)), changes)
}

/// Observes only the real Card store's SQL; setup/seed, Provider auth, and
/// independent test assertions intentionally bypass this counted port.
pub struct CountingCardDb {
    inner: Arc<dyn DbPlugin>,
    pub reads: std::sync::atomic::AtomicUsize,
    pub writes: std::sync::atomic::AtomicUsize,
    /// 1-based write attempt to fail before it reaches SQLite; zero disables injection.
    pub fail_write_at: std::sync::atomic::AtomicUsize,
    pub transactions: std::sync::atomic::AtomicUsize,
    active: std::sync::atomic::AtomicUsize,
    pub peak: std::sync::atomic::AtomicUsize,
    pub statements: std::sync::Mutex<Vec<String>>,
}
impl CountingCardDb {
    fn new(inner: Arc<dyn DbPlugin>) -> Self {
        Self {
            inner,
            reads: Default::default(),
            writes: Default::default(),
            fail_write_at: Default::default(),
            transactions: Default::default(),
            active: Default::default(),
            peak: Default::default(),
            statements: Default::default(),
        }
    }
    fn enter(&self, sql: &str) {
        use std::sync::atomic::Ordering::SeqCst;
        self.statements.lock().unwrap().push(sql.to_owned());
        self.peak
            .fetch_max(self.active.fetch_add(1, SeqCst) + 1, SeqCst);
    }
    fn leave(&self) {
        self.active
            .fetch_sub(1, std::sync::atomic::Ordering::SeqCst);
    }
}
#[async_trait]
impl DbPlugin for CountingCardDb {
    async fn query(&self, statement: DbStatement) -> DbResult<Vec<DbRow>> {
        use std::sync::atomic::Ordering::SeqCst;
        self.reads.fetch_add(1, SeqCst);
        self.enter(statement.sql());
        let result = self.inner.query(statement).await;
        self.leave();
        result
    }
    async fn execute(&self, statement: DbStatement) -> DbResult<DbExecuteResult> {
        use std::sync::atomic::Ordering::SeqCst;
        let attempt = self.writes.fetch_add(1, SeqCst) + 1;
        self.enter(statement.sql());
        let result = if self.fail_write_at.load(SeqCst) == attempt {
            Err(DbError::Backend("injected Card write failure".into()))
        } else {
            self.inner.execute(statement).await
        };
        self.leave();
        result
    }
    async fn transaction(
        &self,
        steps: Vec<DbTransactionStep>,
    ) -> DbResult<Vec<DbTransactionStepResult>> {
        self.transactions
            .fetch_add(1, std::sync::atomic::Ordering::SeqCst);
        self.inner.transaction(steps).await
    }
    async fn health_check(&self) -> DbResult<DbHealth> {
        self.inner.health_check().await
    }
}

/// Timing spy exercises the actual app loop and token auth; only the Core's
/// one-item DB commit is replaced, so no 1000-row SQL test or real 50s delay.
#[derive(Default)]
pub struct TimingCore {
    pub visited: std::sync::Mutex<Vec<String>>,
    active: std::sync::atomic::AtomicUsize,
    pub peak: std::sync::atomic::AtomicUsize,
}
#[async_trait]
impl bcs_service_api::core::a2a_bot::A2aBotCoreService for TimingCore {
    async fn generate_card(
        &self,
        provider: &str,
        bot: &str,
        _: &AgentCardTemplate,
    ) -> ServiceResult<()> {
        use std::sync::atomic::Ordering::SeqCst;
        assert_eq!(provider, "provider-a");
        let count = self.active.fetch_add(1, SeqCst) + 1;
        self.peak.fetch_max(count, SeqCst);
        self.visited.lock().unwrap().push(bot.into());
        tokio::task::yield_now().await;
        self.active.fetch_sub(1, SeqCst);
        if bot.starts_with("fail") {
            return Err(bcs_service_api::ServiceError::BotNotFound(bot.into()));
        }
        Ok(())
    }
    async fn cards_for_bots(
        &self,
        _: &[String],
    ) -> ServiceResult<std::collections::BTreeMap<String, Value>> {
        unreachable!()
    }
    async fn discovery_cards(
        &self,
        _: &[String],
        _: Option<&str>,
        _: &[String],
    ) -> ServiceResult<std::collections::BTreeMap<String, Option<Value>>> {
        unreachable!()
    }
    async fn provider_binding(
        &self,
        _: &str,
        _: &str,
    ) -> ServiceResult<bcs_service_api::bot_provider::BotProviderRecord> {
        unreachable!()
    }
    async fn get_card(
        &self,
        _: &str,
    ) -> ServiceResult<Option<bcs_service_api::port::repo::a2a_bot::A2aBotRecord>> {
        unreachable!()
    }
    async fn get_by_name(
        &self,
        _: &str,
        _: &str,
    ) -> ServiceResult<Option<bcs_service_api::port::repo::a2a_bot::A2aBotRecord>> {
        unreachable!()
    }
    async fn get_by_provider_ref(
        &self,
        _: &str,
        _: &str,
    ) -> ServiceResult<Option<bcs_service_api::port::repo::a2a_bot::A2aBotRecord>> {
        unreachable!()
    }
    async fn refreshable_cards(
        &self,
        _: Option<&str>,
        _: u32,
    ) -> ServiceResult<Vec<bcs_service_api::port::repo::a2a_bot::A2aBotRecord>> {
        unreachable!()
    }
    async fn replace_card(
        &self,
        _: bcs_service_api::port::repo::a2a_bot::A2aBotRecord,
    ) -> ServiceResult<bcs_service_api::port::repo::a2a_bot::A2aBotRecord> {
        unreachable!()
    }
    async fn synchronize_card_projection(
        &self,
        _: &bcs_service_api::port::repo::a2a_bot::A2aBotRecord,
    ) -> ServiceResult<()> {
        unreachable!()
    }
    async fn commit_card(
        &self,
        _: bcs_service_api::port::repo::a2a_bot::A2aBotRecord,
        _: u64,
    ) -> ServiceResult<bcs_service_api::port::repo::a2a_bot::A2aBotRecord> {
        unreachable!()
    }
}

pub async fn timed_fixture() -> (A2aBotManagement, Arc<TimingCore>) {
    let chain = registration_chain().await;
    let credentials = Arc::new(MemoryProviderStore::new());
    credentials
        .insert_credential(ProviderCredential {
            provider_id: "provider-a".into(),
            credential_kind: "provider_admin".into(),
            secret_value: TOKEN.into(),
            disabled: false,
            created_at: 0,
            updated_at: 0,
        })
        .await
        .unwrap();
    let providers = Arc::new(ProviderCore::new(
        chain.provider_repo.clone(),
        credentials,
        chain.provider_repo.clone(),
        chain.registry_core.clone(),
    ));
    let core = Arc::new(TimingCore::default());
    let service =
        A2aBotManagement::new(providers, core.clone(), Arc::new(NoCardFetch))
            .with_agent_card_template(Some(
                AgentCardTemplate::new("https://runtime.example.test/a2a/agents/{bot_id}".into(), "https://example.org/a2a/rpc".into()).unwrap(),
            ));
    (service, core)
}

/// Minimal local HTTP Fuse v2 probe: each accepted PUT is delivered separately
/// to the receiver, rather than observing only the queue's coalesced final state.
pub async fn fuse_probe() -> (String, tokio::sync::mpsc::UnboundedReceiver<Value>, tokio::task::JoinHandle<()>) {
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap().to_string();
    let (tx, rx) = tokio::sync::mpsc::unbounded_channel();
    let task = tokio::spawn(async move {
        while let Ok((mut stream, _)) = listener.accept().await {
            let tx = tx.clone();
            tokio::spawn(async move {
                let mut request = Vec::new();
                let mut buf = [0u8; 4096];
                let header_end = loop {
                    let n = stream.read(&mut buf).await.unwrap();
                    assert!(n > 0, "Fuse client closed before request body");
                    request.extend_from_slice(&buf[..n]);
                    if let Some(i) = request.windows(4).position(|w| w == b"\r\n\r\n") {
                        break i + 4;
                    }
                    assert!(request.len() < 64 * 1024);
                };
                let headers = std::str::from_utf8(&request[..header_end]).unwrap();
                assert!(headers.starts_with("PUT /api/v2/agent-cards/"), "{headers}");
                let len: usize = headers.lines().find_map(|line| {
                    line.split_once(':').filter(|(key, _)| key.eq_ignore_ascii_case("content-length"))
                        .map(|(_, value)| value.trim().parse().unwrap())
                }).expect("Content-Length");
                while request.len() - header_end < len {
                    let n = stream.read(&mut buf).await.unwrap();
                    assert!(n > 0);
                    request.extend_from_slice(&buf[..n]);
                }
                let body: Value = serde_json::from_slice(&request[header_end..header_end + len]).unwrap();
                tx.send(body).unwrap();
                let response = b"HTTP/1.1 202 Accepted\r\nContent-Type: application/json\r\nContent-Length: 31\r\nConnection: close\r\n\r\n{\"saved\":true,\"card_version\":1}";
                stream.write_all(response).await.unwrap();
            });
        }
    });
    (addr, rx, task)
}
