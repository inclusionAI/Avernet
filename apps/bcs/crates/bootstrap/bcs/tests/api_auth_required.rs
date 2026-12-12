//! Server startup requires an explicit `[api.auth]` chain.
//!
//! Every server entry point must fail with `InvalidConfig` naming `api.auth`
//! BEFORE resolving secrets, creating infrastructure/database handles, running
//! migrations or listening. The raw config type, the shared parser and the
//! offline `bcs-admin` config load path keep accepting a DB-only config that
//! never starts the V1 server.

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;

use async_trait::async_trait;
use bcs::plugins::{CachePluginKind, DbPluginKind};
use bcs::{BcsConfig, BcsServer, BcsServerExtensions, InfrastructurePlugins};
use bcs_db_api::{
    DbExecuteResult, DbHealth, DbPlugin, DbResult, DbRow, DbStatement, DbTransactionStep,
    DbTransactionStepResult,
};

/// DB-only TOML a deployment/admin uses without any V1 auth section.
const DB_ONLY_CONFIG: &str = r#"
bind = "127.0.0.1"
port = 21000
bots_base_dir = "./bots"

[database]
type = "sqlite"

[database.sqlite]
path = "./bcs.db"
"#;

// ── Recording doubles ────────────────────────────────────────────────────────

static SECRET_PROVIDER_BUILDS: AtomicUsize = AtomicUsize::new(0);

fn recording_secret_build(
    _provider_config: bcs_config_api::SecretProviderConfig,
) -> futures::future::BoxFuture<
    'static,
    Result<bcs_secret_api::SecretPluginRegistration, bcs_secret_api::SecretPluginError>,
> {
    Box::pin(async move {
        SECRET_PROVIDER_BUILDS.fetch_add(1, Ordering::SeqCst);
        Ok(bcs_secret_api::SecretPluginRegistration {
            provider: "recording-api-auth-required".to_string(),
            access: Arc::new(bcs_secret_local::NoopSecretAccess),
        })
    })
}

inventory::submit! {
    bcs_secret_api::SecretPluginFactory {
        name: "recording-api-auth-required",
        build: recording_secret_build,
    }
}

#[derive(Default)]
struct RecordingDb {
    calls: AtomicUsize,
}

impl RecordingDb {
    fn calls(&self) -> usize {
        self.calls.load(Ordering::SeqCst)
    }

    /// The required-auth gate must run before ANY database touch, so every
    /// call is a contract violation and fails loudly instead of returning a
    /// plausible fake result.
    fn touched<T>(&self) -> T {
        self.calls.fetch_add(1, Ordering::SeqCst);
        panic!("DB must not be touched before the required-auth check")
    }
}

#[async_trait]
impl DbPlugin for RecordingDb {
    async fn query(&self, _statement: DbStatement) -> DbResult<Vec<DbRow>> {
        self.touched()
    }

    async fn execute(&self, _statement: DbStatement) -> DbResult<DbExecuteResult> {
        self.touched()
    }

    async fn transaction(
        &self,
        _steps: Vec<DbTransactionStep>,
    ) -> DbResult<Vec<DbTransactionStepResult>> {
        self.touched()
    }

    async fn health_check(&self) -> DbResult<DbHealth> {
        self.touched()
    }
}

fn assert_required_auth_error(error: &bcs::BcsError) {
    assert!(
        matches!(error, bcs::BcsError::InvalidConfig(_)),
        "missing [api.auth] must be an InvalidConfig startup failure, got: {error}"
    );
    assert!(
        error.to_string().contains("api.auth"),
        "the failure must name the api.auth field, got: {error}"
    );
}

// ── Negative: direct selection ───────────────────────────────────────────────

#[tokio::test]
async fn selection_rejects_missing_auth_without_secret_access() {
    let config = bcs::BcsConfig::default();
    let result = bcs::api_auth_wiring::select_v1_authentication(
        &config,
        Some(bcs::identity_wiring::memory_identity_ports().auth_session_identity),
        std::sync::Arc::new(bcs_secret_local::NoopSecretAccess),
    )
    .await;
    let error = match result {
        Err(error) => error,
        Ok(_) => panic!("missing api.auth must not select compatibility authentication"),
    };
    assert!(matches!(&error, bcs::BcsError::InvalidConfig(_)));
    assert!(error.to_string().contains("api.auth"));
}

// ── Negative: run entry points ───────────────────────────────────────────────

#[tokio::test]
async fn run_with_config_rejects_missing_auth_before_building_the_secret_provider() {
    let mut config = BcsConfig::default();
    config.secret.provider = "recording-api-auth-required".to_string();
    let builds_before = SECRET_PROVIDER_BUILDS.load(Ordering::SeqCst);

    let error = bcs::run_with_config(config)
        .await
        .expect_err("a server without [api.auth] must not start");

    assert_required_auth_error(&error);
    assert_eq!(
        SECRET_PROVIDER_BUILDS.load(Ordering::SeqCst),
        builds_before,
        "the secret provider must not be constructed before the required-auth check"
    );
}

#[tokio::test]
async fn run_with_resolved_config_rejects_missing_auth_before_listening() {
    let mut config = BcsConfig::default();
    // An unparsable bind address proves the required-auth check runs before
    // address parsing/listening: the reported error must be api.auth.
    config.bind = "not-a-socket-address".to_string();
    config.port = 0;

    let error = bcs::run_with_resolved_config(config)
        .await
        .expect_err("a server without [api.auth] must not start");

    assert_required_auth_error(&error);
}

#[tokio::test]
async fn file_loaded_config_without_auth_cannot_start_the_server() {
    let dir = tempfile::TempDir::new().expect("config dir");
    std::fs::write(dir.path().join("bcs-config.toml"), DB_ONLY_CONFIG)
        .expect("write db-only config");
    std::fs::write(dir.path().join("catalog-labels.toml"), "[labels]\n")
        .expect("write empty catalog labels");

    let config = BcsConfig::try_load_with_env(Some(&dir.path().to_path_buf()))
        .expect("the shared parser still accepts a DB-only config");
    assert!(config.api.auth.is_none());

    let error = bcs::run_with_config(config)
        .await
        .expect_err("the loaded DB-only config must not be startable");

    assert_required_auth_error(&error);
}

// ── Negative: direct constructors ────────────────────────────────────────────

#[tokio::test]
async fn new_with_storage_rejects_missing_auth_before_creating_the_database() {
    let dir = tempfile::TempDir::new().expect("temp dir");
    let db_path = dir.path().join("bcs.db");
    let mut config = BcsConfig::default();
    config.bots_base_dir = dir.path().join("bots");
    config.database.database_type = bcs::DatabaseType::Sqlite;
    config.database.sqlite.path = db_path.to_string_lossy().into_owned();

    let error = BcsServer::new_with_storage(config)
        .await
        .err()
        .expect("a server without [api.auth] must not be constructed");

    assert_required_auth_error(&error);
    assert!(
        !db_path.exists(),
        "no database handle/file may be created before the required-auth check"
    );
}

#[tokio::test]
async fn new_with_infrastructure_rejects_missing_auth_before_touching_the_db() {
    let db = Arc::new(RecordingDb::default());
    let cache: Arc<dyn bcs_cache_api::CachePlugin> =
        Arc::new(bcs_cache_local::InMemoryCachePlugin::new());
    let plugins = InfrastructurePlugins::from_parts(
        CachePluginKind::LocalMemory,
        DbPluginKind::LocalSqlite,
        cache,
        db.clone(),
    );

    let error = BcsServer::new_with_infrastructure(
        BcsConfig::default(),
        plugins,
        BcsServerExtensions::default(),
    )
    .await
    .err()
    .expect("a server without [api.auth] must not be constructed");

    assert_required_auth_error(&error);
    assert_eq!(
        db.calls(),
        0,
        "migrations/store reads must not run before the required-auth check"
    );
}

#[test]
#[should_panic(expected = "api.auth")]
fn test_utils_constructor_requires_explicit_auth() {
    let _ = BcsServer::new_allowing_private_outbound_for_tests(BcsConfig::default());
}

#[test]
#[should_panic(expected = "api.auth")]
fn public_test_utils_constructor_requires_explicit_auth() {
    let _ = BcsServer::new(BcsConfig::default());
}

#[test]
#[should_panic(expected = "api.auth is required for test server startup")]
fn secret_access_test_constructor_requires_explicit_auth() {
    let _ = BcsServer::new_with_secret_access_for_tests(
        BcsConfig::default(),
        Arc::new(bcs_secret_local::NoopSecretAccess),
    );
}

// ── Positive: parser and offline admin config loading ────────────────────────

#[test]
fn shared_parser_accepts_db_only_config_without_auth() {
    let dir = tempfile::TempDir::new().expect("config dir");
    let path = dir.path().join("bcs-config.toml");
    std::fs::write(&path, DB_ONLY_CONFIG).expect("write db-only config");
    std::fs::write(dir.path().join("catalog-labels.toml"), "[labels]\n")
        .expect("write empty catalog labels");

    let config = BcsConfig::from_file(&path).expect("DB-only config parses");
    assert!(
        config.api.auth.is_none(),
        "the raw config type keeps auth optional"
    );
    assert_eq!(config.database.database_type, bcs::DatabaseType::Sqlite);
}

#[test]
fn admin_config_dir_loader_accepts_db_only_config_without_auth() {
    // `bcs-admin db migrate` loads its config through `try_load_with_env`
    // (or `from_file`): an offline DB-only deployment has no [api.auth] and
    // must keep loading.
    let dir = tempfile::TempDir::new().expect("config dir");
    std::fs::write(dir.path().join("bcs-config.toml"), DB_ONLY_CONFIG)
        .expect("write db-only config");
    std::fs::write(dir.path().join("catalog-labels.toml"), "[labels]\n")
        .expect("write empty catalog labels");

    let config = BcsConfig::try_load_with_env(Some(&dir.path().to_path_buf()))
        .expect("the admin loader accepts a DB-only config");
    assert!(config.api.auth.is_none());
}
