//! Durable generation for Inbox writers sharing one Cell keyspace.

use crate::{
    capability,
    error::{from_read, from_write},
    layout::KeyLayout,
};
use bcs_service_api::port::repo::distributed::common::StoreError;
use bcs_store_api::{
    StoreCapability, StoreError as PluginError, WriteOutcome, document::DocumentStorePlugin,
};
use serde::{Deserialize, Serialize};
use std::{num::NonZeroU64, time::Duration};

const MAX_ATTEMPTS: u32 = 8;
const TIMEOUT: Duration = Duration::from_secs(5);

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Generation {
    #[serde(rename = "gen")]
    major: NonZeroU64,
    owner: String,
    revision: u64,
    min_gen: u64,
}

/// Acquires the generation for one active ownership grant. Supply the grant's
/// revision, rather than a newer snapshot revision for an unrelated change.
/// A later owner must provide a floor above the last generation it is replacing
/// when its store can lag replication. A retry of the same grant reuses the
/// committed generation and never writes a second increment.
///
/// The caller's authorization predicate must remain tied to this exact Cell,
/// owner and grant. It is checked before reading, before attempting a CAS and
/// before issuing a writer permit. A CAS already sent cannot be canceled by a
/// local check. This document does not provide cross-key or cross-replica
/// atomicity with stream writes.
pub async fn ensure_cell_generation(
    documents: &dyn DocumentStorePlugin,
    layout: &KeyLayout,
    owner: &str,
    revision: u64,
    min_gen: u64,
    is_current: impl Fn() -> bool,
) -> Result<NonZeroU64, StoreError> {
    if owner.is_empty()
        || owner.len() > 32
        || !owner
            .bytes()
            .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'-')
        || (revision == 0 && min_gen > 1)
    {
        return Err(invalid("cell_generation_grant"));
    }
    capability::require(&[(documents, StoreCapability::DocumentCas)])?;
    let key = layout.cell_generation();
    let min_gen = generation_floor(revision, min_gen);
    let acquire = async {
        let mut uncertain = false;
        for attempt in 0..MAX_ATTEMPTS {
            authorize(is_current())?;
            let current = documents.read_document(&key).await.map_err(|error| {
                if uncertain {
                    unknown()
                } else {
                    from_read(&error)
                }
            })?;
            authorize(is_current())?;
            let (version, next) = match current {
                Some(value) => {
                    let generation: Generation = serde_json::from_value(value.value)
                        .map_err(|_| invalid("cell_generation_document"))?;
                    if generation.min_gen < generation_floor(generation.revision, 0)
                        || generation.major.get() < generation.min_gen
                    {
                        return Err(invalid("cell_generation_document"));
                    }
                    if revision < generation.revision {
                        return Err(fenced());
                    }
                    if revision == generation.revision {
                        return if owner == generation.owner && min_gen == generation.min_gen {
                            Ok(generation.major)
                        } else {
                            Err(fenced())
                        };
                    }
                    let next = generation
                        .major
                        .get()
                        .checked_add(1)
                        .ok_or_else(|| invalid("cell_generation_exhausted"))?;
                    (Some(value.version), next)
                }
                None => (None, min_gen),
            };
            let major = NonZeroU64::new(next.max(min_gen))
                .ok_or_else(|| invalid("cell_generation_document"))?;
            let value = serde_json::to_value(Generation {
                major,
                owner: owner.into(),
                revision,
                min_gen,
            })
            .map_err(|_| invalid("cell_generation_document"))?;
            authorize(is_current())?;
            let result = match version {
                Some(version) => documents.replace_document(&key, version, &value).await,
                None => documents.create_document(&key, &value).await,
            };
            match result {
                Ok(WriteOutcome::Applied { .. }) => {
                    authorize(is_current())?;
                    return Ok(major);
                }
                Ok(WriteOutcome::ConditionNotMet) => {}
                Err(PluginError::OutcomeUnknown(_)) => uncertain = true,
                Err(error) => {
                    return Err(if uncertain {
                        unknown()
                    } else {
                        from_write(&error, "cell_generation")
                    });
                }
            }
            if attempt + 1 < MAX_ATTEMPTS {
                tokio::time::sleep(Duration::from_millis(5 << attempt)).await;
            }
        }
        Err(if uncertain {
            unknown()
        } else {
            StoreError::NotApplied {
                code: "cell_generation_contended".into(),
            }
        })
    };
    tokio::time::timeout(TIMEOUT, acquire)
        .await
        .map_err(|_| unknown())?
}

fn generation_floor(revision: u64, requested: u64) -> u64 {
    requested.max(if revision == 0 { 1 } else { 2 })
}

fn authorize(current: bool) -> Result<(), StoreError> {
    if current { Ok(()) } else { Err(fenced()) }
}

pub(crate) fn fenced() -> StoreError {
    StoreError::NotApplied {
        code: "cell_write_fenced".into(),
    }
}

fn invalid(code: &str) -> StoreError {
    StoreError::Invalid { code: code.into() }
}

fn unknown() -> StoreError {
    StoreError::OutcomeUnknown {
        operation_id: "cell_generation".into(),
    }
}
