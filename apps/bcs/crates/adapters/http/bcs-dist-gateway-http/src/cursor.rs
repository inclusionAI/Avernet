//! Opaque, versioned SSE `id:` and `Last-Event-ID` values.
//!
//! The wire format is `2.<base64url(JSON)>` with string fields `tid`,
//! `backend`, `generation` and opaque `value`. The task ID encodes the
//! session, and the base64url payload is unpadded. Clients can send the ID
//! back unchanged to resume.

use base64::Engine;
use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use bcs_dist_model::{BackendId, LogGeneration, ReplayToken, Sid, TaskCursor, Tid};
use serde::{Deserialize, Serialize};

const V2: &str = "2.";
const MAX_ENCODED_BYTES: usize = 1024;
const MAX_BODY_BYTES: usize = (MAX_ENCODED_BYTES - V2.len()) * 3 / 4;
const MAX_TASK_ID_BYTES: usize = 200;

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct WireCursor<T> {
    tid: T,
    backend: T,
    generation: T,
    value: T,
}

/// Encodes the cursor when its task binding and fields fit the wire format.
pub fn encode(cursor: &TaskCursor) -> Option<String> {
    let tid = &cursor.tid.0;
    let token = &cursor.token;
    if token.value.len() > MAX_BODY_BYTES
        || !is_token_label(&token.backend.0)
        || !is_token_label(&token.generation.0)
        || session_for_task(tid)? != cursor.sid
    {
        return None;
    }
    let body = serde_json::to_vec(&WireCursor {
        tid,
        backend: &token.backend.0,
        generation: &token.generation.0,
        value: &token.value,
    }).ok()?;
    (body.len() <= MAX_BODY_BYTES).then(|| format!("{V2}{}", URL_SAFE_NO_PAD.encode(body)))
}

/// Decodes supported IDs within the header budget. Invalid IDs fall back
/// to snapshot behavior at the HTTP boundary.
pub fn decode(id: &str) -> Option<TaskCursor> {
    if id.len() > MAX_ENCODED_BYTES {
        return None;
    }
    let body = URL_SAFE_NO_PAD.decode(id.strip_prefix(V2)?).ok()?;
    let WireCursor { tid, backend, generation, value }: WireCursor<String> =
        serde_json::from_slice(&body).ok()?;
    if !is_token_label(&backend) || !is_token_label(&generation) {
        return None;
    }
    Some(TaskCursor {
        sid: session_for_task(&tid)?,
        tid: Tid(tid),
        token: ReplayToken {
            backend: BackendId(backend),
            generation: LogGeneration(generation),
            value,
        },
    })
}

pub(crate) fn session_for_task(tid: &str) -> Option<Sid> {
    if tid.len() > MAX_TASK_ID_BYTES {
        return None;
    }
    let (sid, task_part) = tid.rsplit_once('.')?;
    let sid = Sid(sid.to_owned());
    let (_, digits, session_part) = sid.parts().ok()?;
    let plain = |part: &str| {
        !part.is_empty() && part.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
    };
    (digits.len() <= 9 && plain(session_part) && plain(task_part)).then_some(sid)
}

fn is_token_label(text: &str) -> bool {
    !text.is_empty() && text.len() <= MAX_BODY_BYTES && text.bytes().all(|b| b.is_ascii_graphic())
}
