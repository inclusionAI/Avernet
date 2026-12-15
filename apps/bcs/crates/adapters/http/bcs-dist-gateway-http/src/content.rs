//! The JSON carried in task snapshots and artifact events.
//!
//! The injected output adapter formats neutral Worker output before this HTTP
//! boundary. This file only decodes those formatted fields for the A2A envelope:
//!
//! ```json
//! // task snapshot (display state)
//! { "artifacts": [<A2A Artifact>], "history": [<A2A Message>], "status_message": <A2A Message> }
//! // artifact event content
//! { "artifact": <A2A Artifact>, "append": true, "last_chunk": false }
//! ```
//!
//! Snapshot fields are optional. Artifact events require both boolean flags.

use a2a::{Artifact, Message};
use bcs_dist_model::Payload;
use serde::de::DeserializeOwned;
use serde_json::Value;
use std::collections::HashMap;

#[derive(Debug, Default)]
pub(crate) struct Display {
    pub artifacts: Option<Vec<Artifact>>,
    pub history: Option<Vec<Message>>,
    pub status_message: Option<Message>,
}

fn field<T: DeserializeOwned>(object: &Value, name: &str) -> Option<T> {
    let value = object.get(name).filter(|v| !v.is_null())?;
    match T::deserialize(value) {
        Ok(parsed) => Some(parsed),
        Err(_) => {
            tracing::warn!(field = name, "dropping unreadable display content");
            None
        }
    }
}

pub(crate) fn display(snapshot: &Payload) -> Display {
    let Payload::Inline(value) = snapshot else {
        return Display::default();
    };
    Display {
        artifacts: field(value, "artifacts"),
        history: field(value, "history"),
        status_message: field(value, "status_message"),
    }
}

#[derive(Debug, serde::Deserialize)]
pub(crate) struct ArtifactUpdate {
    pub artifact: Artifact,
    pub append: bool,
    pub last_chunk: bool,
    pub metadata: Option<HashMap<String, Value>>,
}
