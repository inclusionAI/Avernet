//! Lease and acknowledgement contract against a fresh environment. The only
//! producer is the terminal Run transition, including when seeding this suite.
use std::error::Error;

use bcs_domain::{StateMachineRun, StateMachineRunStatus};
use bcs_service_api::{RunResultCommand, StateMachineRunRepoPort};
use bcs_service_api::port::repo::{
    RunResultRepoPort, StateMachineEventfulTransition, TerminateStateMachineRun,
};

fn fixture(id: &str) -> StateMachineRun {
    StateMachineRun {
        run_id: id.into(), root_run_id: Some(id.into()), rerun_of: None,
        definition_id: "result-contract".into(), definition_version: 1,
        group_id: "result-group".into(), group_version: 1, session_id: "result-session".into(),
        session_activation_count: None, created_by: Some("creator".into()),
        status: StateMachineRunStatus::Running, input: serde_json::json!({}), opening_message_override: None,
        output: None, error: None, created_at: 1, updated_at: 1, completed_at: None,
    }
}

/// Failed attempts, accepted answers and terminal writes share the Run fence.
pub async fn state_machine_run_repo_port_contract_tests(store: &dyn StateMachineRunRepoPort) -> Result<(), Box<dyn Error>> {
    use bcs_service_api::{FailStateMachineNodeAttempt, StateMachineFailureGuard, StateMachineFailureAction};

    let run = fixture("terminal-human");
    let id = &run.run_id;
    let nodes = ["human", "responded", "ordinary", "answer"].into_iter().map(|name| {
        serde_json::from_value(serde_json::json!({
            "run_id": id, "node_id": name, "status": "running", "attempt": 0,
            "timeout_deadline_ms": 50, "max_attempts": 2,
        }))
    }).collect::<Result<Vec<_>, _>>()?;
    store.create_run(run.clone(), nodes).await?;
    let mut fail = FailStateMachineNodeAttempt {
        run_id: id.clone(), node_id: "human".into(), attempt: 0, error: "same text".into(),
        completed_at_ms: 49, guard: StateMachineFailureGuard::HumanTimeout, action: StateMachineFailureAction::FailRun,
    };
    assert!(!store.fail_node_attempt_with_action(fail.clone()).await?);
    fail.completed_at_ms = 50;
    assert!(store.fail_node_attempt_with_action(fail.clone()).await?);
    assert!(!store.record_human_response_if_running(id, "human", 0, "late".into(), "human".into()).await?);
    fail.node_id = "responded".into();
    assert!(store.record_human_response_if_running(id, "responded", 0, "accepted".into(), "human".into()).await?);
    assert!(!store.fail_node_attempt_with_action(fail.clone()).await?);
    fail.node_id = "ordinary".into();
    fail.guard = StateMachineFailureGuard::Attempt;
    assert!(store.fail_node_attempt_with_action(fail).await?);
    assert!(store.get_node_attempt_failure(id, "human", 0).await?.ok_or("missing failed attempt")?.human_timeout);
    assert!(!store.get_node_attempt_failure(id, "ordinary", 0).await?.ok_or("missing failed attempt")?.human_timeout);
    assert!(store.completed_node_ids(id).await?.is_empty());
    assert!(store.complete_node_attempt(id, "answer", 0, "done".into(), "private".into(), None, 50).await?);
    assert_eq!(store.completed_node_ids(id).await?, ["answer"]);
    let finish = StateMachineEventfulTransition::TerminateRun(TerminateStateMachineRun {
        run_id: id.clone(), status: StateMachineRunStatus::Failed, explicit_cancel: false,
        completed_at_ms: 51, error: Some("failed".into()), event: None, startup: None, result: None,
    });
    assert!(store.commit_eventful_transition(finish.clone()).await?);
    assert!(!store.commit_eventful_transition(finish).await?);
    assert!(!store.complete_node_attempt(id, "responded", 0, "late".into(), "private".into(), None, 52).await?);
    assert_eq!(store.get_run(id).await?.ok_or("missing Run")?.status, StateMachineRunStatus::Failed);
    store.cleanup_terminal_run_checkpoints(id, 32).await?;
    assert!(store.get_node_attempt_failure(id, "human", 0).await?.ok_or("missing failed attempt")?.human_timeout);
    assert!(store.run_results().ok_or("missing result repo")?.get_result(id).await?.is_none());
    Ok(())
}

async fn seed(repo: &impl StateMachineRunRepoPort, id: &str) -> Result<(), Box<dyn Error>> {
    let run = fixture(id);
    let command = RunResultCommand {
        run_id: id.into(), group_id: run.group_id.clone(), session_id: run.session_id.clone(),
        creator_bot_id: run.created_by.clone().ok_or("missing creator")?, content: format!("[State Machine Run Result]\n{}", serde_json::json!({
            "run_id": id, "status": "aborted", "workflow": "example", "reason": "user_aborted",
            "node_id": null, "attempt": null, "completed_nodes": [],
        })),
        created_at_ms: 110_000,
    };
    repo.create_run(run, vec![]).await?;
    let abort = StateMachineEventfulTransition::TerminateRun(TerminateStateMachineRun {
        run_id: id.into(), status: StateMachineRunStatus::Aborted, explicit_cancel: true,
        completed_at_ms: command.created_at_ms,
        error: None, event: None, startup: None, result: Some((command.clone(), vec![])),
    });
    assert!(repo.commit_eventful_transition(abort).await?);
    let saved = repo.run_results().ok_or("missing result repo")?.get_result(id).await?.ok_or("missing result")?;
    assert_eq!(saved.command, command);
    Ok(())
}

pub async fn run_result_repo_port_contract_tests<T: RunResultRepoPort + StateMachineRunRepoPort>(repo: &T) -> Result<(), Box<dyn Error>> {
    use bcs_service_api::RunResultPath::{Direct, Managed};
    use bcs_service_api::port::repo::{RunResultStatus, RunResultUpdate as Update};

    for id in ["result-c", "result-a", "result-b"] {
        seed(repo, id).await?;
    }
    let id = "result-c";
    let now = 111_000;
    assert!(repo.pending_results(None, 0).await?.is_empty());
    assert_eq!(repo.pending_results(None, 2).await?, [("result-a".into(), 0), ("result-b".into(), 0)]);
    assert_eq!(repo.pending_results(Some("result-b"), 2).await?, [(id.into(), 0)]);

    let (a, b) = tokio::join!(
        repo.claim_result(id, "one".into(), now, now + 10),
        repo.claim_result(id, "two".into(), now, now + 10),
    );
    let (a, b) = (a?, b?);
    assert_ne!(a.is_some(), b.is_some());
    let claim = a.or(b).ok_or("no lease granted")?;
    let begin = repo.advance_result(&claim, Update::Begin(Managed), now).await?.ok_or("lease lost")?;
    // An old copy of the claim cannot overwrite a durable path, even with
    // the same owner, lease token and deadline.
    assert!(repo.advance_result(&claim, Update::Begin(Direct), now).await?.is_none());
    let retry = repo.advance_result(&begin, Update::Retry { at_ms: now + 20 }, now + 1).await?.ok_or("lease lost")?;
    assert!(retry.lease_owner.is_none());
    assert_eq!(retry.lease_until_ms, Some(now + 20));
    assert_eq!(repo.pending_results(Some("result-b"), 2).await?, [(id.into(), now + 20)]);
    assert!(repo.claim_result(id, "later".into(), now + 19, now + 30).await?.is_none());
    let second = repo.claim_result(id, "later".into(), now + 20, now + 30).await?.ok_or("lease lost")?;
    assert_eq!(second.progress.path, Some(Managed));
    assert!(repo.advance_result(&second, Update::Begin(Direct), now + 20).await.is_err());
    let lost = repo.advance_result(&second, Update::Begin(Managed), now + 20).await?.ok_or("lease lost")?;
    let queued = || Update::Queued { delivery_id: "original-send".into() };
    assert!(repo.advance_result(&lost, queued(), now + 30).await?.is_none());
    let recovered = repo.claim_result(id, "later".into(), now + 30, now + 40).await?.ok_or("lease lost")?;
    assert!(recovered.lease_token > lost.lease_token);
    assert!(repo.advance_result(&lost, queued(), now + 29).await?.is_none());
    let saved = repo.advance_result(&recovered, queued(), now + 31).await?.ok_or("lease lost")?;
    assert_eq!(saved.progress.delivery_id.as_deref(), Some("original-send"));
    assert_eq!(saved.status, RunResultStatus::Delivered);
    assert_eq!(repo.get_result(id).await?.ok_or("missing result")?, saved);
    assert!(repo.claim_result(id, "duplicate".into(), now + 50, now + 60).await?.is_none());

    let id = "result-b";
    let direct = repo.claim_result(id, "direct".into(), now, now + 10).await?.ok_or("lease lost")?;
    let sending = repo.advance_result(&direct, Update::Begin(Direct), now).await?.ok_or("lease lost")?;
    assert!(sending.progress.sending);
    // Crashed after the send barrier. The next owner may close the operation
    // as unknown, but cannot begin a second send on either path.
    let takeover = repo.claim_result(id, "recovery".into(), now + 10, now + 20).await?.ok_or("lease lost")?;
    assert!(takeover.progress.sending);
    for path in [Direct, Managed] {
        assert!(repo.advance_result(&takeover, Update::Begin(path), now + 11).await.is_err());
    }
    let closed = repo.advance_result(&takeover, Update::Unknown, now + 11).await?.ok_or("lease lost")?;
    assert_eq!(closed.status, RunResultStatus::Unknown);
    assert_eq!(repo.get_result(id).await?.ok_or("missing result")?, closed);
    assert_eq!(repo.pending_results(None, 32).await?, [("result-a".into(), 0)]);
    Ok(())
}
