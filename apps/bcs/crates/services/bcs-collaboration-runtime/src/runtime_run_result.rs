//! Post-commit handoff. Managed work can always be reconciled by producer key.
//! Direct work has no delivery ledger, so a lost response ends automatic retries.
use super::*;
use bcs_service_api::{RunResultOutcome as Outcome, RunResultPath as Path,
    StateMachineProgressionRecoveryFailure as Failure, StateMachineProgressionRecoveryPage as Page};
use bcs_service_api::port::repo::{RunResultCheckpoint as Checkpoint, RunResultRepoPort,
    RunResultStatus as Status, RunResultUpdate as Update};

const LEASE_MS: u64 = 10_000;
const DEADLINE_MS: u64 = 90_000;

fn retry(c: &Checkpoint, now: u64) -> Update {
    let delay = 1000 << c.progress.attempts.saturating_sub(1).min(3);
    let deadline = c.command.created_at_ms.saturating_add(DEADLINE_MS);
    if now >= deadline {
        return if c.progress.sending { Update::Rejected } else { Update::Expired };
    }
    Update::Retry { at_ms: now.saturating_add(delay).min(deadline) }
}

impl CollaborationRuntime {
    fn result_store(&self) -> Result<&dyn RunResultRepoPort, ServiceError> {
        self.runs.run_results().ok_or_else(|| ServiceError::InternalError("Run result store unavailable".into()))
    }

    pub(super) async fn resume_run_result(&self, run_id: &str) -> Result<(), CollaborationRuntimeError> {
        let store = self.result_store()?;
        let now = bcs_protocol::now_ms();
        let until = now.saturating_add(LEASE_MS);
        let Some(mut c) = store.claim_result(run_id, Uuid::new_v4().to_string(), now, until).await? else {
            return Ok(());
        };
        // On expiry, even a policy change must not turn a possibly sent Direct
        // attempt into a new Send. Managed requests receive a final lookup only.
        let expired = now >= c.command.created_at_ms.saturating_add(DEADLINE_MS);
        if c.progress.sending || (expired && c.progress.path != Some(Path::Managed)) {
            let stop = if c.progress.sending { Update::Unknown } else { Update::Expired };
            return self.finish_result(&c, stop).await;
        }

        let publisher = self.result_publisher.as_ref().ok_or_else(||
            ServiceError::InternalError("Run result publisher unavailable".into()))?;
        let path = match c.progress.path {
            Some(path) => path,
            None => match publisher.run_result_path(&c.command).await {
                Ok(path) => path,
                Err(error) => {
                    self.finish_result(&c, retry(&c, bcs_protocol::now_ms())).await?;
                    return Err(error.into());
                }
            },
        };
        if !expired {
            let Some(started) = store.advance_result(&c, Update::Begin(path), bcs_protocol::now_ms()).await? else {
                return Ok(());
            };
            c = started;
        }
        let remaining = until.saturating_sub(bcs_protocol::now_ms());
        if remaining == 0 { return Ok(()); }
        let published = tokio::time::timeout(Duration::from_millis(remaining),
            publisher.publish_run_result(c.command.clone(), path, expired)).await;
        let now = bcs_protocol::now_ms();
        let change = match published {
            Ok(Ok(Outcome::Queued { delivery_id })) => Update::Queued { delivery_id },
            Ok(Ok(Outcome::Delivered)) => Update::Delivered,
            Ok(Ok(Outcome::Ineligible)) => Update::Ineligible,
            Ok(Ok(Outcome::Deferred)) => retry(&c, now),
            Ok(Ok(Outcome::Rejected)) => Update::Rejected,
            Ok(Ok(Outcome::Conflict)) => Update::Conflict,
            Ok(Ok(Outcome::Unknown)) => Update::Unknown,
            Ok(Ok(Outcome::Missing)) if expired => Update::Expired,
            Ok(Ok(Outcome::Missing)) => Update::Conflict,
            Ok(Err(error)) => {
                // A managed error can mean "committed, acknowledgement lost".
                // Keep reconciling read-only after the deadline if lookup fails.
                let update = if path == Path::Managed && now >= c.command.created_at_ms.saturating_add(DEADLINE_MS) {
                    Update::Retry { at_ms: now.saturating_add(8_000) }
                } else { retry(&c, now) };
                self.finish_result(&c, update).await?;
                return Err(error.into());
            }
            Err(_) => {
                // Leave the durable barrier in place for the next lease holder.
                warn!(run_id, ?path, "state_machine: Run result call outlived its lease");
                return Ok(());
            }
        };
        self.finish_result(&c, change).await
    }

    async fn finish_result(&self, c: &Checkpoint, change: Update) -> Result<(), CollaborationRuntimeError> {
        let Some(saved) = self.result_store()?.advance_result(c, change.clone(), bcs_protocol::now_ms()).await?
            else { return Ok(()); };
        if matches!(saved.status, Status::Failed | Status::Unknown) {
            warn!(run_id = %saved.command.run_id, ?change, "state_machine: Run result handoff stopped");
        } else {
            info!(run_id = %saved.command.run_id, session_id = %saved.command.session_id,
                path = ?saved.progress.path, ?change, "state_machine: Run result handoff");
        }
        Ok(())
    }

    pub(super) async fn recover_result_page(&self, after: Option<String>, limit: usize)
        -> Result<Page, CollaborationRuntimeError> {
        let limit = limit.min(32);
        if limit == 0 { return Ok(Page::default()); }
        let rows = self.result_store()?.pending_results(after.as_deref(), limit).await?;
        let mut page = Page {
            scanned: rows.len(),
            next_run_id: if rows.len() == limit { rows.last().map(|r| r.0.clone()) } else { None },
            ..Default::default()
        };
        let now = bcs_protocol::now_ms();
        let mut due = rows.iter().filter(|(_, ready)| *ready <= now).map(|(id, _)| id);
        let process = async |id: Option<&String>| {
            let id = id?;
            Some((id.clone(), self.resume_run_result(id).await))
        };
        while let Some(first) = due.next() {
            let (a, b, c, d) = tokio::join!(process(Some(first)), process(due.next()), process(due.next()), process(due.next()));
            for (run_id, result) in [a, b, c, d].into_iter().flatten() {
                match result {
                    Ok(()) => page.reconciled += 1,
                    Err(_) => page.failures.push(Failure { run_id, error: "Run result handoff failed".into() }),
                }
            }
        }
        Ok(page)
    }
}
