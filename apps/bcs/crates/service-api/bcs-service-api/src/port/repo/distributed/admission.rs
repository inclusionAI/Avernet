//! Durable evidence for a published terminal Task and its archived result.
use super::common::StoreError;
use async_trait::async_trait;
use bcs_dist_model::*;
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct TerminalTaskEvidence {
    pub scope: TaskScope,
    pub sid: Sid,
    pub tid: Tid,
    pub terminal_event: EventId,
    pub source_commit: CommitSeq,
    pub result_ref: BlobRef,
    /// Digest of the complete verified immutable FinalTaskRecord.
    pub archive_digest: Digest,
    /// Digest of durable append/publication completion facts and snapshot.
    pub publication_digest: Digest,
}
#[async_trait]
pub trait TerminalTaskEvidencePort: Send + Sync {
    /// Return Some only after reading actual scoped terminal TaskSnapshot,
    /// verifying its immutable archive and terminal append/publication completion.
    /// Missing/unpublished facts return None; corrupt/conflicting facts are errors.
    async fn terminal_evidence(
        &self,
        scope: &TaskScope,
        tid: &Tid,
    ) -> Result<Option<TerminalTaskEvidence>, StoreError>;
}
