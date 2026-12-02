//! An unreadable head is not authority to change the admission gate or business state.
use super::engine::*;
use crate::runtime::AcquisitionStage;
use bcs_service_api::types::dist_runtime::RuntimeError;
impl WorkerProcessor {
    pub(super) async fn diagnose_acquisition(&self) -> Result<(), RuntimeError> {
        let Ok(_tick) = self.runtime.tick_guard.try_lock() else { return Ok(()); };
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
                    AcquisitionStage::Diagnostic { code }
                        if state.shards.get(&a.claim.shard) == Some(&a.claim) =>
                    {
                        Some((sid.clone(), a.claim.clone(), code.clone()))
                    }
                    _ => None,
                });
            if let Some((sid, _, _)) = &failed {
                state.acquisition_cursor = Some(sid.clone());
            }
            failed
        };
        let Some((sid, claim, code)) = failed else {
            return Ok(());
        };
        let Some(_scan_visit) = self.runtime.begin_session_scan()? else {
            return Ok(());
        };
        self.runtime.defer_bad_acquisition(&sid, &claim, &code).await
    }
}
