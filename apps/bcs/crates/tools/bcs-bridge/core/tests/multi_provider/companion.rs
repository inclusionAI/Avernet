use std::{path::PathBuf, sync::Arc, time::Duration};

use bcs_bridge_core::{
    config::BridgeConfig,
    engine::{Engine, EngineFactory, EngineRegistry, TurnError, TurnOutcome, TurnRequest},
    service::{serve_bridge_managed_with_services, ExtraService, PreparedService, ServiceContext},
    status::BridgeStatus,
};
use bcs_protocol::stream::StreamEvent;
use tokio::{sync::{mpsc, oneshot, Notify}, time::timeout};
use tokio_util::sync::CancellationToken;

use super::config;

const DEADLINE: Duration = Duration::from_secs(5);

struct PausedCompanion {
    context: mpsc::Sender<ServiceContext>,
    resume: Arc<Notify>,
    stopped: Arc<Notify>,
}

#[async_trait::async_trait]
impl ExtraService for PausedCompanion {
    async fn prepare(&self, ctx: ServiceContext) -> anyhow::Result<Option<Box<dyn PreparedService>>> {
        self.context.send(ctx).await.expect("test is waiting for the provider context");
        self.resume.notified().await;
        Ok(Some(Box::new(RunningCompanion(self.stopped.clone()))))
    }
}

struct RunningCompanion(Arc<Notify>);

#[async_trait::async_trait]
impl PreparedService for RunningCompanion {
    async fn run(self: Box<Self>, shutdown: CancellationToken) -> anyhow::Result<()> {
        shutdown.cancelled().await;
        self.0.notify_one();
        Ok(())
    }
}

#[tokio::test]
async fn companion_prepares_before_ready_and_stops_with_the_providers() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("bridge.toml");
    let bridge = BridgeConfig::new(vec![config(dir.path(), "gateway", None)]).unwrap()
        .with_config_path(path.clone()).with_extension("example", "marker".into());
    let (context, mut received) = mpsc::channel(1);
    let resume = Arc::new(Notify::new());
    let stopped = Arc::new(Notify::new());
    let companion = PausedCompanion { context, resume: resume.clone(), stopped: stopped.clone() };
    let (ready, mut initialized) = oneshot::channel();
    let shutdown = CancellationToken::new();
    let stop = shutdown.clone();
    let task = tokio::spawn(async move {
        serve_bridge_managed_with_services(bridge, &EngineRegistry::builtin(), stop, Some(ready),
            BridgeStatus::default(), &[Arc::new(companion)]).await
    });

    let ctx = timeout(DEADLINE, received.recv()).await.unwrap().unwrap();
    assert_eq!(ctx.config_path.as_deref(), Some(path.as_path()));
    assert_eq!(ctx.extensions["example"].as_str(), Some("marker"));
    assert_eq!(ctx.providers.len(), 1);
    assert_eq!(ctx.providers[0].config.provider_id, "gateway");
    assert!(ctx.providers[0].engine("same").is_some());
    assert_eq!(initialized.try_recv(), Err(oneshot::error::TryRecvError::Empty));

    resume.notify_one();
    timeout(DEADLINE, initialized).await.unwrap().unwrap();
    assert_eq!(ctx.status.snapshot()[0].state, "listening");
    shutdown.cancel();
    timeout(DEADLINE, task).await.unwrap().unwrap().unwrap();
    timeout(DEADLINE, stopped.notified()).await.expect("companion observed shutdown");
    assert_eq!(ctx.status.snapshot()[0].state, "stopped");
}

struct DisabledCompanion;

#[async_trait::async_trait]
impl ExtraService for DisabledCompanion {
    async fn prepare(&self, _: ServiceContext) -> anyhow::Result<Option<Box<dyn PreparedService>>> {
        Ok(None)
    }
}

#[tokio::test]
async fn skipped_companion_does_not_prevent_provider_readiness() {
    let dir = tempfile::tempdir().unwrap();
    let bridge = BridgeConfig::new(vec![config(dir.path(), "gateway", None)]).unwrap();
    let (ready, initialized) = oneshot::channel();
    let shutdown = CancellationToken::new();
    let stop = shutdown.clone();
    let status = BridgeStatus::default();
    let observed = status.clone();
    let task = tokio::spawn(async move {
        serve_bridge_managed_with_services(bridge, &EngineRegistry::builtin(), stop, Some(ready),
            status, &[Arc::new(DisabledCompanion)]).await
    });
    timeout(DEADLINE, initialized).await.unwrap().unwrap();
    assert_eq!(observed.snapshot()[0].state, "listening");
    shutdown.cancel();
    timeout(DEADLINE, task).await.unwrap().unwrap().unwrap();
}

struct FailingCompanion;

#[async_trait::async_trait]
impl ExtraService for FailingCompanion {
    async fn prepare(&self, _: ServiceContext) -> anyhow::Result<Option<Box<dyn PreparedService>>> {
        anyhow::bail!("companion could not prepare")
    }
}

struct ShutdownProbe(CancellationToken);

impl EngineFactory for ShutdownProbe {
    fn id(&self) -> &str { "probe" }
    fn default_bin(&self) -> &str { "" }
    fn requires_bin(&self) -> bool { false }
    fn build(&self, _: PathBuf, _: &toml::Table) -> Result<Arc<dyn Engine>, String> {
        Ok(Arc::new(Self(self.0.clone())))
    }
}

#[async_trait::async_trait]
impl Engine for ShutdownProbe {
    async fn shutdown(&self) { self.0.cancel(); }
    async fn run_turn(&self, _: TurnRequest, _: mpsc::Sender<StreamEvent>, _: CancellationToken) -> Result<TurnOutcome, TurnError> {
        panic!("a failed startup must not start a turn")
    }
}

#[tokio::test]
async fn companion_prepare_failure_shuts_down_initialized_engine_without_reporting_ready() {
    let dir = tempfile::tempdir().unwrap();
    let mut provider = config(dir.path(), "gateway", None);
    provider.bots[0].engine = "probe".into();
    let bridge = BridgeConfig::new(vec![provider]).unwrap();
    let stopped = CancellationToken::new();
    let mut engines = EngineRegistry::new();
    engines.register(ShutdownProbe(stopped.clone()));
    let (ready, initialized) = oneshot::channel();
    let result = timeout(DEADLINE, serve_bridge_managed_with_services(bridge, &engines,
        CancellationToken::new(), Some(ready), BridgeStatus::default(), &[Arc::new(FailingCompanion)])).await.unwrap();
    assert_eq!(result.unwrap_err().to_string(), "companion could not prepare");
    assert!(initialized.await.is_err(), "bridge reported ready after a prepare failure");
    assert!(stopped.is_cancelled(), "engine was not shut down on prepare failure");
}
