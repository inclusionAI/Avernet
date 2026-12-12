//! Manual reconcile of stored A2A Cards with the BCS interface policy.
use bcs_service_api::{CallerContext, ServiceError, ServiceResult};
use bcs_service_api::core::a2a_bot::A2aBotCoreService;
use bcs_service_api::types::a2a_bot::{BcsInterfaceReconcileOutcome, BcsInterfaceReconcilePage};

/// Only an authenticated Human may run reconcile, as for delivery policy.
fn human(caller: &CallerContext) -> ServiceResult<&str> {
    match caller {
        CallerContext::Public => Err(ServiceError::Unauthorized("authenticated Human required".into())),
        CallerContext::Human(human) if !human.staff_no.trim().is_empty()
            && human.actor_id == format!("human_{}", human.staff_no) => Ok(&human.actor_id),
        _ => Err(ServiceError::Forbidden("authenticated Human required".into())),
    }
}

/// One page: one keyset read, then at most one conditional write per changed Card.
pub(crate) async fn reconcile_page(core: &dyn A2aBotCoreService, caller: CallerContext, after: Option<String>, limit: u32)
    -> ServiceResult<BcsInterfaceReconcilePage> {
    let actor = human(&caller)?.to_owned();
    let limit = limit.clamp(1, 100);
    let records = core.card_page(after.as_deref(), limit).await?;
    let mut page = BcsInterfaceReconcilePage {
        next_after: if records.len() as u32 == limit { records.last().map(|entry| entry.bot_uuid.clone()) } else { None },
        ..Default::default()
    };
    for entry in &records {
        page.processed += 1;
        // A row that cannot be decoded is reported and skipped, never retried here.
        let record = match &entry.record {
            Ok(record) => record,
            Err(reason) => {
                tracing::warn!(target: "bcs_observation", event = "agent_card.bcs_interfaces_reconcile_failed",
                    bot_uuid = %entry.bot_uuid, reason = "UNREADABLE_RECORD", detail = %reason);
                page.failed.push(entry.bot_uuid.clone());
                continue;
            }
        };
        // A per-Card storage error is reported like any other failure, so the
        // page still returns its counts and cursor; only the page read aborts.
        let outcome = core.reconcile_bcs_interfaces(record).await.unwrap_or_else(|error| {
            tracing::warn!(target: "bcs_observation", event = "agent_card.bcs_interfaces_reconcile_write_failed",
                bot_uuid = %record.bot_uuid, error = %error);
            BcsInterfaceReconcileOutcome::Failed("WRITE_FAILED".into())
        });
        match outcome {
            BcsInterfaceReconcileOutcome::Rewritten => page.rewritten += 1,
            BcsInterfaceReconcileOutcome::Unchanged => page.unchanged += 1,
            BcsInterfaceReconcileOutcome::Conflict => page.conflicts += 1,
            BcsInterfaceReconcileOutcome::Failed(reason) => {
                tracing::warn!(target: "bcs_observation", event = "agent_card.bcs_interfaces_reconcile_failed",
                    bot_uuid = %record.bot_uuid, reason = %reason);
                page.failed.push(record.bot_uuid.clone());
            }
        }
    }
    tracing::info!(target: "bcs_observation", event = "agent_card.bcs_interfaces_reconciled",
        actor = %actor, after = ?after, limit, processed = page.processed, rewritten = page.rewritten,
        unchanged = page.unchanged, conflicts = page.conflicts, failed = page.failed.len(),
        next_after = ?page.next_after);
    Ok(page)
}
