//! Stored shapes shared by the Gateway, the Connector and the Worker.
//!
//! | Key | Stored form |
//! | --- | --- |
//! | `admit` | bytes of `{"digest","sid","tid"}` (decision 24: no stream id) |
//! | `inbox` entry | fields `v`, `kind`, `input_id`, `tid`, `digest`, `hop`, `body` (JSON of `InputBody`) |
//! | `wake` entry | field `sid` |
//! | `spec` | JSON of `SessionSpec` |
//! | `task` | JSON of `TaskSnapshot` |
//! | `ev` entry | id `<commit_seq>-<index>`; fields `v`, `tid`, `kind`, `hop`, `body` (JSON of `OutputBody`) |
//!
//! `kind`, `input_id` and `tid` are flat fields so entries can be inspected; the
//! decoder rebuilds the envelope from `body`, `digest`, the flat ids and the
//! session the key belongs to.

mod admit;
mod ev;
mod inbox;
mod json;

pub use admit::AdmitRecord;
pub use ev::{decode_ev_entry, encode_ev_entry, ev_entry_tid, event_id, stream_id};
pub use inbox::{decode_inbox_entry, encode_inbox_entry, encode_wake_entry};
pub use json::{decode_json, encode_json};

use bcs_dist_model::HopMetadata;
use bcs_service_api::port::repo::distributed::common::StoreError;
use std::collections::BTreeMap;

const MAX_HOP_BYTES: usize = 192;

pub(crate) fn encode_hop(hop: &HopMetadata) -> Result<Vec<u8>, StoreError> {
    let encoded = serde_json::to_vec(hop).map_err(|_| invalid("hop_encode"))?;
    if encoded.len() > MAX_HOP_BYTES {
        return Err(invalid("hop_size"));
    }
    Ok(encoded)
}

pub fn decode_hop(fields: &BTreeMap<String, Vec<u8>>) -> Result<HopMetadata, StoreError> {
    let bytes = fields.get("hop").filter(|bytes| bytes.len() <= MAX_HOP_BYTES)
        .ok_or_else(|| invalid("hop_size"))?;
    serde_json::from_slice(bytes).map_err(|_| invalid("hop_decode"))
}

/// The schema version shared by distributed stream entries and documents.
pub const SCHEMA_VERSION: u32 = 1;

fn supported(version: u32) -> Result<(), StoreError> {
    if version == SCHEMA_VERSION {
        Ok(())
    } else {
        Err(StoreError::UnsupportedFormat { format: version })
    }
}

fn invalid(code: &str) -> StoreError {
    StoreError::Invalid {
        code: code.to_owned(),
    }
}
