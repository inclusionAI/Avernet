//! The external client can control the test peer and drive time, not edit a task or its public feed.
use anyhow::{Result, ensure};
use async_trait::async_trait;
use bcs::server::group_a2a_wiring::*;
use bcs_a2a_http::dist_agent::{A2aDistAgentClient, DistAgentResolver, ResolvedAgent};
use bcs_dist_model::*;
use bcs_dist_runner_fsm::{FsmValidator, d0_capabilities};
use bcs_dist_store::workflow_revision::DbWorkflowRevisionStore;
use bcs_service_api::{
    application::{
        dist_gateway::*,
        principal::{BotActor, CallerContext},
    },
    core::dist_fsm::FsmNodeBinding,
    port::{dist_agent::*, dist_group_agent::*, repo::distributed::node_history::PinnedHistory},
};
use bcs_test_support::store_model::Model;
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, AtomicUsize, Ordering},
    },
    time::Duration,
};
use tokio::task::JoinHandle;
// The companion runs one local Worker and Connector; a handoff outside it is never accepted.
#[derive(Default)]
struct LocalPeers;
#[async_trait]
impl bcs_service_api::port::dist_runtime::DistWorkerPeerPort for LocalPeers {
    async fn handoff(
        &self,
        _: &bcs_service_api::port::repo::distributed::ownership::MemberRecord,
        _: bcs_service_api::port::repo::distributed::ownership::HandoffRequest,
    ) -> Result<
        bcs_service_api::port::repo::distributed::ownership::HandoffOutcome,
        bcs_service_api::types::dist_runtime::RuntimeError,
    > {
        Err(bcs_service_api::types::dist_runtime::RuntimeError {
            code: "local_only".into(),
        })
    }
    async fn source_done(
        &self,
        _: &bcs_service_api::port::repo::distributed::ownership::MemberRecord,
        _: Instance,
        _: bcs_service_api::port::repo::distributed::ownership::ShardClaim,
        _: RequestId,
    ) -> Result<bool, bcs_service_api::types::dist_runtime::RuntimeError> {
        Err(bcs_service_api::types::dist_runtime::RuntimeError {
            code: "local_only".into(),
        })
    }
}
pub const GROUP: &str = "editors";
fn scope() -> TaskScope {
    TaskScope {
        tenant: TenantId("test".into()),
        principal: PrincipalId("bot:caller".into()),
    }
}
#[derive(Default)]
struct Policy(AtomicBool);
#[async_trait]
impl DistSessionAuthorizerPort for Policy {
    async fn authorize(&self, s: &TaskScope, t: &SessionTarget) -> Result<(), DirectoryError> {
        if s == &scope()
            && matches!(t,SessionTarget::Group{group} if group.0==GROUP)
            && !self.0.load(Ordering::SeqCst)
        {
            Ok(())
        } else {
            Err(DirectoryError::AccessDenied)
        }
    }
}
#[async_trait]
impl GroupGrantPolicy for Policy {
    async fn grants(&self, c: &GatewayCaller, g: &GroupId) -> GroupRoundGrants {
        let read = c.tenant == scope().tenant
            && matches!(&c.caller,CallerContext::Bot(b) if b.bot_uuid=="caller")
            && g.0 == GROUP;
        GroupRoundGrants {
            published: read && !self.0.load(Ordering::SeqCst),
            invoke: read,
            read,
            cancel: read,
        }
    }
}
struct NoDirect;
#[async_trait]
impl DistAgentResolver for NoDirect {
    async fn resolve(&self, _: &AgentId) -> Result<ResolvedAgent, String> {
        Err("group_fixture_no_direct_agent".into())
    }
}
#[derive(Default)]
struct Journal {
    started: Mutex<BTreeMap<Did, RemoteTaskRef>>,
    executions: AtomicUsize,
    finished: Mutex<BTreeSet<String>>,
    cancel: AtomicBool,
    canceled: Mutex<BTreeSet<Did>>,
}
#[async_trait]
impl DistGroupAgentClientPort for Journal {
    async fn start(
        &self,
        a: &GroupCallAuthority,
        r: StableSendRequest,
        _: PinnedHistory,
    ) -> SendOutcome {
        assert_eq!(a.binding.round.scope, scope());
        assert_eq!(a.binding.round.group.0, GROUP);
        let mut started = self.started.lock().unwrap();
        assert!(!started.contains_key(&a.dispatch), "repeated start");
        self.executions.fetch_add(1, Ordering::SeqCst);
        let remote = RemoteTaskRef {
            task_id: a.dispatch.0.clone(),
            context_id: r.context_id,
        };
        started.insert(a.dispatch.clone(), remote.clone());
        SendOutcome::Accepted {
            remote,
            events: None,
        }
    }
    async fn query(&self, a: &GroupCallAuthority, q: RemoteQuery) -> QueryOutcome {
        let Some(remote) = self.started.lock().unwrap().get(&a.dispatch).cloned() else {
            return QueryOutcome::NotFound;
        };
        assert_eq!(q, RemoteQuery::ByTask(remote.clone()));
        let n = &a.binding.source.0;
        let (status, value) = if self.cancel.load(Ordering::SeqCst)
            && self.canceled.lock().unwrap().contains(&a.dispatch)
        {
            (TaskStatus::Canceled, json!({"state":"canceled"}))
        } else if self.finished.lock().unwrap().contains(n) {
            (
                TaskStatus::Completed,
                json!({"state":"completed","artifacts":[{"artifactId":format!("{n}-answer"),"parts":[{"text":format!("answer-of-{n}")}]}]}),
            )
        } else {
            (TaskStatus::Working, json!({"state":"working"}))
        };
        QueryOutcome::Found {
            remote,
            status,
            snapshot: Payload::Inline(value),
        }
    }
    async fn cancel(
        &self,
        a: &GroupCallAuthority,
        r: &RemoteTaskRef,
        _: RequestId,
    ) -> CancelOutcome {
        assert_eq!(self.started.lock().unwrap().get(&a.dispatch), Some(r));
        self.canceled.lock().unwrap().insert(a.dispatch.clone());
        if self.cancel.load(Ordering::SeqCst) {
            CancelOutcome::ConfirmedCanceled
        } else {
            CancelOutcome::RequestAccepted
        }
    }
}
pub struct GroupHost {
    pub assembly: GroupA2aAssembly,
    catalog: Arc<DbWorkflowRevisionStore>,
    journal: Arc<Journal>,
    policy: Arc<Policy>,
    pub model: Arc<Model>,
    server: JoinHandle<()>,
    connector: JoinHandle<()>,
    _dir: tempfile::TempDir,
}
impl Drop for GroupHost {
    fn drop(&mut self) {
        self.server.abort();
        self.connector.abort();
    }
}
impl GroupHost {
    pub async fn start() -> Result<(Self, Value)> {
        let dir = tempfile::tempdir()?;
        let db = Arc::new(bcs_db_local::LocalSqliteDbPlugin::new()?);
        bcs_db_migrations::run_sqlite_migrations(&*db).await?;
        let policy = Arc::new(Policy::default());
        let catalog = Arc::new(DbWorkflowRevisionStore::new(
            db,
            Arc::new(FsmValidator),
            d0_capabilities(),
            policy.clone(),
        )?);
        publish(&catalog, false).await?;
        let model = Arc::new(Model::default());
        let journal = Arc::new(Journal::default());
        let peers = Arc::new(LocalPeers);
        let provider = GroupA2aProvider {
            kv: model.clone(),
            documents: model.clone(),
            dispatch_documents: model.clone(),
            zset: model.clone(),
            streams: model.clone(),
            leases: model.clone(),
            queue_json: model.clone(),
        };
        let host = GroupA2aHost {
            directory: catalog.clone(),
            policy: policy.clone(),
            downstream: journal.clone(),
            direct: Arc::new(A2aDistAgentClient::new(
                Arc::new(NoDirect),
                bcs_route_security::OutboundUrlGuard::new(true, false),
                None,
            )),
            peers: peers.clone(),
            connector_peers: peers,
        };
        let listener = tokio::net::TcpListener::bind(("127.0.0.1", 0)).await?;
        let base = format!("http://{}", listener.local_addr()?);
        let config = bcs::GroupA2aConfig {
            enabled: true,
            cursor_secret: Some(secrecy::Secret::new(uuid::Uuid::new_v4().to_string())),
            public_url: base.clone(),
            ..Default::default()
        };
        let assembly = assemble_inprocess(&config, provider, host, dir.path().to_owned()).await?;
        let app = assembly
            .router
            .clone()
            .layer(axum::Extension(GatewayCaller {
                tenant: scope().tenant,
                caller: CallerContext::Bot(BotActor {
                    bot_uuid: "caller".into(),
                }),
            }));
        let server = tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
        let engine = assembly.roles.connector.clone();
        let connector = tokio::spawn(async move { engine.run().await.unwrap() });
        Ok((
            Self {
                assembly,
                catalog,
                journal,
                policy,
                model,
                server,
                connector,
                _dir: dir,
            },
            json!({"url":format!("{base}{}/{GROUP}",bcs_dist_gateway_http::GROUPS_PREFIX)}),
        ))
    }
    pub fn unpublish(&self) {self.policy.0.store(true,Ordering::SeqCst);}
    pub async fn control(&self, r: &Value) -> Result<Value> {
        ensure!(
            !self.server.is_finished() && !self.connector.is_finished(),
            "group host stopped"
        );
        match r["action"].as_str() {
            Some("tick") => {
                let roles = &self.assembly.roles;
                for _ in 0..2 {
                    self.model.advance(Duration::from_millis(10));
                    roles.runtime.heartbeat().await?;
                    roles.runtime.tick().await?;
                    roles.processor.tick().await?;
                    for shard in &roles.shards {
                        roles.dispatch.reclaim_dispatch_directory(*shard).await?;
                    }
                    if let Some(s) = &roles.supervisor {
                        s.lock().await.tick().await;
                    }
                    tokio::time::sleep(Duration::from_millis(10)).await;
                }
            }
            Some("finish") => {
                let n = r["node"].as_str().unwrap_or("");
                ensure!(["research", "review"].contains(&n), "unknown node");
                self.journal.finished.lock().unwrap().insert(n.into());
            }
            Some("hold") => self.journal.finished.lock().unwrap().clear(),
            Some("confirm_cancel") => self.journal.cancel.store(true, Ordering::SeqCst),
            Some("unpublish") => self.unpublish(),
            Some("publish_research_only") => return publish(&self.catalog, true).await,
            _ => anyhow::bail!("unknown group control"),
        };
        Ok(json!({"executions":self.journal.executions.load(Ordering::SeqCst)}))
    }
}
async fn publish(c: &DbWorkflowRevisionStore, single: bool) -> Result<Value> {
    let mut graph = json!({"defaults":{"node_timeout_ms":120000},"nodes":{"research":{"kind":"bot_task","display_name":"Research","instruction":"research","transitions":{"complete":{"targets":["review"]}}},"review":{"kind":"bot_task","display_name":"Review","instruction":"review","final_output":true}}});
    if single {
        let nodes = graph["nodes"].as_object_mut().unwrap();
        nodes.remove("review");
        nodes["research"]["transitions"] = json!({});
        nodes["research"]["final_output"] = json!(true);
    }
    let bindings = graph["nodes"]
        .as_object()
        .unwrap()
        .keys()
        .map(|n| FsmNodeBinding {
            node: CorrelationKey(n.clone()),
            agent: AgentId(n.clone()),
            binding_version: BindingVersion("v1".into()),
            query_by_task: true,
            query_by_request: false,
            isolated_memory: true,
        })
        .collect::<Vec<_>>();
    let (rev, _) = c
        .publish(
            &scope(),
            &GroupId(GROUP.into()),
            "flow",
            &serde_json::from_value(graph)?,
            &bindings,
            &SessionLimits {
                max_queued_tasks: 8,
                max_task_steps: 128,
                task_timeout_millis: 240000,
                max_inline_bytes: 65536,
            },
        )
        .await?;
    Ok(json!({"revision":rev.revision,"digest":rev.digest}))
}
