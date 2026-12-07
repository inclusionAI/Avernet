//! Opaque, versioned SSE `id:` and `Last-Event-ID` values.
//!
//! Encoding emits version 3: `3.<base64url(binary)>`. The binary frame carries
//! the task ID, backend label, generation and opaque replay value without a
//! second JSON escaping layer. A 64-character lowercase hex generation is sent
//! as its 32 raw bytes; any other generation label is sent verbatim.
//!
//! Version 2 (`2.<base64url(JSON)>`) remains decodable so a cursor emitted
//! before a rolling upgrade continues to resume. Version 3 is strictly shorter
//! than version 2 for every cursor that version 2 encoded.

use base64::Engine;
use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use bcs_dist_model::{BackendId, LogGeneration, ReplayToken, Sid, TaskCursor, Tid};
use serde::{Deserialize, Serialize};

const V2: &str = "2.";
const V3: &str = "3.";
const MAX_ENCODED_BYTES: usize = 1024;
const MAX_BODY_BYTES: usize = (MAX_ENCODED_BYTES - V3.len()) * 3 / 4;
const MAX_TASK_ID_BYTES: usize = 200;
const GENERATION_HEX_BYTES: usize = 32;
const FLAG_GENERATION_HEX: u8 = 0x01;
const HEX_DIGITS: &[u8; 16] = b"0123456789abcdef";

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct WireCursor<T> {
    tid: T,
    backend: T,
    generation: T,
    value: T,
}

/// Encodes the cursor in version 3 when its task binding and fields fit.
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
    let generation = generation_bytes(&token.generation.0);
    let mut body = Vec::new();
    body.push(if generation.is_some() { FLAG_GENERATION_HEX } else { 0 });
    push_len_bytes(&mut body, token.backend.0.as_bytes());
    match generation {
        Some(bytes) => body.extend_from_slice(&bytes),
        None => push_len_bytes(&mut body, token.generation.0.as_bytes()),
    }
    push_len_bytes(&mut body, token.value.as_bytes());
    push_len_bytes(&mut body, tid.as_bytes());
    (body.len() <= MAX_BODY_BYTES).then(|| format!("{V3}{}", URL_SAFE_NO_PAD.encode(body)))
}

/// Decodes supported IDs within the header budget. Invalid IDs fall back
/// to snapshot behavior at the HTTP boundary.
pub fn decode(id: &str) -> Option<TaskCursor> {
    if id.len() > MAX_ENCODED_BYTES {
        return None;
    }
    if let Some(body) = id.strip_prefix(V2) {
        return decode_v2(body);
    }
    decode_v3(id.strip_prefix(V3)?)
}

fn decode_v2(encoded: &str) -> Option<TaskCursor> {
    let body = URL_SAFE_NO_PAD.decode(encoded).ok()?;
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

fn decode_v3(encoded: &str) -> Option<TaskCursor> {
    let body = URL_SAFE_NO_PAD.decode(encoded).ok()?;
    let mut reader = Reader::new(&body);
    let flags = reader.byte()?;
    if flags & !FLAG_GENERATION_HEX != 0 {
        return None;
    }
    let backend = reader.utf8()?.to_owned();
    let generation = if flags & FLAG_GENERATION_HEX != 0 {
        hex_of(reader.take(GENERATION_HEX_BYTES)?)
    } else {
        reader.utf8()?.to_owned()
    };
    let value = reader.utf8()?.to_owned();
    let tid = reader.utf8()?.to_owned();
    if !reader.is_empty() || !is_token_label(&backend) || !is_token_label(&generation) {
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

fn generation_bytes(text: &str) -> Option<[u8; GENERATION_HEX_BYTES]> {
    let bytes = text.as_bytes();
    if bytes.len() != GENERATION_HEX_BYTES * 2 {
        return None;
    }
    let mut out = [0; GENERATION_HEX_BYTES];
    for (slot, pair) in out.iter_mut().zip(bytes.chunks_exact(2)) {
        *slot = hex_value(pair[0])? << 4 | hex_value(pair[1])?;
    }
    Some(out)
}

fn hex_value(byte: u8) -> Option<u8> {
    match byte {
        b'0'..=b'9' => Some(byte - b'0'),
        b'a'..=b'f' => Some(byte - b'a' + 10),
        _ => None,
    }
}

fn hex_of(bytes: &[u8]) -> String {
    let mut out = String::with_capacity(bytes.len() * 2);
    for byte in bytes {
        out.push(HEX_DIGITS[(byte >> 4) as usize] as char);
        out.push(HEX_DIGITS[(byte & 0x0f) as usize] as char);
    }
    out
}

fn push_len_bytes(out: &mut Vec<u8>, bytes: &[u8]) {
    push_varint(out, bytes.len() as u64);
    out.extend_from_slice(bytes);
}

fn push_varint(out: &mut Vec<u8>, mut value: u64) {
    loop {
        let mut byte = (value & 0x7f) as u8;
        value >>= 7;
        if value != 0 {
            byte |= 0x80;
        }
        out.push(byte);
        if value == 0 {
            break;
        }
    }
}

struct Reader<'a> {
    bytes: &'a [u8],
    pos: usize,
}

impl<'a> Reader<'a> {
    fn new(bytes: &'a [u8]) -> Self {
        Self { bytes, pos: 0 }
    }

    fn take(&mut self, len: usize) -> Option<&'a [u8]> {
        let end = self.pos.checked_add(len)?;
        let slice = self.bytes.get(self.pos..end)?;
        self.pos = end;
        Some(slice)
    }

    fn byte(&mut self) -> Option<u8> {
        Some(self.take(1)?[0])
    }

    fn varint(&mut self) -> Option<usize> {
        let mut value: u64 = 0;
        let mut shift: u32 = 0;
        loop {
            let byte = self.byte()?;
            if shift >= 64 {
                return None;
            }
            value |= u64::from(byte & 0x7f) << shift;
            if byte & 0x80 == 0 {
                break;
            }
            shift = shift.checked_add(7)?;
            if shift >= 64 {
                return None;
            }
        }
        usize::try_from(value).ok()
    }

    fn bytes(&mut self) -> Option<&'a [u8]> {
        let len = self.varint()?;
        self.take(len)
    }

    fn utf8(&mut self) -> Option<&'a str> {
        std::str::from_utf8(self.bytes()?).ok()
    }

    fn is_empty(&self) -> bool {
        self.pos == self.bytes.len()
    }
}

fn session_for_task(tid: &str) -> Option<Sid> {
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
