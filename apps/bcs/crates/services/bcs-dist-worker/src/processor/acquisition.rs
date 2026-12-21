//! An unreadable head is not authority to change the admission gate or business state.
use super::engine::*;
use crate::runtime::AcquisitionStage;
use bcs_service_api::types::dist_runtime::RuntimeError;
impl WorkerProcessor {
    pub(super) async fn diagnose_acquisition(&self) -> Result<(), RuntimeError> {
        let failed = {
            let mut state = self.runtime.state()?;
            if !self.runtime.ready_locked(&state) {
                return Ok(());
            }
            let after = state.acquisition_cursor.as_ref();
            let failed = state
                .acquisitions
                .iter()
                .filter(|(sid, _)| after.is_none_or(|after| *sid > after))
                .chain(
                    state
                        .acquisitions
                        .iter()
                        .filter(|(sid, _)| after.is_some_and(|after| *sid <= after)),
                )
                .find_map(|(sid, a)| match &a.stage {
                    AcquisitionStage::Diagnostic { .. }
                        if state.shards.get(&a.claim.shard) == Some(&a.claim)
                            && a.retry_at <= tokio::time::Instant::now() =>
                    {
                        Some((sid.clone(), a.claim.clone()))
                    }
                    _ => None,
                });
            if let Some((sid, _)) = &failed {
                state.acquisition_cursor = Some(sid.clone());
            }
            failed
        };
        let Some((sid, claim)) = failed else {
            return Ok(());
        };
        self.runtime.diagnose_pending(&sid, &claim).await
    }
}
