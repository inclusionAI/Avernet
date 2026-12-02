//! Accept negotiation for the Group Card and operation routes (RFC 9110 §12.5.1).
use axum::http::{HeaderMap, header::ACCEPT};

pub(super) const JSON: &str = "application/json";
pub(super) const A2A_JSON: &str = "application/a2a+json";
pub(super) const SSE: &str = "text/event-stream";

// Per representation: a more specific range takes precedence even at q=0.
// At equal specificity retain the highest quality across all physical lines.
#[derive(Clone, Copy, Default, PartialEq, Eq, PartialOrd, Ord)]
struct Preference {
    specificity: u8, // 0 = no match, 1 = */*, 2 = type/*, 3 = exact
    quality: u16,    // thousandths, per the HTTP qvalue grammar
}

fn quality(value: &str) -> Option<u16> {
    let (whole, fraction) = value.trim().split_once('.').unwrap_or((value.trim(), ""));
    if fraction.len() > 3 || !fraction.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    match whole {
        "1" if fraction.bytes().all(|b| b == b'0') => Some(1000),
        "0" => Some(
            fraction
                .bytes()
                .zip([100, 10, 1])
                .map(|(b, scale)| u16::from(b - b'0') * scale)
                .sum(),
        ),
        _ => None,
    }
}

#[derive(Default)]
pub(super) struct Accept {
    json: Preference,
    a2a: Preference,
    sse: Preference,
}

impl Accept {
    pub(super) fn from_headers(headers: &HeaderMap) -> Self {
        let mut accept = Self::default();
        let mut saw_range = false;
        for line in headers.get_all(ACCEPT) {
            let Ok(line) = line.to_str() else {
                return Self::default();
            };
            for range in line.split(',') {
                let mut fields = range.split(';');
                let media = fields.next().unwrap_or_default().trim();
                if media.is_empty() {
                    continue;
                }
                saw_range = true;
                let Some((kind, subtype)) = media.split_once('/') else {
                    continue;
                };
                let q = fields
                    .filter_map(|p| p.trim().split_once('='))
                    .find(|(k, _)| k.trim().eq_ignore_ascii_case("q"))
                    .map_or(1000, |(_, v)| quality(v).unwrap_or(0));
                for (candidate, family, best) in [
                    (JSON, "application", &mut accept.json),
                    (A2A_JSON, "application", &mut accept.a2a),
                    (SSE, "text", &mut accept.sse),
                ] {
                    let specificity = if media.eq_ignore_ascii_case(candidate) {
                        3
                    } else if subtype == "*" && kind.eq_ignore_ascii_case(family) {
                        2
                    } else if media == "*/*" {
                        1
                    } else {
                        continue;
                    };
                    *best = (*best).max(Preference {
                        specificity,
                        quality: q,
                    });
                }
            }
        }
        if !saw_range {
            // Preserve the discovery default for clients without Accept.
            accept.json.quality = 1000;
        }
        accept
    }

    pub(super) fn preferred_json(&self) -> Option<&'static str> {
        if self.json.quality == 0 && self.a2a.quality == 0 {
            return None;
        }
        // Across representations compare effective quality FIRST. At equal
        // quality retain the more specific match, then the A2A representation.
        if (self.a2a.quality, self.a2a.specificity) >= (self.json.quality, self.json.specificity) {
            Some(A2A_JSON)
        } else {
            Some(JSON)
        }
    }

    pub(super) fn admits_operation(&self, streaming: bool) -> bool {
        // If both JSON types are excluded, only an explicit SSE preference
        // can opt a streaming operation in; a wildcard isn't an SSE opt-in.
        self.preferred_json().is_some()
            || (streaming && self.sse.specificity == 3 && self.sse.quality > 0)
    }
}
