//! Single-document admission helpers.
//!
//! The provider uses one scoped admission document. It does not reserve a
//! shard-wide journal sequence or materialize separate intent/canonical keys.
use super::{StoreInboxProducer, state::*};
use bcs_service_api::port::repo::distributed::{common::StoreError, inbox::AdmitRequest};

impl StoreInboxProducer {
    /// Build the immutable request envelope used by the admission document.
    /// No storage write occurs here; until create CAS succeeds the
    /// caller makes no recovery promise and must retry the original InputId.
    pub(super) fn new_admission(
        &self,
        request: AdmitRequest,
        generation: u64,
        connector: Option<bcs_service_api::port::repo::distributed::inbox::ConnectorEventIdentity>,
        strict: Option<StrictRound>,
    ) -> Result<AdmissionRecord, StoreError> {
        let record = AdmissionRecord {
            schema_version: 1,
            digest_version: Some(2),
            generation,
            connector,
            strict,
            request,
            created_at: self.inner.clock.now(),
            position: None,
            decision: None,
            registered: false,
            append_attempts: 0,
            legacy_append_credits: 0,
            phase: Phase::Created,
        };
        self.validate_admission(&record)?;
        Ok(record)
    }
}
