//! Shared `bot_policy` admission for in-memory Group commits.
//!
//! The in-memory twin of [`crate::public_group_admission`]: a Group commit that
//! newly admits Bots to a public Group takes the SAME `tokio::sync::Mutex`
//! that serializes `MemoryBotRepo` policy ensure/save, reads the exact stored
//! facts for the incremental id set, and only then publishes the candidate.
//!
//! Lock order: Provider policy gate → Bot gate → Group write → Card → Event.
//! The Group write lock is NEVER held while waiting for the Bot gate, and
//! `facts` must not re-acquire the Bot gate.

use std::sync::Arc;

use bcs_service_api::port::repo::bot_policy::BotPolicyRepoPort;
use bcs_service_api::types::bot_policy::{admission_ids, blocking_ids, POLICY_BATCH};
use bcs_service_api::{ActorKind, BotRepoPort, Group as DomainGroup, Participant, ServiceError, ServiceResult};

use super::memory::MemoryGroupRepo;

/// The shared Bot policy write gate plus the pure facts reader.
///
/// `Debug` deliberately prints no gate or reader details: the gate is a
/// synchronization primitive and the reader can observe Bot policy state.
pub(crate) struct AdmissionGuard {
    pub(crate) gate: Arc<tokio::sync::Mutex<()>>,
    pub(crate) reader: Arc<dyn BotPolicyRepoPort>,
    registry: Option<Arc<dyn BotRepoPort>>,
}

impl std::fmt::Debug for AdmissionGuard {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter.debug_struct("AdmissionGuard").finish_non_exhaustive()
    }
}

/// Bot ids that carry an admission decision.
pub(super) fn bot_ids(group: &DomainGroup) -> Vec<String> {
    group
        .participants
        .iter()
        .filter(|participant| participant.is_bot())
        .map(|participant| participant.bot_uuid.clone())
        .collect()
}

/// The incremental id set between an optional stored Group and a candidate.
///
/// A candidate that is not public needs no ids. Otherwise this is the sorted
/// set difference when the stored Group was already public, and the full
/// candidate set when it was absent or not public.
pub(super) fn admission_ids_for(
    before: Option<&DomainGroup>,
    after: &DomainGroup,
) -> Vec<String> {
    let after_ids = bot_ids(after);
    let before_public_ids = before.map(|group| (group.visibility == "public", bot_ids(group)));
    admission_ids(
        before_public_ids
            .as_ref()
            .map(|(public, ids)| (*public, ids.as_slice())),
        after.visibility == "public",
        &after_ids,
    )
}

/// Full participant state, used to revalidate the snapshot the admission
/// decision was based on after re-acquiring the Group write lock.
pub(super) fn participants_unchanged(current: &[Participant], observed: &[Participant]) -> bool {
    current.len() == observed.len()
        && current.iter().zip(observed).all(|(current, observed)| {
            current.bot_uuid == observed.bot_uuid
                && current.bot_name == observed.bot_name
                && current.kind == observed.kind
                && current.role == observed.role
                && current.actor_kind == observed.actor_kind
                && current.mode == observed.mode
                && current.tags == observed.tags
                && current.message_view_scope == observed.message_view_scope
        })
}

/// Current wall-clock milliseconds for the legacy no-event entry points.
pub(super) fn unix_millis() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|duration| duration.as_millis() as u64)
        .unwrap_or(0)
}

impl MemoryGroupRepo {
    /// Share the Bot policy write gate and facts reader with Group commits.
    ///
    /// Unwired repositories keep their legacy ungated behavior.
    pub fn with_public_group_admission(
        mut self,
        gate: Arc<tokio::sync::Mutex<()>>,
        reader: Arc<dyn BotPolicyRepoPort>,
    ) -> Self {
        self.admission = Some(AdmissionGuard { gate, reader, registry: None });
        self
    }

    /// Use one shared registration and policy store. Readers without the
    /// registry facet cannot prove a legacy Human identity and fail closed.
    pub fn with_registered_group_admission<R>(
        mut self,
        gate: Arc<tokio::sync::Mutex<()>>,
        repo: Arc<R>,
    ) -> Self
    where
        R: BotPolicyRepoPort + BotRepoPort + 'static,
    {
        self.admission = Some(AdmissionGuard { gate, reader: repo.clone(), registry: Some(repo) });
        self
    }

    /// Admit `ids` to a public Group under the shared Bot gate.
    ///
    /// Returns `Ok(None)` when there is nothing to check (empty diff or an
    /// unwired repository) and `Ok(Some(guard))` after a successful check; the
    /// caller must keep the guard alive until the Group and Event are
    /// published.
    pub(crate) async fn admit(
        &self,
        ids: &[String],
    ) -> ServiceResult<Option<tokio::sync::OwnedMutexGuard<()>>> {
        if ids.is_empty() {
            return Ok(None);
        }
        let Some(guard) = self.admission.as_ref() else {
            return Ok(None);
        };
        let held = guard.gate.clone().lock_owned().await;
        let mut facts = Vec::new();
        for part in ids.chunks(POLICY_BATCH) {
            facts.extend(guard.reader.facts(part).await?);
        }
        let mut denied = blocking_ids(ids, &facts);
        // Legacy Human members were stored with the default Bot kind. Resolve
        // unknowns under the same gate; a missing actor is never a grant.
        if facts.len() < ids.len() && let Some(registry) = &guard.registry {
            let mut humans = std::collections::HashSet::new();
            for batch in denied.chunks(POLICY_BATCH) {
                humans.extend(registry.try_get_many(batch).await?.into_iter()
                    .filter(|actor| actor.actor_kind == ActorKind::Human)
                    .map(|actor| actor.bot_uuid));
            }
            denied.retain(|id| !humans.contains(id));
        }
        if !denied.is_empty() {
            return Err(ServiceError::ExistNonPublicBots {
                bots: denied.into_iter().map(|id| (id, None)).collect(),
            });
        }
        Ok(Some(held))
    }
}
