//! Transport-neutral write contract for the Fuse Card catalog.

use std::collections::BTreeMap;

use async_trait::async_trait;
use serde_json::Value;

/// Resource identity used by the catalog Card write contract.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum FuseCardResourceType {
    Agent,
    Group,
}

/// A complete Card publication payload. The writer must not infer omitted
/// metadata; callers reconstruct authoritative state before enqueueing an id.
#[derive(Debug, Clone, PartialEq)]
pub struct FuseCardCatalogWriteRequest {
    pub resource_type: FuseCardResourceType,
    pub labels: BTreeMap<String, Vec<String>>,
    pub card: Value,
}

/// A successful catalog write acknowledgement. A negative acknowledgement is
/// represented by the port's error type, matching the existing V2 HTTP adapter.
#[derive(Debug, Clone, PartialEq)]
pub struct FuseCardCatalogWriteAck {
    pub saved: bool,
    pub card_version: u64,
    pub warnings_json: Value,
    pub deleted: bool,
}

impl FuseCardCatalogWriteAck {
    /// Acknowledge an upsert. `warnings_json` preserves Fuse-provided JSON;
    /// `Value::Null` means warnings were absent from the transport response.
    pub fn saved(card_version: u64, warnings_json: Value) -> Self {
        Self { saved: true, card_version, warnings_json, deleted: false }
    }

    /// Acknowledge a successful delete.
    pub fn deleted() -> Self {
        Self { saved: false, card_version: 0, warnings_json: Value::Null, deleted: true }
    }
}

/// Transport-independent catalog write failure. All errors are retryable by the
/// existing bounded Card sync worker unless the caller explicitly changes that policy.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum FuseCardCatalogWriteError {
    #[error("Fuse Card catalog transport failed: {0}")]
    Transport(String),
    #[error("Fuse Card catalog returned an invalid acknowledgement: {0}")]
    InvalidAck(String),
}

#[async_trait]
pub trait FuseCardCatalogWritePort: Send + Sync {
    async fn upsert(
        &self,
        card_id: &str,
        request: FuseCardCatalogWriteRequest,
    ) -> Result<FuseCardCatalogWriteAck, FuseCardCatalogWriteError>;

    async fn delete(
        &self,
        card_id: &str,
    ) -> Result<FuseCardCatalogWriteAck, FuseCardCatalogWriteError>;
}
