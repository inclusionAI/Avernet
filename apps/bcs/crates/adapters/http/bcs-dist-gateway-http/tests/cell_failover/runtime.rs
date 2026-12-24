use anyhow::{Context, Result, ensure};
use async_trait::async_trait;
use axum::http::{Request, StatusCode};
use bcs_cell_runtime::{
    CellOverride, CellRoutingSource, Confirmation, Phase, RoutingPolicy, RoutingSnapshot,
    RoutingState, RoutingUpdate, ScopedCellMounts, subscribe,
    supervisor::{Exit, supervise},
};
use bcs_dist_model::{
    AgentEvent, AgentEventKind, AgentId, BackendId, CollaborationMode, Did, Digest, HolderEpoch,
    InputSeq, ModeConfigEnvelope, Payload, PrincipalId, SessionLimits, SessionSpec, SessionTarget,
    ShardId, Sid, TaskScope, TenantId, Tid, TimestampMillis,
};
use bcs_dist_store::{
    budget::SharedScanBudget,
    cell_generation::ensure_cell_generation,
    inbox::{InboxProducerConfig, StoreInboxProducer, SystemClock},
    layout::KeyLayout,
};
use bcs_service_api::application::dist_runtime::DrainOutcome;
use bcs_service_api::port::repo::distributed::{
    common::StoreError,
    inbox::{AppendAgentEvent, InboxProducerPort},
};
use bcs_store_api::{document::DocumentStorePlugin, stream::StreamStorePlugin};
use bcs_test_support::store_model::Model;
use std::{
    collections::BTreeMap, future::pending, num::NonZeroU32, ops::Bound, sync::Arc, time::Duration,
};
use tokio::{
    sync::{mpsc, watch},
    time::timeout,
};

const HOME: &str = "cell-a";
const TARGET: &str = "cell-b";
const SESSION: &str = "s0042.cell-a_fixture";
const TASK: &str = "s0042.cell-a_fixture.task";
const STEP_TIMEOUT: Duration = Duration::from_secs(5);

struct Source(watch::Receiver<Option<RoutingState>>);

#[async_trait]
impl CellRoutingSource for Source {
    async fn read(&self) -> Result<RoutingState> {
        self.0
            .borrow()
            .clone()
            .context("routing source unavailable")
    }
}

fn change(
    state: &RoutingState,
    from: &str,
    to: &str,
    phase: Phase,
    confirmation: Option<Confirmation>,
) -> RoutingUpdate {
    RoutingUpdate {
        expected_revision: state.revision,
        overrides: BTreeMap::from([(
            HOME.into(),
            CellOverride {
                from: from.into(),
                to: to.into(),
                phase,
                draining_secs: 0,
            },
        )]),
        confirmations: confirmation
            .into_iter()
            .map(|value| (HOME.into(), value))
            .collect(),
        min_gen: BTreeMap::new(),
    }
}

async fn observe(routes: &mut watch::Receiver<RoutingSnapshot>, revision: u64) -> Result<()> {
    timeout(
        STEP_TIMEOUT,
        routes.wait_for(|view| view.fresh() && view.revision() == Some(revision)),
    )
    .await??;
    Ok(())
}

enum RuntimeEvent {
    Ready(u64, StoreInboxProducer),
    Exiting(Exit),
}

async fn event(events: &mut mpsc::UnboundedReceiver<RuntimeEvent>) -> Result<RuntimeEvent> {
    timeout(STEP_TIMEOUT, events.recv())
        .await?
        .context("Cell runtime stopped unexpectedly")
}

async fn ready(
    events: &mut mpsc::UnboundedReceiver<RuntimeEvent>,
    expected: u64,
) -> Result<StoreInboxProducer> {
    let RuntimeEvent::Ready(generation, inbox) = event(events).await? else {
        anyhow::bail!("Cell runtime exited before becoming ready");
    };
    assert_eq!(generation, expected);
    Ok(inbox)
}

fn output(seq: u64) -> AppendAgentEvent {
    AppendAgentEvent {
        hop: Default::default(),
        sid: Sid(SESSION.into()),
        tid: Tid(TASK.into()),
        event: AgentEvent {
            retry_refused: false,
            did: Did(format!("{TASK}.dispatch")),
            holder_epoch: HolderEpoch(1),
            seq: InputSeq(seq),
            kind: AgentEventKind::ArtifactDelta,
            remote_event_id: None,
            payload: Payload::Inline(serde_json::json!(seq)),
        },
    }
}

fn inbox(store: &Arc<Model>, layout: &KeyLayout) -> Result<StoreInboxProducer> {
    Ok(StoreInboxProducer::new(
        Arc::new(SharedScanBudget::new(Default::default())?),
        Arc::new(bcs_dist_projection::OutputProjectionService),
        store.clone(),
        store.clone(),
        store.clone(),
        layout.clone(),
        Arc::new(SystemClock),
        InboxProducerConfig::new(BackendId("cell-fixture".into())),
    )?)
}

async fn seed_session(store: &Model, layout: &KeyLayout) -> Result<()> {
    let spec = SessionSpec {
        context_mode: bcs_dist_model::ContextMode::DownstreamAssigned, external_context_id: None,
        expires_at_ms: TimestampMillis(0),
        schema_version: 1,
        sid: Sid(SESSION.into()),
        shard: ShardId(42),
        scope: TaskScope {
            tenant: TenantId("test".into()),
            principal: PrincipalId("operator".into()),
        },
        target: SessionTarget::DirectAgent {
            agent: AgentId("fixture".into()),
        },
        mode_envelope: ModeConfigEnvelope {
            mode: CollaborationMode::StateMachine,
            mode_version: 1,
            revision: "1".into(),
            digest: Digest("fixture-mode".into()),
            payload: Payload::Inline(serde_json::json!({})),
        },
        authorized_agents: Vec::new(),
        limits: SessionLimits {
            max_queued_tasks: 4,
            task_timeout_millis: 600_000,
            max_inline_bytes: 65_536,
        },
        digest: Digest("fixture-spec".into()),
        created_at: TimestampMillis(0),
    };
    store
        .create_document(&layout.spec(&spec.sid)?, &serde_json::to_value(&spec)?)
        .await?;
    Ok(())
}

#[tokio::test]
async fn planned_takeover_moves_the_peer_and_fences_the_old_storage_generation() -> Result<()> {
    let policy = RoutingPolicy::new([HOME, TARGET])?;
    let initial = RoutingState::initial();
    let draining = policy.apply(
        &initial,
        &change(&initial, HOME, TARGET, Phase::Draining, None),
        0,
        "operator",
    )?;
    let activation = change(
        &draining,
        HOME,
        TARGET,
        Phase::Active,
        Some(Confirmation::Planned),
    );
    assert!(
        policy.apply(&initial, &activation, 1, "operator").is_err(),
        "stale revision"
    );
    let mut activation = activation;
    activation.min_gen.insert(HOME.into(), 7);
    let active = policy.apply(&draining, &activation, 1, "operator")?;
    let (authoritative, source) = watch::channel(Some(initial));
    let mut routes = subscribe(
        Arc::new(Source(source)),
        policy,
        Duration::from_millis(2500),
    );
    let (shutdown, stopping) = watch::channel(false);
    let store = Arc::new(Model::default());
    let layout = KeyLayout::new(HOME, "cell-failover")?;
    seed_session(&store, &layout).await?;
    let (home_mounts, target_mounts) = (
        Arc::new(ScopedCellMounts::default()),
        Arc::new(ScopedCellMounts::default()),
    );
    let start_site = |zone: &'static str, mounts: Arc<ScopedCellMounts<u64>>| {
        let (send, receive) = mpsc::unbounded_channel();
        let (routes, stopping, store, layout, mounts) = (
            routes.clone(),
            stopping.clone(),
            store.clone(),
            layout.clone(),
            mounts,
        );
        let worker = tokio::spawn(async move {
            supervise(zone, routes, stopping, move |process| {
                let (send, store, layout, mounts) =
                    (send.clone(), store.clone(), layout.clone(), mounts.clone());
                async move {
                    if process.cell() != HOME {
                        process.exiting().await;
                        return Ok(None);
                    }
                    let grant = process.grant();
                    let generation = ensure_cell_generation(
                        store.as_ref(),
                        &layout,
                        zone,
                        grant.revision,
                        grant.min_gen,
                        || process.writable(),
                    )
                    .await?;
                    let grant_check = process.clone();
                    let inbox = inbox(&store, &layout)?
                        .with_write_generation(generation, move || grant_check.writable());
                    mounts.mount(process.clone(), generation.get()).await;
                    send.send(RuntimeEvent::Ready(generation.get(), inbox.clone()))
                        .map_err(|_| anyhow::anyhow!("Cell event receiver dropped"))?;
                    let retire = async {
                        // Stay alive through retirement until the active routing view revokes us.
                        send.send(RuntimeEvent::Exiting(Exit::Retire)).ok();
                        pending().await
                    };
                    let roll = async {
                        send.send(RuntimeEvent::Exiting(Exit::Roll)).ok();
                        Ok(DrainOutcome::Drained)
                    };
                    let result = process.run(pending(), roll, retire).await;
                    inbox.close_writer().await;
                    mounts.clear(HOME).await;
                    result
                }
            })
            .await
        });
        (worker, receive)
    };
    let (home, mut home_events) = start_site(HOME, home_mounts.clone());
    let (target, mut target_events) = start_site(TARGET, target_mounts.clone());

    let old_inbox = ready(&mut home_events, 1).await?;
    let first = old_inbox.append_stream(output(1)).await?;
    assert!(first.token.value.starts_with("1-"));
    assert_eq!(peer(&home_mounts, HOME).await, Ok(1));
    assert_eq!(
        peer(&home_mounts, TARGET).await,
        Err(StatusCode::SERVICE_UNAVAILABLE)
    );
    assert_eq!(
        peer(&target_mounts, TARGET).await,
        Err(StatusCode::SERVICE_UNAVAILABLE)
    );

    authoritative.send_replace(Some(draining.clone()));
    observe(&mut routes, draining.revision).await?;
    assert!(matches!(
        event(&mut home_events).await?,
        RuntimeEvent::Exiting(Exit::Retire)
    ));
    assert_eq!(
        peer(&home_mounts, HOME).await,
        Err(StatusCode::SERVICE_UNAVAILABLE)
    );
    assert!(
        target_events.try_recv().is_err(),
        "draining target started prematurely"
    );

    authoritative.send_replace(Some(active.clone()));
    observe(&mut routes, active.revision).await?;
    let new_inbox = ready(&mut target_events, 7).await?;
    assert_eq!(peer(&target_mounts, TARGET).await, Ok(7));
    assert_eq!(
        peer(&home_mounts, HOME).await,
        Err(StatusCode::SERVICE_UNAVAILABLE)
    );
    // Even a stale site's local check claiming authority cannot reacquire its older CAS grant.
    assert_eq!(
        ensure_cell_generation(store.as_ref(), &layout, HOME, 0, 1, || true).await,
        Err(StoreError::NotApplied {
            code: "cell_write_fenced".into()
        }),
    );
    assert_eq!(
        ensure_cell_generation(store.as_ref(), &layout, TARGET, active.revision, 7, || true)
            .await?
            .get(),
        7,
    );
    let second = new_inbox.append_stream(output(2)).await?;
    assert!(second.token.value.starts_with("7-"));
    let fenced = Err(StoreError::NotApplied {
        code: "cell_write_fenced".into(),
    });
    assert_eq!(old_inbox.append_stream(output(3)).await, fenced);
    // A stale writer that has not yet observed the new routing view still
    // cannot insert its older explicit stream ID behind the new generation.
    let stale = inbox(&store, &layout)?.with_write_generation(std::num::NonZeroU64::MIN, || true);
    assert_eq!(stale.append_stream(output(4)).await, fenced);
    let entries = store
        .range(
            &layout.inbox(&Sid(SESSION.into()))?,
            Bound::Unbounded,
            Bound::Unbounded,
            NonZeroU32::new(3).context("range limit")?,
            false,
        )
        .await?
        .entries;
    assert_eq!(
        entries.iter().map(|row| row.id.major).collect::<Vec<_>>(),
        [1, 7]
    );

    // A rollback from the source cannot refresh the current grant. Once the last
    // accepted view expires, even the active destination must deny peer traffic.
    authoritative.send_replace(Some(draining));
    timeout(STEP_TIMEOUT, routes.wait_for(|view| !view.fresh())).await??;
    assert_eq!(
        peer(&target_mounts, TARGET).await,
        Err(StatusCode::SERVICE_UNAVAILABLE)
    );
    authoritative.send_replace(Some(active));
    ready(&mut target_events, 7).await?;
    assert_eq!(peer(&target_mounts, TARGET).await, Ok(7));

    shutdown.send_replace(true);
    assert!(matches!(
        event(&mut target_events).await?,
        RuntimeEvent::Exiting(Exit::Roll)
    ));
    for worker in [home, target] {
        ensure!(matches!(
            timeout(STEP_TIMEOUT, worker).await???,
            Some(DrainOutcome::Drained)
        ));
    }
    Ok(())
}

#[allow(clippy::expect_used, reason = "static peer request fixture")]
async fn peer(mounts: &ScopedCellMounts<u64>, zone: &str) -> Result<u64, StatusCode> {
    let request = Request::get(format!("/cells/{HOME}/zones/{zone}/status"))
        .body(())
        .expect("scoped peer request");
    mounts
        .dispatch(request, |generation, request| async move {
            assert_eq!(request.uri().path(), "/status");
            generation
        })
        .await
}
