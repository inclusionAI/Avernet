//! A create-only directory shared by Gateways before they route to a Cell.

use crate::{capability, codec, error, expiry, layout::KeyLayout};
use async_trait::async_trait;
use bcs_dist_model::{SessionTarget, TaskScope};
use bcs_service_api::port::{
    ExternalSession, ExternalSessionDirectoryPort, repo::distributed::common::StoreError,
};
use bcs_store_api::{
    StoreCapability, StoreError as PluginError, WriteOutcome, document::DocumentStorePlugin,
};
use std::{
    sync::{Arc, atomic::{AtomicU64, Ordering::Relaxed}},
    time::Duration,
};
use tokio::time::timeout;

const IO_TIMEOUT: Duration = Duration::from_millis(500);

#[derive(Default)]
struct Counts {
    lookup_hits: AtomicU64,
    claim_conflicts: AtomicU64,
}

/// Cumulative totals for one directory instance and its clones.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct ExternalSessionStats {
    /// Successful, scope-checked lookups. Excludes claim readbacks.
    pub lookup_hits: u64,
    /// Creates rejected because the key already existed.
    pub claim_conflicts: u64,
}

#[derive(Clone)]
pub struct StoreExternalSessionDirectory {
    documents: Arc<dyn DocumentStorePlugin>,
    layout: KeyLayout,
    counts: Arc<Counts>,
}

impl StoreExternalSessionDirectory {
    /// Every Gateway for this namespace must use the same authoritative store.
    pub fn new(
        namespace: &str,
        documents: Arc<dyn DocumentStorePlugin>,
    ) -> Result<Self, StoreError> {
        capability::require(&[(documents.as_ref(), StoreCapability::DocumentCas)])?;
        Ok(Self {
            documents,
            layout: KeyLayout::new("directory", namespace)?,
            counts: Arc::default(),
        })
    }

    pub fn stats(&self) -> ExternalSessionStats {
        ExternalSessionStats {
            lookup_hits: self.counts.lookup_hits.load(Relaxed),
            claim_conflicts: self.counts.claim_conflicts.load(Relaxed),
        }
    }

    fn validate(&self, session: &ExternalSession) -> Result<(), StoreError> {
        // A stored SID has to be usable as a session key, even if the Gateway
        // that originally selected the shard has since gone away.
        self.layout.spec(&session.sid)?;
        if session.sid.0.ends_with('.')
            || session.created_at.0 < 0
            || (session.expires_at_ms.0 != 0 && session.expires_at_ms <= session.created_at)
        {
            return Err(StoreError::Invalid { code: "external_session_record".into() });
        }
        Ok(())
    }

    async fn read(
        &self,
        key: &str,
        scope: &TaskScope,
        target: &SessionTarget,
        external_context_id: &str,
    ) -> Result<Option<ExternalSession>, StoreError> {
        let document = timeout(IO_TIMEOUT, self.documents.read_document(key))
            .await
            .map_err(|_| StoreError::NotApplied { code: "external_session_read_timeout".into() })?
            .map_err(|err| error::from_read(&err))?;
        let Some(document) = document else { return Ok(None) };
        let session: ExternalSession = codec::decode_json(document.value)?;
        if &session.target != target || session.external_context_id != external_context_id {
            return Err(StoreError::Invalid { code: "external_session_identity".into() });
        }
        self.validate(&session)?;
        if expiry::expired(self.documents.as_ref(), session.expires_at_ms)? {
            return Ok(None);
        }
        if &session.scope != scope {
            return Err(StoreError::Invalid { code: "external_session_scope_conflict".into() });
        }
        Ok(Some(session))
    }
}

#[async_trait]
impl ExternalSessionDirectoryPort for StoreExternalSessionDirectory {
    async fn lookup(
        &self,
        scope: &TaskScope,
        target: &SessionTarget,
        external_context_id: &str,
    ) -> Result<Option<ExternalSession>, StoreError> {
        let key = self.layout.external_session(scope, target, external_context_id)?;
        let result = self.read(&key, scope, target, external_context_id).await?;
        if result.is_some() {
            self.counts.lookup_hits.fetch_add(1, Relaxed);
            tracing::debug!(
                event = "external_session.lookup_hit",
                lookup_hits = self.counts.lookup_hits.load(Relaxed),
            );
        }
        Ok(result)
    }

    async fn claim(&self, proposal: &ExternalSession) -> Result<ExternalSession, StoreError> {
        let ExternalSession { scope, target, external_context_id, expires_at_ms, .. } = proposal;
        let key = self.layout.external_session(scope, target, external_context_id)?;
        self.validate(proposal)?;
        if expiry::expired(self.documents.as_ref(), *expires_at_ms)? {
            return Err(StoreError::NotApplied { code: "session_expired".into() });
        }
        let value = codec::encode_json(proposal)?;
        let create = expiry::create(self.documents.as_ref(), &key, &value, *expires_at_ms);
        let uncertain = match timeout(IO_TIMEOUT, create).await {
            Ok(Ok(WriteOutcome::Applied { .. })) => return Ok(proposal.clone()),
            Ok(Ok(WriteOutcome::ConditionNotMet)) => {
                self.counts.claim_conflicts.fetch_add(1, Relaxed);
                tracing::info!(
                    event = "external_session.claim_conflict",
                    claim_conflicts = self.counts.claim_conflicts.load(Relaxed),
                );
                false
            }
            Err(_) | Ok(Err(PluginError::OutcomeUnknown(_))) => true,
            Ok(Err(err)) => return Err(error::from_write(&err, &key)),
        };

        // Even a timed-out create may still land. Never return the losing
        // proposal or issue another write based on an inconclusive read.
        match self.read(&key, scope, target, external_context_id).await {
            Ok(Some(winner)) => Ok(winner),
            Ok(None) | Err(StoreError::NotApplied { .. }) if uncertain => {
                Err(StoreError::OutcomeUnknown { operation_id: key })
            }
            Ok(None) => Err(StoreError::NotApplied { code: "external_session_missing".into() }),
            Err(err) => Err(err),
        }
    }
}
