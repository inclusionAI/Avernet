//! Opaque, versioned SSE `id:` and `Last-Event-ID` values.
//!
//! Format 1 is `1.<base64url("<task id>:<position>")>` for the legacy
//! `tbase` backend at generation `1`. Format 2 is
//! `2.<base64url(JSON)>` with string fields `tid`, `backend`, `generation`
//! and opaque `value`. Both formats encode the session in the task ID
//! and use unpadded base64url. The client can send either ID back unchanged.

use base64::Engine;
use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use bcs_dist_model::{BackendId, LogGeneration, ReplayToken, Sid, TaskCursor, Tid};
use serde::{Deserialize, Serialize};

const V1: &str = "1.";
const V2: &str = "2.";
const LEGACY_BACKEND: &str = "tbase";
const LEGACY_GENERATION: &str = "1";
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
/// Legacy cursors retain their existing encoding.
pub fn encode(cursor: &TaskCursor) -> Option<String> {
    let tid = &cursor.tid.0;
    let token = &cursor.token;
    if tid.len() > MAX_BODY_BYTES || token.value.len() > MAX_BODY_BYTES {
        return None;
    }
    let (sid, part) = tid.rsplit_once('.')?;
    if sid.is_empty() || part.is_empty() || sid != cursor.sid.0 {
        return None;
    }
    if token.backend.0 == LEGACY_BACKEND
        && token.generation.0 == LEGACY_GENERATION
        && !tid.contains(':')
        && is_position(&token.value)
    {
        return encode_body(V1, format!("{tid}:{}", token.value).as_bytes());
    }
    if !is_token_label(&token.backend.0) || !is_token_label(&token.generation.0) {
        return None;
    }
    v2_session(tid)?;
    let body = serde_json::to_vec(&WireCursor {
        tid,
        backend: &token.backend.0,
        generation: &token.generation.0,
        value: &token.value,
    }).ok()?;
    encode_body(V2, &body)
}

fn encode_body(version: &str, body: &[u8]) -> Option<String> {
    (body.len() <= MAX_BODY_BYTES).then(|| format!("{version}{}", URL_SAFE_NO_PAD.encode(body)))
}

/// Decodes supported IDs within the header budget. Invalid IDs fall back
/// to snapshot behavior at the HTTP boundary.
pub fn decode(id: &str) -> Option<TaskCursor> {
    if id.len() > MAX_ENCODED_BYTES {
        return None;
    }
    if let Some(encoded) = id.strip_prefix(V1) {
        return decode_v1(&URL_SAFE_NO_PAD.decode(encoded).ok()?);
    }
    decode_v2(&URL_SAFE_NO_PAD.decode(id.strip_prefix(V2)?).ok()?)
}

fn decode_v1(body: &[u8]) -> Option<TaskCursor> {
    let (tid, position) = std::str::from_utf8(body).ok()?.rsplit_once(':')?;
    let (sid, part) = tid.rsplit_once('.')?;
    if sid.is_empty() || part.is_empty() || !is_position(position) {
        return None;
    }
    Some(TaskCursor {
        sid: Sid(sid.to_owned()),
        tid: Tid(tid.to_owned()),
        token: ReplayToken {
            backend: BackendId(LEGACY_BACKEND.to_owned()),
            generation: LogGeneration(LEGACY_GENERATION.to_owned()),
            value: position.to_owned(),
        },
    })
}

fn decode_v2(body: &[u8]) -> Option<TaskCursor> {
    let WireCursor { tid, backend, generation, value }: WireCursor<String> =
        serde_json::from_slice(body).ok()?;
    if !is_token_label(&backend) || !is_token_label(&generation) {
        return None;
    }
    Some(TaskCursor {
        sid: v2_session(&tid)?,
        tid: Tid(tid),
        token: ReplayToken {
            backend: BackendId(backend),
            generation: LogGeneration(generation),
            value,
        },
    })
}

fn v2_session(tid: &str) -> Option<Sid> {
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

/// `<digits>-<digits>`.
fn is_position(value: &str) -> bool {
    let digits = |s: &str| !s.is_empty() && s.len() <= 20 && s.bytes().all(|b| b.is_ascii_digit());
    value.split_once('-').is_some_and(|(a, b)| digits(a) && digits(b))
}
