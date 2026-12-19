use crate::{codec::decode_json, error, layout::KeyLayout};
use bcs_dist_model::{SessionSpec, Sid, TimestampMillis};
use bcs_service_api::port::repo::distributed::common::StoreError;
use bcs_store_api::{JsonStorage, StoreCapability, StorePlugin, StoreResult, WriteOutcome, document::DocumentStorePlugin};
use std::{collections::HashMap, sync::{Arc, Mutex}, time::Duration};

#[derive(Default, Clone)]
pub(crate) struct Deadlines {
    entries: Arc<Mutex<HashMap<Sid, TimestampMillis>>>,
    pub(crate) require_spec: bool,
}

impl Deadlines {
    pub(crate) fn remember(&self, spec: &SessionSpec) {
        if let Ok(mut entries) = self.entries.lock() {
            if entries.len() >= 8192 && !entries.contains_key(&spec.sid) {
                entries.clear();
            }
            entries.insert(spec.sid.clone(), spec.expires_at_ms);
        }
    }

    pub(crate) async fn get(
        &self, sid: &Sid, layout: &KeyLayout, documents: &dyn DocumentStorePlugin,
    ) -> Result<TimestampMillis, StoreError> {
        let cached = self.entries.lock().ok().and_then(|entries| entries.get(sid).copied());
        let deadline = if let Some(deadline) = cached {
            deadline
        } else if documents.fixed_expiry().is_some() {
            let key = layout.spec(sid)?;
            let row = tokio::time::timeout(Duration::from_millis(500), documents.read_document(&key))
                .await.map_err(|_| StoreError::NotApplied { code: "session_spec_timeout".into() })?
                .map_err(|err| error::from_read(&err))?;
            let Some(row) = row else {
                if !self.require_spec { return Ok(TimestampMillis(0)); }
                return Err(StoreError::NotApplied { code: "session_spec_missing".into() });
            };
            let spec: SessionSpec = decode_json(row.value)?;
            if spec.sid != *sid {
                return Err(StoreError::Invalid { code: "session_spec_identity".into() });
            }
            self.remember(&spec);
            spec.expires_at_ms
        } else {
            TimestampMillis(0)
        };
        if expired(documents, deadline)? {
            return Err(StoreError::NotApplied { code: "session_expired".into() });
        }
        Ok(deadline)
    }
}

pub(crate) fn expired(store: &dyn StorePlugin, deadline: TimestampMillis) -> Result<bool, StoreError> {
    if deadline.0 == 0 { return Ok(false); }
    let provider = store.fixed_expiry().ok_or_else(|| StoreError::Invalid { code: "fixed_expiry_required".into() })?;
    Ok(deadline.0 <= provider.now_ms().map_err(|err| error::from_read(&err))?)
}

pub(crate) fn elapsed(deadline: TimestampMillis, now: TimestampMillis) -> bool {
    deadline.0 != 0 && deadline <= now
}

pub(crate) async fn create(
    documents: &dyn DocumentStorePlugin, key: &str, value: &serde_json::Value, deadline: TimestampMillis,
) -> StoreResult<WriteOutcome> {
    if deadline.0 == 0 {
        return documents.create_document(key, value).await;
    }
    documents.fixed_expiry()
        .ok_or(bcs_store_api::StoreError::Unsupported(StoreCapability::FixedExpiry))?
        .create_until(key, value, JsonStorage::Document, deadline.0).await
}

pub(crate) async fn stream(
    streams: &dyn StorePlugin, key: &str, deadline: TimestampMillis, access: bcs_store_api::StreamAccess,
) -> Result<(), StoreError> {
    if deadline.0 != 0 {
        let uncertain = || StoreError::OutcomeUnknown { operation_id: key.to_owned() };
        let provider = streams.fixed_expiry().ok_or_else(uncertain)?;
        tokio::time::timeout(Duration::from_millis(500), provider.ensure_stream_expiry(key, deadline.0, access))
            .await.map_err(|_| uncertain())?.map_err(|_| uncertain())?;
    }
    Ok(())
}
