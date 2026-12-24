//! Use the real management/Core/SQLite chain; the extension alone is a test double.
use super::*;
use bcs_service_api::{
    ActorStatus,
    application::a2a_bot::{
        RegisterNamedA2aBotCommand, UpdateAgentCardMetadataCommand, UpdateAgentCommand,
    },
    port::agent_before_save_hook::{
        AGENT_REGISTRATION_RISK, AgentBeforeSaveHook, AgentSaveContext, AgentSaveTrigger,
        HookDecision,
    },
};
use std::time::Duration;
use tokio::sync::Mutex;

type TestResult = Result<(), Box<dyn std::error::Error>>;

struct Call {
    env: String,
    request_id: String,
    trigger_type: AgentSaveTrigger,
    base_revision: u64,
    candidate: A2aBotRecord,
}

#[derive(Default)]
struct Probe {
    calls: Mutex<Vec<Call>>,
    reject: AtomicBool,
}

#[async_trait]
impl AgentBeforeSaveHook for Probe {
    async fn before_save(&self, ctx: &AgentSaveContext<'_>) -> HookDecision {
        self.calls.lock().await.push(Call {
            env: ctx.env.into(),
            request_id: ctx.request_id.into(),
            trigger_type: ctx.trigger_type,
            base_revision: ctx.base_revision,
            candidate: ctx.candidate.clone(),
        });
        if self.reject.load(Ordering::SeqCst) {
            HookDecision::Reject {
                public_code: AGENT_REGISTRATION_RISK.into(),
                request_id: ctx.request_id.into(),
            }
        } else {
            HookDecision::Allow
        }
    }
}

fn status(id: &str, status: ActorStatus) -> UpdateAgentCardMetadataCommand {
    UpdateAgentCardMetadataCommand {
        provider_admin_token: "test-admin".into(),
        bot_id: id.into(),
        status: Some(status),
        catalog_labels: None,
        visibility: None,
        user_visibility: None,
    }
}

fn metadata_only(id: &str) -> UpdateAgentCommand {
    UpdateAgentCommand {
        provider_admin_token: "test-admin".into(),
        bot_id: id.into(),
        agent_id: Default::default(),
        source: None,
        visibility: Some(A2aRegistrationVisibility::Private),
        catalog_labels: None,
    }
}

#[tokio::test]
async fn all_five_entries_only_check_online_candidates() -> TestResult {
    let (_chain, service) = public_fixture().await;
    let hook = Arc::new(Probe::default());
    let service = service.with_before_save_hook("local".into(), hook.clone());
    let mut command = request(card("unused", None));
    command.source = A2aCardSource::Url("https://example.org/card.json".into());
    let initial = service.register_agent(command).await?;
    let id = &initial.bot_id;
    service.update_agent(metadata_only(id)).await?;
    service
        .update_agent_metadata(status(id, ActorStatus::Hidden))
        .await?;
    service.update_agent(metadata_only(id)).await?;
    service
        .update_agent_metadata(status(id, ActorStatus::Online))
        .await?;
    service.refresh_agent_by_id("test-admin", id).await?;
    let named = service
        .register_named(RegisterNamedA2aBotCommand {
            provider_name: "orders".into(),
            provider_admin_token: "test-admin".into(),
            provider_bot_ref: "named-hook".into(),
            owners: vec!["delegated-owner".into()],
            summary: None,
            source: A2aCardSource::Inline(card("NamedHook", None)),
            now_ms: 1000,
            catalog_labels: Default::default(),
        })
        .await?;
    let calls = hook.calls.lock().await;
    assert_eq!(
        calls
            .iter()
            .map(|call| (call.trigger_type.as_str(), call.base_revision))
            .collect::<Vec<_>>(),
        [
            ("REGISTER", 0),
            ("UPDATE", 1),
            ("UPDATE", 4),
            ("UPDATE", 5),
            ("REGISTER", 0)
        ]
    );
    let mut ids = std::collections::HashSet::new();
    for call in calls.iter() {
        let record = &call.candidate;
        assert_eq!(call.env, "local");
        assert!(ids.insert(&call.request_id));
        assert_eq!(record.revision, call.base_revision + 1);
        assert_eq!(record.status, ActorStatus::Online);
        assert_eq!(record.provider_id, "provider-a");
    }
    assert_eq!(&calls[0].candidate.bot_uuid, id);
    assert_eq!(calls[1].candidate.agent_card, initial.agent_card);
    assert_eq!(
        calls[1].candidate.visibility,
        A2aRegistrationVisibility::Private
    );
    assert_eq!(calls[4].candidate.bot_uuid, named.card.bot_id);
    Ok(())
}

#[tokio::test]
async fn validation_precedes_admission_and_rejection_does_not_write() -> TestResult {
    let (chain, service) = public_fixture().await;
    let hook = Arc::new(Probe::default());
    let service = service.with_before_save_hook("local".into(), hook.clone());
    let mut invalid = request(card("Invalid", None));
    invalid.provider_bot_ref = "invalid ref".into();
    assert!(service.register_agent(invalid).await.is_err());
    assert!(hook.calls.lock().await.is_empty());
    hook.reject.store(true, Ordering::SeqCst);
    let Err(err) = service.register_agent(request(card("Blocked", None))).await else {
        return Err("rejected registration was committed".into());
    };
    match err {
        ServiceError::InvalidOperation {
            message,
            request_id,
        } => {
            assert_eq!(message, AGENT_REGISTRATION_RISK);
            assert_eq!(
                request_id.as_deref(),
                Some(hook.calls.lock().await[0].request_id.as_str())
            );
        }
        other => panic!("{other:?}"),
    }
    assert_empty(&chain).await;
    hook.reject.store(false, Ordering::SeqCst);
    let initial = service
        .register_agent(request(card("Allowed", None)))
        .await?;
    hook.reject.store(true, Ordering::SeqCst);
    assert!(
        service
            .update_agent(metadata_only(&initial.bot_id))
            .await
            .is_err()
    );
    let saved = service
        .get_agent_by_id("test-admin", &initial.bot_id)
        .await?;
    assert_eq!(saved.visibility, initial.visibility);
    assert_eq!(hook.calls.lock().await.len(), 3);
    Ok(())
}

struct Fault(bool);
#[async_trait]
impl AgentBeforeSaveHook for Fault {
    fn timeout(&self) -> Duration {
        Duration::from_millis(5)
    }
    async fn before_save(&self, _: &AgentSaveContext<'_>) -> HookDecision {
        if self.0 {
            panic!("simulated extension crash")
        }
        std::future::pending().await
    }
}

#[tokio::test]
async fn timeout_or_panic_allows_business_write() -> TestResult {
    for panic in [false, true] {
        let (_chain, service) = public_fixture().await;
        let service = service.with_before_save_hook("local".into(), Arc::new(Fault(panic)));
        tokio::time::timeout(
            Duration::from_secs(2),
            service.register_agent(request(card("StillOnline", None))),
        )
        .await??;
    }
    Ok(())
}

#[tokio::test]
async fn public_rejection_has_only_the_stable_code_and_our_request_id() -> TestResult {
    use bcs_app_a2a_bot::v1::A2aApiService;
    use bcs_service_api::application::v1::{
        ApplicationError,
        a2a::{A2aService, UpdateA2aAgentMetadata},
    };
    let (_chain, service) = public_fixture().await;
    let initial = service
        .register_agent(request(card("Before", None)))
        .await?;
    let probe = Arc::new(Probe::default());
    probe.reject.store(true, Ordering::SeqCst);
    let api = A2aApiService::new(Arc::new(
        service.with_before_save_hook("local".into(), probe.clone()),
    ));
    let result = api
        .update_metadata(UpdateA2aAgentMetadata {
            token: "test-admin".into(),
            bot_id: initial.bot_id,
            catalog_labels: None,
            status: Some(ActorStatus::Online),
            visibility: None,
            user_visibility: None,
        })
        .await;
    let Err(ApplicationError::Unprocessable { code, message }) = result else {
        panic!("missing public rejection")
    };
    assert_eq!(code, AGENT_REGISTRATION_RISK);
    assert!(message.contains(&probe.calls.lock().await[0].request_id));
    assert!(!message.contains("test-admin"));
    Ok(())
}

struct Race {
    db: Arc<dyn DbPlugin>,
    calls: Mutex<Vec<(String, u64)>>,
}

#[async_trait]
impl AgentBeforeSaveHook for Race {
    async fn before_save(&self, ctx: &AgentSaveContext<'_>) -> HookDecision {
        self.calls
            .lock()
            .await
            .push((ctx.request_id.into(), ctx.candidate.revision));
        if ctx.base_revision == 1 {
            // A concurrent commit between validation and CAS must fence this candidate.
            let result = self.db.execute(DbStatement::with_params(
                "UPDATE bcs_bots SET agent_card_revision=2 WHERE bot_uuid=? AND agent_card_revision=1",
                vec![ctx.candidate.bot_uuid.clone().into()],
            )).await;
            assert!(result.is_ok());
        }
        HookDecision::Allow
    }
}

#[tokio::test]
async fn cas_rechecks_the_new_revision_under_one_submission_id() -> TestResult {
    let (chain, service) = public_fixture().await;
    let first = service.register_agent(request(card("Race", None))).await?;
    let race = Arc::new(Race {
        db: chain.db.clone(),
        calls: Mutex::default(),
    });
    let service = service.with_before_save_hook("local".into(), race.clone());
    service.update_agent(metadata_only(&first.bot_id)).await?;
    let calls = race.calls.lock().await;
    assert_eq!(calls.len(), 2);
    assert_eq!(calls[0].0, calls[1].0);
    assert_eq!((calls[0].1, calls[1].1), (2, 3));
    Ok(())
}

#[tokio::test]
async fn scheduled_card_refresh_checks_actual_changes_only() -> TestResult {
    let (chain, service) = public_fixture().await;
    let mut command = request(card("unused", None));
    command.source = A2aCardSource::Url("https://example.org/card.json".into());
    let first = service.register_agent(command).await?;
    let probe = Arc::new(Probe::default());
    let service = service.with_before_save_hook("local".into(), probe.clone());
    service.refresh_due(0).await?;
    service.refresh_due(300_000).await?;
    assert!(probe.calls.lock().await.is_empty());
    chain.db.execute(DbStatement::with_params(
        "UPDATE bcs_bots SET agent_card=JSON_SET(agent_card,'$.version','0.9') WHERE bot_uuid=?",
        vec![first.bot_id.into()],
    )).await?;
    service.refresh_due(600_000).await?;
    let calls = probe.calls.lock().await;
    assert_eq!(calls.len(), 1);
    assert_eq!(calls[0].trigger_type, AgentSaveTrigger::Update);
    assert_eq!(calls[0].candidate.agent_card, first.agent_card);
    Ok(())
}

#[tokio::test]
async fn save_contract_accepts_only_correlated_public_decisions() -> TestResult {
    use bcs_test_support::contract::a2a_bot::agent_before_save_port_contract_tests;
    let (chain, service) = public_fixture().await;
    let initial = service
        .register_agent(request(card("Contract", None)))
        .await?;
    let cards = DbA2aBotStore::sqlite(chain.db.clone(), bcs_config::resolve_env_str());
    let candidate = cards
        .get(&initial.bot_id)
        .await?
        .ok_or("missing candidate")?;
    let ctx = AgentSaveContext {
        env: "local",
        request_id: "r1",
        trigger_type: AgentSaveTrigger::Register,
        base_revision: 0,
        candidate: &candidate,
    };
    let hook = Probe::default();
    agent_before_save_port_contract_tests(&hook, &ctx, HookDecision::Allow).await;
    hook.reject.store(true, Ordering::SeqCst);
    agent_before_save_port_contract_tests(
        &hook,
        &ctx,
        HookDecision::Reject {
            public_code: AGENT_REGISTRATION_RISK.into(),
            request_id: "r1".into(),
        },
    )
    .await;
    Ok(())
}
