//! Extracted verbatim from `server.rs`: fusion service and leader-election lifecycle wiring.
use super::*;

/// Create fusion service: bcsfuse HTTP delegation or local fallback.
pub(super) fn create_fusion_service(
    config: &BcsConfig,
) -> (
    Arc<dyn bcs_service_api::FusionCoreService>,
    Option<Arc<FuseClient>>,
) {
    if config.bcsfuse.enabled && config.bcsfuse.api_version == bcs_fuse_client::BcsFuseApiVersion::V2 {
        let client = FuseClient::new(&config.bcsfuse)
            .expect("valid BCSFuse client configuration");
        return (Arc::new(LocalFusionService::new(config.bots_base_dir.clone())), Some(Arc::new(client)));
    }
    if config.bcsfuse.enabled {
        match FuseClientService::new(&config.bcsfuse, &config.bots_base_dir) {
            Ok(svc) => {
                info!(url = %config.bcsfuse.url, "bcsfuse integration enabled");
                let shared_client = svc.client();
                (Arc::new(svc), Some(shared_client))
            }
            Err(e) => {
                warn!(error = %e, "Failed to create FuseClientService, falling back to local fusion");
                (
                    Arc::new(LocalFusionService::new(config.bots_base_dir.clone())),
                    None,
                )
            }
        }
    } else {
        (
            Arc::new(LocalFusionService::new(config.bots_base_dir.clone())),
            None,
        )
    }
}

pub(super) fn create_standalone_leader_lifecycle() -> (
    Arc<dyn LeaderElectionPort>,
    Arc<Mutex<LifecycleOrchestrator>>,
) {
    let leader = Arc::new(StandaloneLeaderElection::local());
    lifecycle_with_leader("leader_election", leader)
}

pub(super) fn create_leader_lifecycle(
    leader_election: Option<LeaderElectionRegistration>,
) -> (
    Arc<dyn LeaderElectionPort>,
    Arc<Mutex<LifecycleOrchestrator>>,
) {
    if let Some(registration) = leader_election {
        let mut lifecycle = LifecycleOrchestrator::new();
        if let Some(service) = registration.lifecycle {
            lifecycle.register("leader_election", service);
        }
        info!("Using configured leader election provider");
        return (registration.leader, Arc::new(Mutex::new(lifecycle)));
    }

    create_standalone_leader_lifecycle()
}

pub(super) async fn create_configured_leader_election(
    config: &BcsConfig,
) -> Result<Option<LeaderElectionRegistration>> {
    let Some(election) = config.leader_election.as_ref() else {
        return Ok(None);
    };
    if !election.enabled {
        return Ok(None);
    }

    let provider = election
        .provider
        .as_deref()
        .map(str::trim)
        .filter(|provider| !provider.is_empty())
        .ok_or_else(|| {
            crate::BcsError::InvalidConfig(
                "leader_election.provider is required when leader_election.enabled = true"
                    .to_string(),
            )
        })?;

    let provider_config = election
        .providers
        .get(provider)
        .cloned()
        .unwrap_or_default();

    build_registered_leader_election(config, provider, provider_config)
        .await?
        .ok_or_else(|| {
            crate::BcsError::InvalidConfig(format!(
                "leader_election provider '{provider}' is not available in this binary"
            ))
        })
        .map(Some)
}

fn lifecycle_with_leader<L>(
    name: &'static str,
    leader: Arc<L>,
) -> (
    Arc<dyn LeaderElectionPort>,
    Arc<Mutex<LifecycleOrchestrator>>,
)
where
    L: LeaderElectionPort + ServiceLifecycle + 'static,
{
    let leader_election: Arc<dyn LeaderElectionPort> = leader.clone();
    let lifecycle_service: Arc<dyn ServiceLifecycle> = leader;
    let mut lifecycle = LifecycleOrchestrator::new();
    lifecycle.register(name, lifecycle_service);
    (leader_election, Arc::new(Mutex::new(lifecycle)))
}

/// Register FuseClientLifecycle (and any other late-bound lifecycle adapters)
/// onto the orchestrator. Must run after fuse_client is constructed but
/// before BcsServer::run begins driving initialize_all/shutdown_all.
///
/// Sync helper — orchestrator is freshly built and has zero contention at
/// this point, so try_lock always succeeds. Avoids polluting the call sites
/// with async/await chains.
pub(super) fn register_late_lifecycles(
    lifecycle: &Arc<Mutex<LifecycleOrchestrator>>,
    fuse_client: Option<&Arc<FuseClient>>,
    card_changes: Option<Arc<bcs_fusion::CardChangeQueue>>,
    fuse_card_writer: Option<Arc<dyn bcs_service_api::port::FuseCardCatalogWritePort>>,
    bots: Arc<dyn BotControlPlaneRepoPort>,
    cards: Option<Arc<dyn bcs_service_api::port::repo::a2a_bot::A2aBotRepoPort>>,
    groups: Arc<dyn GroupCoreService>,
    config: &BcsConfig,
) {
    if let Some(client) = fuse_client {
        let adapter = Arc::new(bcs_fusion::FuseClientLifecycle::new(client.clone()));
        // try_lock cannot fail here: the orchestrator has just been built and
        // is not yet shared with any other task.
        let mut guard = lifecycle
            .try_lock()
            .expect("orchestrator should be uncontended at registration time");
        guard.register("fuse_client", adapter as Arc<dyn ServiceLifecycle>);
        if let Some(queue) = card_changes {
            let writer = fuse_card_writer.unwrap_or_else(|| {
                Arc::new(bcs_fusion::HttpFuseCardCatalogWritePort::new(client.clone()))
            });
            guard.register("fuse_card_sync", Arc::new(bcs_fusion::FuseCardSyncLifecycle::new(
                queue, writer, bots, cards, groups, crate::env::resolve_env(), config.bcsfuse.sync_retry_base_ms,
            )));
        }
    }
}

pub(super) fn register_channel_lifecycles(
    lifecycle: &Arc<Mutex<LifecycleOrchestrator>>,
    channel_lifecycles: &[Arc<dyn ServiceLifecycle>],
) {
    if channel_lifecycles.is_empty() {
        return;
    }
    let mut guard = lifecycle
        .try_lock()
        .expect("orchestrator should be uncontended at registration time");
    for (idx, service) in channel_lifecycles.iter().enumerate() {
        let name = match idx {
            0 => "channel_provider",
            1 => "channel_provider_1",
            2 => "channel_provider_2",
            _ => "channel_provider_extra",
        };
        guard.register(name, service.clone());
    }
}

pub(super) fn register_eventing_lifecycles(
    lifecycle: &Arc<Mutex<LifecycleOrchestrator>>,
    eventing_lifecycle: Option<&Arc<dyn ServiceLifecycle>>,
    provisioning_lifecycle: Option<&Arc<dyn ServiceLifecycle>>,
) {
    let mut guard = lifecycle
        .try_lock()
        .expect("orchestrator should be uncontended at registration time");
    if let Some(service) = eventing_lifecycle {
        guard.register("eventing", service.clone());
    }
    if let Some(service) = provisioning_lifecycle {
        guard.register("group-provisioning-reconciler", service.clone());
    }
}
#[cfg(test)]
mod fuse_card_writer_tests {
    use super::*;
    use bcs_bot_store::MemoryBotRepo;
    use std::result::Result;
    use std::time::Duration;
    use bcs_service_api::BotRepoPort;
    use bcs_service_api::port::CatalogChangePort;
    use bcs_service_api::port::fuse_card_catalog_write::{
        FuseCardCatalogWriteAck, FuseCardCatalogWriteError, FuseCardCatalogWritePort,
        FuseCardCatalogWriteRequest,
    };
    use bcs_service_api::BotCapabilities;
    use bcs_test_support::NoopGroupCoreService;
    use serde_json::{Value, json};
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    use tokio::net::TcpListener;

    #[derive(Default)]
    struct RecordingWriter {
        upserts: tokio::sync::Mutex<Vec<(String, FuseCardCatalogWriteRequest)>>,
        deletes: tokio::sync::Mutex<Vec<String>>,
    }

    #[async_trait]
    impl FuseCardCatalogWritePort for RecordingWriter {
        async fn upsert(
            &self,
            card_id: &str,
            request: FuseCardCatalogWriteRequest,
        ) -> Result<FuseCardCatalogWriteAck, FuseCardCatalogWriteError> {
            self.upserts
                .lock()
                .await
                .push((card_id.to_owned(), request));
            Ok(FuseCardCatalogWriteAck::saved(1, Value::Null))
        }

        async fn delete(
            &self,
            card_id: &str,
        ) -> Result<FuseCardCatalogWriteAck, FuseCardCatalogWriteError> {
            self.deletes.lock().await.push(card_id.to_owned());
            Ok(FuseCardCatalogWriteAck::deleted())
        }
    }

    async fn registered_agent_bots() -> (Arc<MemoryBotRepo>, Arc<bcs_fusion::CardChangeQueue>) {
        let repository = Arc::new(MemoryBotRepo::default());
        repository
            .register(
                "agent".to_owned(),
                BotCapabilities {
                    name: Some("Agent".to_owned()),
                    ..Default::default()
                },
            )
            .await
            .unwrap();
        let queue = Arc::new(bcs_fusion::CardChangeQueue::default());
        queue.agent_changed("agent");
        (repository, queue)
    }

    fn enabled_v2_config() -> BcsConfig {
        let mut config = BcsConfig::default();
        config.bcsfuse.enabled = true;
        config.bcsfuse.api_version = bcs_fuse_client::BcsFuseApiVersion::V2;
        config
    }

    async fn http_put_card_server() -> (Arc<FuseClient>, tokio::task::JoinHandle<Value>) {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let url = format!("http://{}", listener.local_addr().unwrap());
        let client = Arc::new(FuseClient::for_test_with_url(url).unwrap());
        let task = tokio::spawn(async move {
            let (mut socket, _) = listener.accept().await.unwrap();
            let mut bytes = Vec::new();
            let end = loop {
                let mut chunk = [0; 1024];
                let count = socket.read(&mut chunk).await.unwrap();
                assert!(count > 0);
                bytes.extend_from_slice(&chunk[..count]);
                if let Some(end) = bytes.windows(4).position(|value| value == b"\r\n\r\n") {
                    break end + 4;
                }
            };
            let headers = String::from_utf8(bytes[..end].to_vec()).unwrap();
            let size: usize = headers
                .lines()
                .find_map(|line| {
                    let (key, value) = line.split_once(':')?;
                    key.eq_ignore_ascii_case("content-length")
                        .then(|| value.trim().parse().unwrap())
                })
                .unwrap_or(0);
            while bytes.len() < end + size {
                let mut chunk = [0; 1024];
                let count = socket.read(&mut chunk).await.unwrap();
                bytes.extend_from_slice(&chunk[..count]);
            }
            let body: Value = serde_json::from_slice(&bytes[end..end + size]).unwrap();
            let ack = json!({"saved":true,"card_version":1,"warnings_json":[]}).to_string();
            socket
                .write_all(format!("HTTP/1.1 202 Accepted\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{ack}", ack.len()).as_bytes())
                .await
                .unwrap();
            body
        });
        (client, task)
    }

    #[tokio::test]
    async fn injected_writer_replaces_the_fuse_card_lifecycle_transport() {
        let (bots, queue) = registered_agent_bots().await;
        let writer = Arc::new(RecordingWriter::default());
        let injected: Option<Arc<dyn FuseCardCatalogWritePort>> = Some(writer.clone());
        let client = Arc::new(FuseClient::for_test_with_url("http://127.0.0.1:1").unwrap());
        let (_, lifecycle) = create_standalone_leader_lifecycle();
        register_late_lifecycles(
            &lifecycle,
            Some(&client),
            Some(queue),
            injected,
            bots.clone(),
            None,
            Arc::new(NoopGroupCoreService),
            &enabled_v2_config(),
        );
        lifecycle.lock().await.initialize_all().await.unwrap();

        let mut attempts = 0;
        while writer.upserts.lock().await.is_empty() && attempts < 100 {
            attempts += 1;
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
        let calls = writer.upserts.lock().await;
        let (id, request) = calls.first().unwrap();
        assert_eq!(id, "agent");
        assert!(request.card.get("name").is_some_and(Value::is_string));
        lifecycle.lock().await.shutdown_all().await.unwrap();
        assert!(writer.deletes.lock().await.is_empty());
    }

    #[tokio::test]
    async fn absent_writer_keeps_the_http_transport() {
        let (bots, queue) = registered_agent_bots().await;
        let (client, server) = http_put_card_server().await;
        let (_, lifecycle) = create_standalone_leader_lifecycle();
        register_late_lifecycles(
            &lifecycle,
            Some(&client),
            Some(queue),
            None,
            bots,
            None,
            Arc::new(NoopGroupCoreService),
            &enabled_v2_config(),
        );
        lifecycle.lock().await.initialize_all().await.unwrap();
        let body = tokio::time::timeout(Duration::from_secs(5), server).await.unwrap().unwrap();
        assert_eq!(body["resource_type"], json!("agent"));
        assert!(body["card"].get("name").is_some_and(Value::is_string));
        lifecycle.lock().await.shutdown_all().await.unwrap();
    }
}
