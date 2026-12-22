use super::*;
use bcs_domain::message_delivery::DeliveryWaitReason;
use std::sync::atomic::{AtomicBool, Ordering};

#[derive(Clone, Copy, Debug)]
enum PreparationFault {
    LostConnection,
    DisconnectedAfterPin,
    Rejected,
}

struct AvailabilityPreparation {
    fault: std::sync::Mutex<Option<PreparationFault>>,
    inner: Arc<RecordingIo>,
    available: Arc<AtomicBool>,
}

#[async_trait]
impl ManagedDeliveryPreparationService for AvailabilityPreparation {
    async fn is_available(&self, _: &str) -> bool {
        self.available.load(Ordering::SeqCst)
    }

    async fn prepare(
        &self,
        row: &PersistedMessageDelivery,
    ) -> ServiceResult<PreparedManagedDelivery> {
        let fault = self.fault.lock().unwrap().take();
        if let Some(fault) = fault {
            self.available.store(false, Ordering::SeqCst);
            match fault {
                PreparationFault::LostConnection => return Err(ServiceError::BotNotConnected(row.target_bot_id.clone())),
                PreparationFault::Rejected => return Err(ServiceError::InternalError("invalid session".into())),
                PreparationFault::DisconnectedAfterPin => {}
            }
        }
        self.inner.prepare(row).await
    }

    async fn before_send(
        &self,
        row: &PersistedMessageDelivery,
        command: &BotDeliveryCommand,
    ) -> ServiceResult<()> {
        self.inner.before_send(row, command).await
    }

    async fn prepare_abort(
        &self,
        row: &PersistedMessageDelivery,
    ) -> ServiceResult<BotAbortDeliveryCommand> {
        self.inner.prepare_abort(row).await
    }
}

#[tokio::test]
async fn startup_recovery_grace_bridges_reconnect_but_does_not_queue_offline_bots(
) -> Result<(), Box<dyn std::error::Error>> {
    let service = Arc::new(ManagedMessageDelivery::new(Arc::new(MemoryMessageRepo::new())));
    service.admit(command("reconnect", "lane")).await?;
    let (mut worker, io, available) = offline_worker(service.clone(), None);
    worker.config.startup_recovery_grace = Duration::from_millis(200);
    let (stop, shutdown) = tokio::sync::watch::channel(false);
    let task = tokio::spawn(worker.run(shutdown));
    tokio::time::timeout(Duration::from_secs(1), async {
        loop {
            let row = service.snapshot(None).await.unwrap().remove(0);
            if row.wait_reason == Some(DeliveryWaitReason::BotOffline) {
                break;
            }
            tokio::time::sleep(Duration::from_millis(1)).await;
        }
    })
    .await?;
    available.store(true, Ordering::SeqCst);
    wait_status(&service, "reconnect", Status::Dispatching).await?;
    assert_eq!(io.sent.lock().await.as_slice(), ["reconnect"]);
    stop.send(true)?;
    task.await??;

    let service = Arc::new(ManagedMessageDelivery::new(Arc::new(MemoryMessageRepo::new())));
    service.admit(command("offline", "lane")).await?;
    let (mut worker, io, _) = offline_worker(service.clone(), None);
    worker.config.startup_recovery_grace = Duration::from_millis(10);
    let (stop, shutdown) = tokio::sync::watch::channel(false);
    let task = tokio::spawn(worker.run(shutdown));
    let failed = wait_status(&service, "offline", Status::Failed).await?;
    assert!(!failed.state.may_have_been_sent);
    assert_eq!(failed.attempt_no, 0);
    assert!(io.sent.lock().await.is_empty());
    stop.send(true)?;
    task.await??;
    Ok(())
}

fn private_result() -> AdmitMessageDeliveries {
    let mut input = command("run-result:private", "result-lane");
    // Old source, fresh admission (e.g. a recovered handoff).
    input.now_ms = chrono::Utc::now().timestamp_millis();
    input.message.sender_id = bcs_domain::BCS_STATE_MACHINE_MESSAGE_SENDER.into();
    input.message.sender_type = SenderType::System;
    input.message.message_type = "run_result".into();
    input.message.run_id = "private".into();
    input.message.visibility_domain = bcs_domain::MessageVisibilityDomain::StateMachine;
    input.message.audience = Some(bcs_domain::MessageAudience::directed(["bot"]).unwrap());
    input.message.owner_bot_id = Some("bot".into());
    input.targets[0].semantic_projection_json["run_result"] = true.into();
    input
}

fn offline_worker(
    service: Arc<ManagedMessageDelivery>,
    fault: Option<PreparationFault>,
) -> (DeliveryRuntime, Arc<RecordingIo>, Arc<AtomicBool>) {
    let io = Arc::new(RecordingIo {
        service: service.clone(),
        sent: Default::default(),
        aborts: Default::default(),
        fail_send: false,
        fail_registration: false,
    });
    let available = Arc::new(AtomicBool::new(fault.is_some()));
    let mut worker = runtime(service, io.clone());
    worker.preparation = Arc::new(AvailabilityPreparation {
        fault: std::sync::Mutex::new(fault),
        inner: io.clone(),
        available: available.clone(),
    });
    assert!(worker.config.startup_recovery_grace.is_zero());
    (worker, io, available)
}

#[tokio::test]
async fn private_result_waits_for_creator_and_sends_original_once()
-> Result<(), Box<dyn std::error::Error>> {
    for fault in [None, Some(PreparationFault::LostConnection), Some(PreparationFault::DisconnectedAfterPin)] {
        let service = Arc::new(ManagedMessageDelivery::new(Arc::new(MemoryMessageRepo::new())));
        let result = service.admit(private_result()).await?.deliveries.remove(0);
        let (worker, io, available) = offline_worker(service.clone(), fault);
        let (stop, shutdown) = tokio::sync::watch::channel(false);
        let task = tokio::spawn(worker.run(shutdown));
        let queued = tokio::time::timeout(Duration::from_secs(2), async {
            loop {
                let row = service.snapshot(None).await.unwrap().remove(0);
                assert_eq!(row.state.status, Status::Queued, "{fault:?}");
                if row.wait_reason == Some(DeliveryWaitReason::BotOffline) { break row; }
                tokio::time::sleep(Duration::from_millis(2)).await;
            }
        }).await?;
        assert_eq!(queued.delivery_id, result.delivery_id);
        assert_eq!(queued.attempt_no, 0);
        assert!(!queued.state.may_have_been_sent);
        assert!(queued.send_started_at_ms.is_none());
        assert!(io.sent.lock().await.is_empty());
        // Another session of the same Bot has no private reconnect window.
        let mut ordinary = command("ordinary", "ordinary-lane");
        ordinary.now_ms = chrono::Utc::now().timestamp_millis();
        service.admit(ordinary).await?;
        wait_status(&service, "ordinary", Status::Failed).await?;
        assert_eq!(service.active_count("bot").await?, 0);
        available.store(true, Ordering::SeqCst);
        let sent = wait_status(&service, &result.source_message_id, Status::Dispatching).await?;
        assert_eq!(sent.delivery_id, result.delivery_id);
        assert_eq!(sent.attempt_no, 1);
        tokio::time::timeout(Duration::from_secs(2), async {
            while io.sent.lock().await.is_empty() { tokio::task::yield_now().await; }
        }).await?;
        stop.send(true)?;
        task.await??;
        assert_eq!(io.sent.lock().await.as_slice(), [result.source_message_id]);
    }
    Ok(())
}

#[tokio::test]
async fn private_result_wait_is_bounded_by_admission_age_and_queue_ttl()
-> Result<(), Box<dyn std::error::Error>> {
    for (age, ttl, expected) in [(15_000, None, Status::Failed), (0, Some(100), Status::Expired)] {
        let service = Arc::new(ManagedMessageDelivery::new(Arc::new(MemoryMessageRepo::new())));
        let mut input = private_result();
        input.now_ms -= age;
        input.expire_at_ms = ttl.map(|ms| input.now_ms + ms);
        let result = service.admit(input).await?.deliveries.remove(0);
        let (worker, io, _) = offline_worker(service.clone(), None);
        let (stop, shutdown) = tokio::sync::watch::channel(false);
        let task = tokio::spawn(worker.run(shutdown));
        let row = wait_status(&service, &result.source_message_id, expected).await?;
        assert_eq!(row.attempt_no, 0);
        assert!(!row.state.may_have_been_sent);
        assert!(io.sent.lock().await.is_empty());
        stop.send(true)?;
        task.await??;
    }
    Ok(())
}

#[tokio::test]
async fn private_result_preparation_rejection_is_not_a_disconnect()
-> Result<(), Box<dyn std::error::Error>> {
    let service = Arc::new(ManagedMessageDelivery::new(Arc::new(MemoryMessageRepo::new())));
    let result = service.admit(private_result()).await?.deliveries.remove(0);
    let (worker, io, _) = offline_worker(service.clone(), Some(PreparationFault::Rejected));
    let (stop, shutdown) = tokio::sync::watch::channel(false);
    let task = tokio::spawn(worker.run(shutdown));
    let failed = wait_status(&service, &result.source_message_id, Status::Failed).await?;
    assert_eq!(failed.attempt_no, 0);
    assert!(io.sent.lock().await.is_empty());
    stop.send(true)?;
    task.await??;
    Ok(())
}

#[tokio::test]
async fn offline_page_batches_private_and_ordinary_heads_without_resetting_the_wait()
-> Result<(), Box<dyn std::error::Error>> {
    #[derive(Default)]
    struct Lookups(std::sync::Mutex<Vec<usize>>);
    impl bcs_service_api::application::message_delivery::DeliveryInstrumentation for Lookups {
        fn operation(&self, name: &'static str, _: f64, count: usize, _: bool) {
            if name == "lookup" { self.0.lock().unwrap().push(count); }
        }
        fn event(&self, _: &'static str, _: &PersistedMessageDelivery) {}
    }
    let lookups = Arc::new(Lookups::default());
    let service = Arc::new(ManagedMessageDelivery::new(Arc::new(MemoryMessageRepo::new()))
        .with_instrumentation(lookups.clone()));
    let private = service.admit(private_result()).await?.deliveries.remove(0);
    // Seven other sessions share the first page. The eighth is on the next page.
    for lane in ["a", "b", "c", "d", "e", "f", "g", "z"] {
        let mut ordinary = command(lane, lane);
        ordinary.now_ms = private.created_at_ms;
        service.admit(ordinary).await?;
    }
    let (worker, io, _) = offline_worker(service.clone(), None);
    let (stop, shutdown) = tokio::sync::watch::channel(false);
    let task = tokio::spawn(worker.run(shutdown));
    wait_status(&service, "z", Status::Failed).await?;
    tokio::time::timeout(Duration::from_secs(2), async {
        while lookups.0.lock().unwrap().len() < 4 {
            tokio::time::sleep(Duration::from_millis(2)).await;
        }
    }).await?;
    stop.send(true)?;
    task.await??;
    assert_eq!(&lookups.0.lock().unwrap()[..4], &[8, 1, 1, 1]);
    let rows = service.snapshot(None).await?;
    assert_eq!(rows.iter().filter(|r| r.state.status == Status::Failed).count(), 8);
    let waiting = rows.iter().find(|r| r.delivery_id == private.delivery_id).unwrap();
    assert_eq!(waiting.state.status, Status::Queued);
    assert_eq!(waiting.state.state_version, private.state.state_version + 1);
    assert_eq!(waiting.wait_reason, Some(DeliveryWaitReason::BotOffline));
    assert!(io.sent.lock().await.is_empty());
    Ok(())
}
