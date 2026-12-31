use super::*;

#[derive(Clone, Copy)]
enum Fault { Timeout, ReadError, Offline }

struct Probe {
    io: Arc<RecordingIo>,
    probes: std::sync::Mutex<Vec<i64>>,
    fault_at: usize,
    fault: Fault,
}

#[async_trait]
impl ManagedDeliveryPreparationService for Probe {
    async fn is_available(&self, bot_id: &str) -> bool {
        self.try_is_available(bot_id).await.unwrap_or(false)
    }

    async fn try_is_available(&self, _: &str) -> ServiceResult<bool> {
        let index = {
            let mut probes = self.probes.lock().unwrap();
            probes.push(chrono::Utc::now().timestamp_millis());
            probes.len() - 1
        };
        if index != self.fault_at { return Ok(true); }
        match self.fault {
            Fault::Timeout => std::future::pending().await,
            Fault::ReadError => Err(ServiceError::InternalError("route store unavailable".into())),
            Fault::Offline => Ok(false),
        }
    }

    async fn prepare(&self, row: &PersistedMessageDelivery) -> ServiceResult<PreparedManagedDelivery> {
        self.io.prepare(row).await
    }

    async fn before_send(&self, row: &PersistedMessageDelivery, command: &BotDeliveryCommand) -> ServiceResult<()> {
        self.io.before_send(row, command).await
    }

    async fn prepare_abort(&self, row: &PersistedMessageDelivery) -> ServiceResult<BotAbortDeliveryCommand> {
        self.io.prepare_abort(row).await
    }
}

fn private_result() -> Result<AdmitMessageDeliveries, Box<dyn std::error::Error>> {
    let mut result = command("run-result:vote", "lane");
    result.flow_kind = DeliveryFlowKind::System;
    result.message.run_id = "vote".into();
    result.message.sender_id = "system".into();
    result.message.sender_type = SenderType::System;
    result.message.message_type = "system".into();
    result.message.visibility_domain = bcs_domain::MessageVisibilityDomain::ManagerWorker;
    result.message.owner_bot_id = Some("bot".into());
    result.message.audience = Some(bcs_domain::MessageAudience::directed(["bot".to_owned()])?);
    result.targets[0].semantic_projection_json["state_machine_run_result"] = serde_json::json!("vote");
    Ok(result)
}

#[tokio::test(start_paused = true)]
async fn idle_capacity_scan_backs_off_and_release_interrupts_the_wait()
-> Result<(), Box<dyn std::error::Error>> {
    check_capacity_polling(true, Duration::from_secs(5)).await?;
    // A 2.0 implementation runs one scan but cannot report an empty page.
    check_capacity_polling(false, Duration::from_secs(1)).await
}

async fn check_capacity_polling(reports_count: bool, idle: Duration)
-> Result<(), Box<dyn std::error::Error>> {
    use tokio::sync::mpsc;
    use tokio::time::{Instant, timeout};

    struct Scans(mpsc::UnboundedSender<usize>);
    impl bcs_service_api::application::message_delivery::DeliveryInstrumentation for Scans {
        fn operation(&self, name: &'static str, _: f64, rows: usize, success: bool) {
            if name == "capacity_batch" {
                assert!(success);
                self.0.send(rows).unwrap();
            }
        }
        fn event(&self, _: &'static str, _: &PersistedMessageDelivery) {}
    }

    async fn next_scan(scans: &mut mpsc::UnboundedReceiver<usize>, after: Duration) -> usize {
        let start = Instant::now();
        let rows = timeout(after + Duration::from_millis(10), scans.recv()).await.unwrap().unwrap();
        assert!(start.elapsed() >= after, "early capacity scan after {:?}", start.elapsed());
        rows
    }

    let (tx, mut scans) = mpsc::unbounded_channel();
    let repo = Arc::new(MemoryMessageRepo::new());
    let service = Arc::new(ManagedMessageDelivery::new(repo.clone()).with_instrumentation(Arc::new(Scans(tx))));
    let io = Arc::new(RecordingIo {
        service: service.clone(), sent: Default::default(), aborts: Default::default(),
        fail_send: false, fail_registration: false,
    });
    let mut worker = runtime(service.clone(), io);
    if !reports_count {
        worker.service = Arc::new(failing_delivery::FailingDelivery::new(service.clone()));
    }
    let tick = Duration::from_millis(100);
    worker.config.tick = tick;
    worker.config.pause_dispatch = true;
    let (stop, shutdown) = tokio::sync::watch::channel(false);
    let task = tokio::spawn(worker.run(shutdown));
    assert_eq!(next_scan(&mut scans, Duration::ZERO).await, 0);
    assert_eq!(next_scan(&mut scans, idle).await, 0);

    let holder = service.admit(command("holder", "other")).await?.deliveries.remove(0);
    let mut result = private_result()?;
    result.targets[0].max_queued = 1;
    repo.compose_run_result_transaction(Some(result), vec![], || Ok(())).await?;
    service.transition(event(&holder, Event::CancelRequested)).await?;
    assert_eq!(next_scan(&mut scans, tick).await, 1);
    // Even a deferred candidate keeps the active polling interval.
    next_scan(&mut scans, Duration::from_secs(1)).await;
    stop.send(true)?;
    task.await??;
    Ok(())
}

async fn run_case(private: bool, fault_at: usize, fault: Fault) -> Result<(), Box<dyn std::error::Error>> {
    let repo = Arc::new(MemoryMessageRepo::new());
    let service = Arc::new(ManagedMessageDelivery::new(repo.clone()));
    if private {
        repo.compose_run_result_transaction(Some(private_result()?), vec![], || Ok(())).await?;
    } else {
        service.admit(command("ordinary", "lane")).await?;
    }
    let io = Arc::new(RecordingIo {
        service: service.clone(), sent: Default::default(), aborts: Default::default(),
        fail_send: false, fail_registration: false,
    });
    let mut worker = runtime(service.clone(), io.clone());
    worker.config.io_timeout = Duration::from_millis(50);
    worker.config.tick = Duration::from_millis(20);
    let probe = Arc::new(Probe { io: io.clone(), probes: Default::default(), fault_at, fault });
    worker.preparation = probe.clone();
    let (stop, shutdown) = tokio::sync::watch::channel(false);
    let task = tokio::spawn(worker.run(shutdown));
    let held = tokio::time::timeout(Duration::from_secs(3), async {
        loop {
            let row = service.snapshot(None).await.unwrap().remove(0);
            if row.state.status != Status::Queued || row.last_error_code.is_some() { break row; }
            tokio::time::sleep(Duration::from_millis(2)).await;
        }
    }).await?;
    assert_eq!(held.attempt_no, 0);
    assert!(!held.state.may_have_been_sent);
    if private && !matches!(fault, Fault::Offline) {
        assert_eq!(held.state.status, Status::Queued);
        assert_eq!(held.last_error_code.as_deref(), Some("run_result_check_unavailable"));
        assert!(held.available_at_ms > held.updated_at_ms);
        let started = wait_submitted(&service, "run-result:vote").await?;
        assert!(probe.probes.lock().unwrap()[fault_at + 1] >= held.available_at_ms);
        assert_eq!(started.delivery_id, held.delivery_id);
        assert_eq!(started.attempt_no, 1);
        assert_eq!(started.last_error_code, None);
        assert_eq!(io.sent.lock().await.as_slice(), ["run-result:vote"]);
    } else {
        assert_eq!(held.state.status, Status::Failed);
        assert!(io.sent.lock().await.is_empty());
    }
    stop.send(true)?;
    task.await??;
    Ok(())
}

#[tokio::test]
async fn private_result_survives_availability_timeout_before_and_after_preparation()
-> Result<(), Box<dyn std::error::Error>> {
    for index in [0, 1] {
        run_case(true, index, Fault::Timeout).await?;
        run_case(true, index, Fault::ReadError).await?;
    }
    Ok(())
}

#[tokio::test]
async fn confirmed_offline_and_ordinary_delivery_keep_failure_semantics()
-> Result<(), Box<dyn std::error::Error>> {
    for index in [0, 1] {
        run_case(true, index, Fault::Offline).await?;
        run_case(false, index, Fault::ReadError).await?;
    }
    Ok(())
}
