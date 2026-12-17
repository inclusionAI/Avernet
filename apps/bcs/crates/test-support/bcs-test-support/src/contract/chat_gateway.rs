use bcs_service_api::port::repo::{CasOutcome, ChatRunCompletionPolicy, ChatRunRecord, ChatRunRepoPort, ChatRunState};
use bcs_service_api::{
    ChatResponseMode, port::repo::chat_run::ChatGatewayRepoPort,
    types::{a2a_bot::{A2aBinding, A2aInterface, A2aUpdateMode}, a2a_delivery::{A2aContextScope, A2aRunRecord, A2aRunState}},
};

pub fn initial() -> A2aRunRecord {
    A2aRunRecord { run_id: "local-run".into(), scope: A2aContextScope { bot_id: "bot".into(),
        session_id: "session".into(), provider_id: "provider".into(), provider_bot_ref: "remote".into(),
        interface_url: "https://example.org/agent".into(), tenant: None },
        interface: A2aInterface { url: "https://example.org/agent".into(), tenant: None, protocol_version: "1.0".into(),
            binding: A2aBinding::JsonRpc, update_mode: A2aUpdateMode::Stream },
        extensions: vec![], remote_task_id: None, context_id: None,
        state: A2aRunState::Submitting, deadline_ms: 121000 }
}

pub fn direct(mut record: A2aRunRecord, id: &str) -> A2aRunRecord {
    record.run_id = id.into();
    record.scope.session_id = "bcs-cli:Same".into();
    record
}

pub fn chat(record: &A2aRunRecord) -> ChatRunRecord {
    ChatRunRecord::new(record.run_id.clone(), record.scope.bot_id.clone(), "caller".into(),
        record.scope.session_id.clone(), 1_000, record.deadline_ms, Some("bcs-cli".into()),
        ChatResponseMode::Full, ChatRunCompletionPolicy::WaitForFinal)
}

async fn finish(repo: &impl ChatRunRepoPort, run: &A2aRunRecord, state: ChatRunState) {
    let mut row = chat(run);
    row.state = state;
    assert!(matches!(repo.compare_and_set_terminal(&run.run_id, 1, row).await.unwrap(), CasOutcome::Applied(_)));
}

pub async fn chat_gateway_repo_port_contract_tests(repo: &(impl ChatGatewayRepoPort + ChatRunRepoPort), initial: A2aRunRecord) {
    for turn in 0..100 {
        let mut run = direct(initial.clone(), &format!("gateway-{turn}"));
        repo.create(chat(&run)).await.unwrap();
        assert!(repo.gateway_run(&run.run_id).await.unwrap().unwrap().remote_task_id.is_none());
        run.context_id = repo.dist_session(&run.scope.session_id, &run.scope.bot_id).await.unwrap();
        assert_eq!(run.context_id.as_deref(), (turn > 0).then_some("S1"));
        run.context_id = Some("S1".into());
        run.remote_task_id = Some(format!("task-{turn}"));
        repo.bind_gateway(&run, turn == 0).await.unwrap();
        let saved = repo.gateway_run(&run.run_id).await.unwrap().unwrap();
        assert_eq!(saved.remote_task_id, run.remote_task_id);
        assert_eq!(saved.context_id, run.context_id);
        assert_eq!(saved.bot_id, run.scope.bot_id);
        assert_eq!(saved.session_id, run.scope.session_id);
        assert_eq!(saved.state, A2aRunState::Running);
        finish(repo, &run, ChatRunState::Completed).await;
    }
    assert!(repo.dist_session("bcs-cli:same", &initial.scope.bot_id).await.unwrap().is_none());
    assert!(repo.dist_session("bcs-cli:Same", "second-bot").await.unwrap().is_none());
}

pub async fn conflicts(repo: &(impl ChatGatewayRepoPort + ChatRunRepoPort), initial: A2aRunRecord) {
    let mut first = direct(initial.clone(), "gateway-first");
    let mut second = direct(initial.clone(), "gateway-second");
    for run in [&mut first, &mut second] {
        run.scope.bot_id = "second-bot".into();
        repo.create(chat(run)).await.unwrap();
    }
    assert!(repo.claim_first_session(&first).await.unwrap());
    assert!(!repo.claim_first_session(&second).await.unwrap());
    repo.release_first_session(&first).await.unwrap();
    finish(repo, &first, ChatRunState::Failed).await;
    assert!(repo.claim_first_session(&second).await.unwrap());
    repo.release_first_session(&first).await.unwrap();
    assert!(!repo.claim_first_session(&first).await.unwrap());
    second.context_id = Some("S".repeat(256));
    second.remote_task_id = Some("T".repeat(257));
    assert!(repo.bind_gateway(&second, true).await.is_err());
    assert!(repo.dist_session("bcs-cli:Same", "second-bot").await.unwrap().is_none());
    second.remote_task_id = Some("T".repeat(256));
    repo.bind_gateway(&second, true).await.unwrap();
    repo.bind_gateway(&second, true).await.unwrap();
    let mut changed = second.clone();
    changed.context_id = Some("wrong".into());
    assert!(repo.bind_gateway(&changed, true).await.is_err());
    changed = second.clone();
    changed.remote_task_id = Some("other".into());
    assert!(repo.bind_gateway(&changed, false).await.is_err());
    repo.release_first_session(&second).await.unwrap();
    let mut overlap = second.clone();
    overlap.run_id = "gateway-overlap".into();
    overlap.remote_task_id = Some("overlapping-task".into());
    repo.create(chat(&overlap)).await.unwrap();
    repo.bind_gateway(&overlap, false).await.unwrap();
    assert_eq!(repo.gateway_run(&overlap.run_id).await.unwrap().unwrap().remote_task_id, overlap.remote_task_id);
    finish(repo, &second, ChatRunState::Cancelled).await;
    let saved = repo.gateway_run(&second.run_id).await.unwrap().unwrap();
    assert_eq!(saved.state, A2aRunState::Canceled);
    assert_eq!(saved.remote_task_id, second.remote_task_id);
    assert_eq!(saved.context_id, second.context_id);
    assert_eq!(repo.gateway_run(&overlap.run_id).await.unwrap().unwrap().state, A2aRunState::Running);
    finish(repo, &overlap, ChatRunState::Completed).await;

    let mut message = direct(initial, "gateway-message");
    message.scope.session_id = "message-only".into();
    repo.create(chat(&message)).await.unwrap();
    message.context_id = Some("message-context".into());
    repo.bind_gateway(&message, true).await.unwrap();
    let saved = repo.gateway_run(&message.run_id).await.unwrap().unwrap();
    assert_eq!(saved.context_id, message.context_id);
    assert!(saved.remote_task_id.is_none());
}
