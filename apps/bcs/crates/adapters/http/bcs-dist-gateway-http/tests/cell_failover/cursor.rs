//! Coverage for the opaque SSE cursor codec exercised by the Cell E2E
//! companion.
//!
//! `Singlebox coverage` runs this test binary with `-Cinstrument-coverage`
//! (`apps/bcs/scripts/cell_e2e_coverage.sh`), so these cases keep the cursor
//! codec's encode/decode branches inside the E2E changed-line report. The
//! codec is a pure boundary function; the malformed frames below cannot be
//! produced by a healthy gateway, so they are driven directly instead of over
//! HTTP.

#![allow(clippy::unwrap_used, reason = "test assertions")]

use base64::Engine;
use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use bcs_dist_gateway_http::cursor;
use bcs_dist_model::{BackendId, LogGeneration, ReplayToken, Sid, TaskCursor, Tid};

const HEX_GENERATION: &str =
    "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";
const MAX_BODY_BYTES: usize = (1024 - 2) * 3 / 4;

fn at(tid: &str, backend: &str, generation: &str, value: &str) -> TaskCursor {
    TaskCursor {
        sid: Sid(tid.rsplit_once('.').unwrap().0.to_owned()),
        tid: Tid(tid.to_owned()),
        token: ReplayToken {
            backend: BackendId(backend.to_owned()),
            generation: LogGeneration(generation.to_owned()),
            value: value.to_owned(),
        },
    }
}

fn wire_v3(body: &[u8]) -> String {
    format!("3.{}", URL_SAFE_NO_PAD.encode(body))
}

fn wire_v2(json: &str) -> String {
    format!("2.{}", URL_SAFE_NO_PAD.encode(json))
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

fn push_len(out: &mut Vec<u8>, bytes: &[u8]) {
    push_varint(out, bytes.len() as u64);
    out.extend_from_slice(bytes);
}

fn body_of(wire: &str) -> Vec<u8> {
    URL_SAFE_NO_PAD.decode(wire.strip_prefix("3.").unwrap()).unwrap()
}

#[test]
fn v3_round_trips_compact_and_verbatim_generations() {
    let tid = "s0042.7f3a9c.b21e";
    let task_feed_value =
        format!(r#"{{"tid":"{tid}","after":{{"commit":12,"index":1}},"note":"你好\nline"}}"#);

    let hex = at(tid, "bcs-task-feed-v1", HEX_GENERATION, &task_feed_value);
    let encoded = cursor::encode(&hex).unwrap();
    assert!(encoded.starts_with("3."));
    assert_eq!(cursor::decode(&encoded), Some(hex.clone()));
    assert_eq!(body_of(&encoded)[0], 0x01, "hex generation sets the flag");

    // A short generation that is not 64 lowercase hex bytes is carried verbatim.
    let short = at(tid, "tbase", "1", "12-1");
    let short_wire = cursor::encode(&short).unwrap();
    assert_eq!(cursor::decode(&short_wire), Some(short.clone()));
    assert_eq!(body_of(&short_wire)[0], 0, "verbatim generation clears the flag");

    // Exactly 64 bytes but not lowercase hex: still verbatim, and this drives
    // the `hex_value` rejection path inside `generation_bytes`.
    for generation in ["z".repeat(64), "A".repeat(64), format!("{HEX_GENERATION}0")] {
        let verbatim = at(tid, "tbase", &generation, "opaque");
        let wire = cursor::encode(&verbatim).unwrap();
        assert_eq!(body_of(&wire)[0], 0, "{generation}");
        assert_eq!(cursor::decode(&wire), Some(verbatim));
    }

    // Values over 127 bytes force multi-byte varint lengths on both encode
    // and decode.
    let long_value = format!("{}\n{}", "x".repeat(300), "你好".repeat(40));
    let long = at(tid, "bcs-task-feed-v1", HEX_GENERATION, &long_value);
    let long_wire = cursor::encode(&long).unwrap();
    assert_eq!(cursor::decode(&long_wire), Some(long));
}

#[test]
fn v2_cursors_decode_and_reencode() {
    let tid = "s0001.test-a_a.b";
    let valid = format!(
        r#"{{"tid":"{tid}","backend":"provider","generation":"gen-1","value":"p"}}"#
    );
    let decoded = cursor::decode(&wire_v2(&valid)).unwrap();
    assert_eq!(decoded.sid.0, "s0001.test-a_a");
    assert_eq!(decoded.tid.0, tid);

    let reencoded = cursor::encode(&decoded).unwrap();
    assert!(reencoded.starts_with("3."));
    assert_eq!(cursor::decode(&reencoded), Some(decoded.clone()));

    for invalid in [
        String::new(),
        "{".to_string(),
        format!(r#"{{"tid":"{tid}","backend":"provider","generation":"gen-1"}}"#),
        format!(r#"{{"tid":"{tid}","backend":"","generation":"gen-1","value":"p"}}"#),
        format!(r#"{{"tid":"{tid}","backend":"provider","generation":"","value":"p"}}"#),
        r#"{"tid":"no-dot","backend":"provider","generation":"gen-1","value":"p"}"#.to_owned(),
        format!(r#"{{"tid":"{tid}","backend":"provider","generation":"gen-1","value":1}}"#),
        format!(
            r#"{{"tid":"{tid}","backend":"provider","generation":"gen-1","value":"p","extra":true}}"#
        ),
        format!(
            r#"{{"tid":"{tid}","backend":"provider","generation":"gen-1","value":"p","value":"q"}}"#
        ),
    ] {
        assert!(cursor::decode(&wire_v2(&invalid)).is_none(), "{invalid}");
    }

    let too_long = format!("2.{}", "A".repeat(1100));
    assert!(cursor::decode(&too_long).is_none());
    assert!(cursor::decode("2.!!!").is_none());
}

#[test]
fn v3_decoder_rejects_malformed_frames() {
    let tid = "s0042.7f3a9c.b21e";
    let at = at(tid, "tbase", HEX_GENERATION, "2-1");
    let wire = cursor::encode(&at).unwrap();
    let body = body_of(&wire);

    let mut unknown_flags = body.clone();
    unknown_flags[0] = 0x02;
    assert_eq!(cursor::decode(&wire_v3(&unknown_flags)), None);

    let mut trailing = body.clone();
    trailing.push(0);
    assert_eq!(cursor::decode(&wire_v3(&trailing)), None);

    // Every truncation point is rejected instead of panicking.
    for cut in 0..body.len() {
        assert_eq!(cursor::decode(&wire_v3(&body[..cut])), None, "cut={cut}");
    }

    assert_eq!(cursor::decode(&wire_v3(&[])), None);
    assert_eq!(cursor::decode(&wire_v3(&[0, 1, 0xff])), None, "bad utf-8");

    let mut runaway_length = vec![0];
    runaway_length.extend(std::iter::repeat_n(0x80, 12));
    assert_eq!(cursor::decode(&wire_v3(&runaway_length)), None);

    let mut length_beyond_body = vec![0];
    push_varint(&mut length_beyond_body, 5);
    length_beyond_body.push(b'a');
    assert_eq!(cursor::decode(&wire_v3(&length_beyond_body)), None);

    // A decoded length near usize::MAX exercises the checked-add guard.
    let mut overflowing_length = vec![0];
    push_varint(&mut overflowing_length, u64::MAX);
    assert_eq!(cursor::decode(&wire_v3(&overflowing_length)), None);

    // Flagged generation with fewer than 32 raw bytes is rejected.
    let mut short_hex = vec![0x01, 1, b't'];
    short_hex.extend_from_slice(&[0; 10]);
    assert_eq!(cursor::decode(&wire_v3(&short_hex)), None);

    // A structurally complete frame with an empty generation is rejected by
    // the token-label check.
    let mut empty_generation = vec![0];
    push_len(&mut empty_generation, b"tbase");
    push_len(&mut empty_generation, b"");
    push_len(&mut empty_generation, b"2-1");
    push_len(&mut empty_generation, tid.as_bytes());
    assert_eq!(cursor::decode(&wire_v3(&empty_generation)), None);

    assert_eq!(cursor::decode("3."), None);
    assert_eq!(cursor::decode(""), None);
    assert_eq!(cursor::decode("12-1"), None);
    assert_eq!(cursor::decode("4.abc"), None);
    assert_eq!(cursor::decode(&format!("3.{}", "A".repeat(2048))), None);
}

#[test]
fn encoder_rejects_invalid_tokens_and_oversized_bodies() {
    let tid = "s0042.7f3a9c.b21e";
    let base = at(tid, "tbase", HEX_GENERATION, "2-1");

    for backend in [String::new(), "with space".to_owned(), "line\nbreak".to_owned(), "b".repeat(800)] {
        let mut cursor = base.clone();
        cursor.token.backend = BackendId(backend.clone());
        assert!(cursor::encode(&cursor).is_none(), "backend={backend:?}");
    }

    for generation in [String::new(), "with space".to_owned(), "g".repeat(800)] {
        let mut cursor = base.clone();
        cursor.token.generation = LogGeneration(generation.clone());
        assert!(cursor::encode(&cursor).is_none(), "generation={generation:?}");
    }

    for bad_tid in [
        "no-dot".to_owned(),
        "s0042..b".to_owned(),
        "s0042.test.b.c".to_owned(),
        "s0042.test.b@d".to_owned(),
        "x0042.test.b".to_owned(),
        "s.test.b".to_owned(),
        "s1234567890.test.b".to_owned(),
        format!("s0042.{}.b", "a".repeat(300)),
    ] {
        let bad = at("s0042.seed.b", "tbase", HEX_GENERATION, "2-1");
        let bad = TaskCursor { tid: Tid(bad_tid.clone()), ..bad };
        assert!(cursor::encode(&bad).is_none(), "tid={bad_tid}");
    }

    let mut wrong_session = base.clone();
    wrong_session.sid = Sid("s0042.other".to_owned());
    assert!(cursor::encode(&wrong_session).is_none());

    let mut oversized_value = base.clone();
    oversized_value.token.value = "z".repeat(MAX_BODY_BYTES + 1);
    assert!(cursor::encode(&oversized_value).is_none());

    // Each field fits on its own, but the assembled frame does not.
    let mut oversized_body = base;
    oversized_body.token.backend = BackendId("b".repeat(300));
    oversized_body.token.generation = LogGeneration("c".repeat(300));
    oversized_body.token.value = "v".repeat(300);
    assert!(cursor::encode(&oversized_body).is_none());
}
