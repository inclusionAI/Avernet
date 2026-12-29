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

async fn run_case(private: bool, fault_at: usize, fault: Fault) -> Result<(), Box<dyn std::error::Error>> {
    let repo = Arc::new(MemoryMessageRepo::new());
    let service = Arc::new(ManagedMessageDelivery::new(repo.clone()));
    if private {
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
        repo.compose_run_result_transaction(Some(result), vec![], || Ok(())).await?;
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
