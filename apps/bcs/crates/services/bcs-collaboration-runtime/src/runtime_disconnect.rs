//! Local connection generations are only a hint to try the durable Node CAS.
//! The index contains identifiers, never prompts, credentials or artifacts.
use super::*;
use bcs_service_api::StateMachineDispatchClaim;
use futures::{StreamExt, stream::FuturesUnordered};
use std::{collections::HashMap, sync::Mutex};
use tokio::sync::{Semaphore, oneshot};

type Connection = (String, String); // Bot, opaque connection identity
type Node = (String, String); // Run, Node

struct Dispatch {
    attempt: i32,
    request_id: String,
    dispatch_token: i64,
    lease_until_ms: u64,
    accepted: oneshot::Receiver<()>,
}

#[derive(Default)]
struct Index {
    by_connection: HashMap<Connection, HashMap<Node, Dispatch>>,
    by_run: HashMap<String, HashMap<String, (i32, Connection)>>,
}

impl Index {
    fn remove_node(&mut self, run: &str, node: &str, attempt: Option<i32>) {
        let Some(nodes) = self.by_run.get_mut(run) else { return; };
        if attempt.is_some_and(|i| nodes.get(node).is_none_or(|(current, _)| *current != i)) {
            return;
        }
        let Some((_, connection)) = nodes.remove(node) else { return; };
        if nodes.is_empty() { self.by_run.remove(run); }
        if let Some(requests) = self.by_connection.get_mut(&connection) {
            requests.remove(&(run.into(), node.into()));
            if requests.is_empty() { self.by_connection.remove(&connection); }
        }
    }
}

pub(super) struct PinnedDispatches {
    index: Mutex<Index>,
    workers: Semaphore,
}

impl Default for PinnedDispatches {
    fn default() -> Self {
        Self { index: Mutex::default(), workers: Semaphore::new(4) }
    }
}

impl PinnedDispatches {
    // One short critical section per local mutation. No lock crosses an await.
    pub(super) fn register(&self, connection_id: &str, claim: &StateMachineDispatchClaim) -> Option<oneshot::Sender<()>> {
        let p = &claim.payload;
        let (tx, accepted) = oneshot::channel();
        let connection = (p.assignee_bot_id.clone(), connection_id.to_owned());
        let mut index = self.index.lock().expect("dispatch index");
        // A paused sender can resume after a timeout has advanced the Node.
        // It must not evict the newer attempt from the connection index.
        if index.by_run.get(&p.run_id).and_then(|nodes| nodes.get(&p.node_id))
            .is_some_and(|(attempt, _)| *attempt >= p.attempt)
        {
            return None;
        }
        index.remove_node(&p.run_id, &p.node_id, None);
        index.by_run.entry(p.run_id.clone()).or_default()
            .insert(p.node_id.clone(), (p.attempt, connection.clone()));
        index.by_connection.entry(connection).or_default().insert((p.run_id.clone(), p.node_id.clone()), Dispatch {
            attempt: p.attempt, request_id: p.delivery_request_id.clone(), dispatch_token: claim.token,
            lease_until_ms: claim.lease_until_ms, accepted,
        });
        Some(tx)
    }

    pub(super) fn retire_attempt(&self, run: &str, node: &str, attempt: i32) {
        self.index.lock().expect("dispatch index").remove_node(run, node, Some(attempt));
    }

    pub(super) fn retire_node(&self, run: &str, node: &str) {
        self.index.lock().expect("dispatch index").remove_node(run, node, None);
    }

    pub(super) fn retire_run(&self, run: &str) {
        let mut index = self.index.lock().expect("dispatch index");
        if let Some(nodes) = index.by_run.remove(run) {
            for (node, (_, connection)) in nodes {
                if let Some(requests) = index.by_connection.get_mut(&connection) {
                    requests.remove(&(run.into(), node));
                    if requests.is_empty() { index.by_connection.remove(&connection); }
                }
            }
        }
    }

    fn take(&self, bot: &str, connection: &str) -> HashMap<Node, Dispatch> {
        let mut index = self.index.lock().expect("dispatch index");
        let requests = index.by_connection.remove(&(bot.into(), connection.into())).unwrap_or_default();
        for (run, node) in requests.keys() {
            if let Some(nodes) = index.by_run.get_mut(run) {
                nodes.remove(node);
                if nodes.is_empty() { index.by_run.remove(run); }
            }
        }
        requests
    }
}

impl CollaborationRuntime {
    pub(super) async fn reconcile_disconnected_attempts(&self, bot: &str, connection: &str,
        leadership_lost: &(dyn Fn() -> bool + Sync)) -> Result<(), CollaborationRuntimeError> {
        let requests = self.pinned_dispatches.take(bot, connection);
        if requests.is_empty() || leadership_lost() { return Ok(()); }
        // A reconnect can still deliver the original terminal event. Wait once
        // per connection, including time spent committing the dispatch ACK.
        tokio::time::sleep(Duration::from_secs(2)).await;
        // An unresolved send must not hold up another confirmed request on
        // the same connection. Only ready requests occupy the shared workers.
        let mut work = requests.into_iter().map(|((run, node), mut request)| async move {
            let wait = request.lease_until_ms.saturating_sub(bcs_protocol::now_ms());
            if !matches!(tokio::time::timeout(Duration::from_millis(wait), &mut request.accepted).await, Ok(Ok(()))) {
                // Failed, cancelled or unconfirmed IO keeps its original deadline.
                return Ok(());
            }
            self.fail_disconnected_attempt(bot, &run, &node, request, leadership_lost).await.inspect_err(|_| {
                warn!(run_id = %run, node_id = %node, "state_machine: disconnect reconciliation failed");
            })
        }).collect::<FuturesUnordered<_>>();
        let mut first_error = None;
        while let Some(result) = work.next().await {
            if let Err(error) = result { first_error.get_or_insert(error); }
        }
        first_error.map_or(Ok(()), Err)
    }

    async fn fail_disconnected_attempt(&self, bot: &str, run_id: &str, node_id: &str,
        dispatch: Dispatch, leadership_lost: &(dyn Fn() -> bool + Sync)) -> Result<(), CollaborationRuntimeError> {
        let attempt = dispatch.attempt;
        // The socket has already been drained. Keep the exact accepted
        // request and token until the guarded write has a definitive outcome.
        let failure = FailStateMachineNodeAttempt {
            run_id: run_id.into(), node_id: node_id.into(), attempt,
            guard: StateMachineFailureGuard::Disconnected {
                assignee_bot_id: bot.into(), delivery_request_id: dispatch.request_id.clone(),
                dispatch_token: dispatch.dispatch_token,
            },
            action: StateMachineFailureAction::FailRun,
            completed_at_ms: bcs_protocol::now_ms(), error: "Bot disconnected while awaiting output".into(),
        };
        let mut backoff_ms = [100, 250, 500].into_iter();
        let _permit = loop {
            let permit = self.pinned_dispatches.workers.acquire().await.expect("disconnect workers");
            // Grace, ACK, backoff and worker waits may all span a demotion.
            if leadership_lost() { return Ok(()); }
            match self.runs.fail_node_attempt_with_action(failure.clone()).await {
                Ok(true) => break permit,
                // A callback, timeout or an earlier write with a lost receipt
                // has won. Durable Failed nodes use normal progression recovery.
                Ok(false) => return Ok(()),
                Err(error @ ServiceError::InternalError(_)) => {
                    let Some(delay) = backoff_ms.next() else { return Err(error.into()); };
                    drop(permit);
                    warn!(run_id, node_id, attempt, delay_ms = delay,
                        "state_machine: retrying disconnected attempt write");
                    tokio::time::sleep(Duration::from_millis(delay)).await;
                }
                Err(error) => return Err(error.into()),
            }
        };
        info!(run_id, node_id, attempt, bot_id = bot, delivery_request_id = %dispatch.request_id,
            "state_machine: disconnected Bot attempt failed");
        let run = self.runs.get_run(run_id).await?
            .ok_or_else(|| CollaborationRuntimeError::RunNotFound(run_id.into()))?;
        if run.status != StateMachineRunStatus::Running { return Ok(()); }
        let compiled = self.load_run_compiled(&run).await?;
        let group = self.groups.get(&run.group_id).await.ok_or_else(|| {
            CollaborationRuntimeError::InvalidRequest("disconnected attempt group is unavailable".into())
        })?;
        self.resume_failed_node(&compiled, &group, &run, node_id, attempt).await?;
        Ok(())
    }
}
