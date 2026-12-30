//! InteractionRegistry: tracks pending HITL interactions per run, mints
//! interaction_ids, and routes BCS `interaction.resolve` decisions to the
//! parked driver task via a oneshot.
//!
//! Per spec §5/§6.3: the cc driver registers a pending interaction when the
//! engine emits a `can_use_tool`/`AskUserQuestion` control request; BCS
//! resolves it over the webhook; on abort/deadline the run loop invalidates
//! all of a run's pending interactions with a safe fallback (deny) so the
//! driver never blocks on a dead receiver.

use std::collections::HashMap;
use std::sync::{Arc, Mutex};

use bcs_protocol::stream::InteractionKind;
use serde_json::Value;
use tokio::sync::oneshot;

/// Mint a fresh interaction_id: `int-<32hex>` (UUIDv4 simple form).
fn mint_interaction_id() -> String {
    format!("int-{}", uuid::Uuid::new_v4().simple())
}

/// One pending interaction parked in the registry, awaiting a BCS resolve.
pub struct PendingInteraction {
    pub run_id: String,
    pub kind: InteractionKind,
    /// Engine-native request id (cc's `request_id`); never surfaced to BCS.
    pub engine_request_id: String,
    /// Idempotency key of the resolve that delivered (None until delivered).
    pub idempotency_key: Option<String>,
    /// Sender the driver awaits; `None` once delivered or invalidated.
    resolver: Option<oneshot::Sender<Value>>,
    operation_name: Option<String>,
}

/// A driver-specific answer that has already passed the caller's policy checks.
pub struct Resolution {
    pub interaction_id: String,
    pub kind: InteractionKind,
    pub value: Value,
}

#[derive(Debug, PartialEq, Eq, thiserror::Error)]
pub enum BatchError {
    #[error("interaction is not pending for this run")]
    Invalid,
    #[error("driver disconnected after claiming the batch")]
    DeliveryUnknown,
}

impl RegistryInner {
    fn pending(&self, run: &str, id: &str, kind: InteractionKind) -> Result<&PendingInteraction, BatchError> {
        self.map.get(id).filter(|entry| {
            entry.run_id == run && entry.kind == kind
                && entry.resolver.as_ref().is_some_and(|tx| !tx.is_closed())
        }).ok_or(BatchError::Invalid)
    }
}

/// Outcome of [`InteractionRegistry::resolve`].
#[derive(Debug, PartialEq, Eq)]
pub enum ResolveOutcome {
    /// Resolution delivered to the parked driver (first resolve).
    Delivered,
    /// Same interaction already resolved — replay ack, no re-delivery.
    Duplicate,
    /// `interactionId` is not registered.
    Unknown,
}

#[derive(Default)]
struct RegistryInner {
    map: HashMap<String, PendingInteraction>,
}

/// Cloneable (`Arc<Mutex<…>>`) registry of pending HITL interactions, keyed by
/// interaction_id. Cheap to clone so it can live on [`crate::webhook::AppState`]
/// and be passed into each [`crate::engine::TurnRequest`].
#[derive(Clone, Default)]
pub struct InteractionRegistry {
    inner: Arc<Mutex<RegistryInner>>,
}

impl InteractionRegistry {
    pub fn new() -> Self {
        Self::default()
    }

    /// Register a pending interaction for `run_id`; returns the minted
    /// `interaction_id` and the receiver the driver awaits for the BCS
    /// resolution.
    pub fn register(
        &self,
        run_id: &str,
        kind: InteractionKind,
        engine_request_id: String,
    ) -> (String, oneshot::Receiver<Value>) {
        self.register_operation(run_id, kind, engine_request_id, None)
    }

    /// Preserve the native operation independently of the display title and
    /// the private engine request ID. Existing wire events are unchanged.
    pub(crate) fn register_operation(
        &self,
        run_id: &str,
        kind: InteractionKind,
        engine_request_id: String,
        operation_name: Option<String>,
    ) -> (String, oneshot::Receiver<Value>) {
        let interaction_id = mint_interaction_id();
        let (tx, rx) = oneshot::channel::<Value>();
        let entry = PendingInteraction {
            run_id: run_id.to_string(),
            kind,
            engine_request_id,
            idempotency_key: None,
            resolver: Some(tx),
            operation_name,
        };
        let mut inner = self.inner.lock().unwrap_or_else(|p| p.into_inner());
        inner.map.insert(interaction_id.clone(), entry);
        (interaction_id, rx)
    }

    /// Validate ownership, kind and liveness before offering a decision.
    pub fn pending_operation(
        &self, run_id: &str, id: &str, kind: InteractionKind,
    ) -> Result<Option<String>, BatchError> {
        let inner = self.inner.lock().unwrap_or_else(|p| p.into_inner());
        Ok(inner.pending(run_id, id, kind)?.operation_name.clone())
    }

    /// Claim all live senders under one lock. No sender is taken on validation
    /// failure. Once claimed, delivery can fail and must never be retried.
    pub fn resolve_batch(
        &self, run_id: &str, key: &str, replies: Vec<Resolution>,
    ) -> Result<(), BatchError> {
        if replies.is_empty() || key.trim().is_empty() { return Err(BatchError::Invalid); }
        let claimed = {
            let mut inner = self.inner.lock().unwrap_or_else(|p| p.into_inner());
            let mut seen = std::collections::HashSet::new();
            for reply in &replies {
                if !seen.insert(&reply.interaction_id) { return Err(BatchError::Invalid); }
                inner.pending(run_id, &reply.interaction_id, reply.kind)?;
            }
            let mut claimed = Vec::with_capacity(replies.len());
            for reply in replies {
                // Both the entry and sender were checked under this lock.
                let entry = inner.map.get_mut(&reply.interaction_id).ok_or(BatchError::Invalid)?;
                let tx = entry.resolver.take().ok_or(BatchError::Invalid)?;
                entry.idempotency_key = Some(key.to_owned());
                claimed.push((tx, reply.value));
            }
            claimed
        };
        for (tx, value) in claimed {
            tx.send(value).map_err(|_| BatchError::DeliveryUnknown)?;
        }
        Ok(())
    }

    pub(crate) fn forget_run(&self, run_id: &str) {
        let mut inner = self.inner.lock().unwrap_or_else(|p| p.into_inner());
        inner.map.retain(|_, entry| entry.run_id != run_id);
    }

    /// Deliver `resolution` to the parked driver for `interaction_id`. The
    /// first delivery returns [`ResolveOutcome::Delivered`]; any subsequent
    /// resolve of an already-delivered interaction returns
    /// [`ResolveOutcome::Duplicate`] with no re-delivery (idempotent replay,
    /// spec §5.1); an unknown id returns [`ResolveOutcome::Unknown`].
    ///
    /// Mutex poison is recovered (consistent with the rest of the crate) so a
    /// panicking holder never wedges the registry.
    pub fn resolve(
        &self,
        interaction_id: &str,
        idempotency_key: &str,
        resolution: Value,
    ) -> ResolveOutcome {
        let mut inner = self.inner.lock().unwrap_or_else(|p| p.into_inner());
        let Some(entry) = inner.map.get_mut(interaction_id) else {
            return ResolveOutcome::Unknown;
        };
        let Some(resolver) = entry.resolver.take() else {
            // Already delivered (by a prior resolve or invalidate_run): replay.
            return ResolveOutcome::Duplicate;
        };
        // Send the resolution to the parked driver. The receiver is only
        // dropped if the driver task already exited (e.g. engine crash) — in
        // that case the value is simply dropped and the interaction is closed.
        let _ = resolver.send(resolution);
        entry.idempotency_key = Some(idempotency_key.to_string());
        ResolveOutcome::Delivered
    }

    /// Release every pending interaction of `run_id` with `fallback` (deny on
    /// abort/deadline per spec §6.3) so the driver's `resolution_rx` never
    /// blocks on a dead receiver. Entries are retained (resolver cleared) so
    /// a late BCS resolve resolves to [`ResolveOutcome::Duplicate`] rather
    /// than surfacing as `Unknown`.
    pub fn invalidate_run(&self, run_id: &str, fallback: Value) {
        let mut inner = self.inner.lock().unwrap_or_else(|p| p.into_inner());
        for entry in inner.map.values_mut() {
            if entry.run_id == run_id {
                if let Some(resolver) = entry.resolver.take() {
                    let _ = resolver.send(fallback.clone());
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use bcs_protocol::stream::InteractionKind;
    use serde_json::json;

    #[tokio::test]
    async fn resolve_delivers_and_duplicate_key_replays() {
        let reg = InteractionRegistry::new();
        let (iid, rx) = reg.register("run-1", InteractionKind::Exec, "engine-req-1".into());
        assert!(matches!(
            reg.resolve(&iid, "key-1", json!({"decision":"allow_once"})),
            ResolveOutcome::Delivered
        ));
        assert_eq!(rx.await.unwrap()["decision"], json!("allow_once"));
        // 同 key 重复 → Duplicate（不再投递）
        assert!(matches!(
            reg.resolve(&iid, "key-1", json!({"decision":"allow_once"})),
            ResolveOutcome::Duplicate
        ));
        // 未知 id → Unknown
        assert!(matches!(
            reg.resolve("int-nope", "key-2", json!({"decision":"deny"})),
            ResolveOutcome::Unknown
        ));
    }

    #[tokio::test]
    async fn invalidate_run_releases_parked_with_fallback_and_late_resolve_is_duplicate() {
        let reg = InteractionRegistry::new();
        let (iid, rx) = reg.register("run-x", InteractionKind::Exec, "e-1".into());
        reg.invalidate_run("run-x", json!({"decision": "deny"}));
        // Driver receives the fallback, not a recv error.
        assert_eq!(rx.await.unwrap()["decision"], json!("deny"));
        // Late BCS resolve → Duplicate (not Unknown) — the run was abandoned,
        // not the interaction id.
        assert!(matches!(
            reg.resolve(&iid, "k", json!({"decision":"allow_once"})),
            ResolveOutcome::Duplicate
        ));
    }

    #[test]
    fn invalidate_run_is_scoped_to_run_id() {
        let reg = InteractionRegistry::new();
        let (_i_a, _r_a) = reg.register("run-a", InteractionKind::Exec, "e-a".into());
        let (_i_b, mut r_b) = reg.register("run-b", InteractionKind::Exec, "e-b".into());
        reg.invalidate_run("run-a", json!({"decision":"deny"}));
        // run-b is untouched: its resolver is still held, so a first resolve
        // delivers normally.
        assert!(matches!(
            reg.resolve(&_i_b, "k", json!({"decision":"allow_once"})),
            ResolveOutcome::Delivered
        ));
        assert_eq!(r_b.try_recv().unwrap()["decision"], json!("allow_once"));
    }

    #[test]
    fn minted_ids_are_prefixed_int_and_unique() {
        let a = mint_interaction_id();
        let b = mint_interaction_id();
        assert!(a.starts_with("int-"), "a = {a}");
        assert!(b.starts_with("int-"), "b = {b}");
        assert_ne!(a, b, "ids must be unique");
        // simple() form is 32 lowercase hex chars, no hyphens.
        assert_eq!(a.len(), "int-".len() + 32);
        assert!(!a["int-".len()..].contains('-'));
    }
}

#[cfg(test)]
mod batch_tests {
    use super::*;
    use InteractionKind::{AskUser, Exec};
    use serde_json::json;

    fn item(id: &str, kind: InteractionKind) -> Resolution {
        Resolution { interaction_id: id.to_owned(), kind, value: json!({"id":id}) }
    }

    #[tokio::test]
    async fn batch_is_scoped_validated_and_claimed_exactly_once() {
        let reg = InteractionRegistry::new();
        let (a, mut rx) = reg.register_operation("run", Exec, "private".into(), Some("Edit".into()));
        let (b, ry) = reg.register("run", AskUser, "b".into());
        let (other, _rz) = reg.register("other", Exec, "c".into());
        assert_eq!(reg.pending_operation("run", &a, Exec).unwrap().as_deref(), Some("Edit"));
        assert_eq!(reg.pending_operation("run", &b, AskUser), Ok(None));
        assert_eq!(reg.pending_operation("run", &other, Exec), Err(BatchError::Invalid));
        for second in [item(&a, Exec), item(&b, Exec), item(&other, Exec), item("unknown", Exec)] {
            assert_eq!(reg.resolve_batch("run", "key", vec![item(&a, Exec), second]), Err(BatchError::Invalid));
            assert!(matches!(rx.try_recv(), Err(oneshot::error::TryRecvError::Empty)));
        }
        reg.resolve_batch("run", "key", vec![item(&b, AskUser), item(&a, Exec)]).unwrap();
        assert_eq!(rx.await.unwrap()["id"], a);
        assert_eq!(ry.await.unwrap()["id"], b);
        assert_eq!(reg.resolve_batch("run", "again", vec![item(&a, Exec)]), Err(BatchError::Invalid));
        assert_eq!(reg.resolve(&a, "again", Value::Null), ResolveOutcome::Duplicate);
        reg.forget_run("run");
        assert_eq!(reg.resolve(&a, "again", Value::Null), ResolveOutcome::Unknown);
        assert!(reg.pending_operation("other", &other, Exec).is_ok());
    }

    #[test]
    fn closed_or_revoked_driver_invalidates_the_entire_claim() {
        let reg = InteractionRegistry::new();
        let (a, mut rx) = reg.register("run", Exec, "a".into());
        let (b, ry) = reg.register("run", AskUser, "b".into());
        drop(ry);
        assert_eq!(reg.resolve_batch("run", "key", vec![]), Err(BatchError::Invalid));
        assert_eq!(reg.resolve_batch("run", "", vec![item(&a, Exec)]), Err(BatchError::Invalid));
        assert_eq!(reg.resolve_batch("run", "key", vec![item(&a, Exec), item(&b, AskUser)]), Err(BatchError::Invalid));
        reg.invalidate_run("run", json!("deny"));
        assert_eq!(rx.try_recv().unwrap(), "deny");
        assert_eq!(reg.resolve_batch("run", "key", vec![item(&a, Exec)]), Err(BatchError::Invalid));
    }
}
