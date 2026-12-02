//! Anonymous public group A2A Card GET (group A2A publication spec §4).
//!
//! `NotPublished` answers 404, `DependencyUnavailable` 503, and the served
//! Card comes from the single shared wire encoder re-exported by the
//! same projection the catalog publisher uses. The base and documentation
//! URL are trusted composition inputs: nothing here reads request Host,
//! forwarded headers or user-provided URLs, and no caller identity is
//! required or interpreted.

use axum::{
    extract::{Path, State},
    http::{HeaderMap, StatusCode},
    response::{IntoResponse, Response},
};
use bcs_group_a2a_card::{GroupA2aCard, documented_group_card};
use bcs_service_api::application::group_publication::PublicationError;
use serde_json::json;

use crate::v1::common::ApiState;

/// The media type of the negotiated default representation.
const JSON_MEDIA_TYPE: &str = "application/json";
/// The A2A 1.0-preferred HTTP binding media type (spec §4/§11.4).
const A2A_MEDIA_TYPE: &str = "application/a2a+json";

pub(crate) async fn get_group_agent_card(
    State(state): State<ApiState>,
    Path(group_id): Path<String>,
    headers: HeaderMap,
) -> Response {
    let Some(service) = state.group_publication.clone() else {
        return error_response(StatusCode::SERVICE_UNAVAILABLE, "PUBLICATION_UNAVAILABLE", "Group publication is not configured");
    };
    match service.published(&group_id).await {
        Ok(published) => match state.group_publication_base.as_deref() {
            Some(base) => match documented_group_card(base, &published.group_id, &published.display_name, state.group_publication_documentation_url.as_deref())
            {
                Ok(card) => {
                    served_response(&headers, &card)
                }
                // The composition root validated the base and the
                // predicate re-validated the ID; reaching here is an
                // invariant fault, never a reason to fake a 404.
                Err(error) => {
                    tracing::error!("group A2A Card projection failed: {error}");
                    error_response(
                        StatusCode::INTERNAL_SERVER_ERROR,
                        "PUBLICATION_UNAVAILABLE",
                        "Group collaboration Card cannot be projected",
                    )
                }
            },
            None => error_response(
                StatusCode::SERVICE_UNAVAILABLE,
                "PUBLICATION_UNAVAILABLE",
                "Group publication public base is not configured",
            ),
        },
        Err(PublicationError::NotPublished) => error_response(
            StatusCode::NOT_FOUND,
            "GROUP_NOT_PUBLISHED",
            "Group collaboration interface is not published",
        ),
        Err(PublicationError::DependencyUnavailable(detail)) => {
            tracing::warn!("Group publication read failed: {detail}");
            error_response(
                StatusCode::SERVICE_UNAVAILABLE,
                "PUBLICATION_UNAVAILABLE",
                "Group publication is temporarily unavailable",
            )
        }
    }
}

/// Content negotiation over the two Card media types (spec §4): both
/// `Accept` variants return the same Card; `Vary: Accept` travels on every
/// response. Missing or wildcard Accept headers default to `application/json`.
fn negotiated_media_type(headers: &HeaderMap) -> Option<&'static str> {
    if !headers.contains_key("accept") {
        return Some(JSON_MEDIA_TYPE);
    }
    // Per candidate, the most specific matching media range decides:
    // (specificity, q). A zero-q most-specific match excludes the candidate.
    let mut a2a: Option<(u8, f32)> = None;
    let mut plain: Option<(u8, f32)> = None;
    let mut saw_range = false;
    for value in headers.get_all("accept") {
        let Ok(value) = value.to_str() else {
            return None;
        };
        for part in value.split(',') {
            let mut fields = part.split(';');
            let Some(media_range) = fields.next().map(str::trim) else { continue };
            if media_range.is_empty() {
                continue;
            }
            saw_range = true;
            let mut q = 1.0;
            for field in fields {
                if let Some((key, value)) = field.trim().split_once('=')
                    && key.eq_ignore_ascii_case("q")
                {
                    q = value.parse::<f32>().ok().unwrap_or(0.0);
                }
            }
            for (candidate, best) in [
                (A2A_MEDIA_TYPE, &mut a2a),
                (JSON_MEDIA_TYPE, &mut plain),
            ] {
                let Some(specificity) = media_range_specificity(candidate, media_range) else {
                    continue;
                };
                let better = match *best {
                    Some((specificity_stored, q_stored)) => {
                        specificity > specificity_stored || (specificity == specificity_stored && q >= q_stored)
                    }
                    None => true,
                };
                if better {
                    *best = Some((specificity, q));
                }
            }
        }
    }
    if !saw_range {
        return Some(JSON_MEDIA_TYPE);
    }
    let a2a = a2a.filter(|(_, q)| *q > 0.0);
    let plain = plain.filter(|(_, q)| *q > 0.0);
    // Specificity first, then quality; an exact tie prefers the A2A type.
    match (a2a, plain) {
        (Some(a2a), Some(plain)) if a2a >= plain => Some(A2A_MEDIA_TYPE),
        (Some(_), Some(_)) => Some(JSON_MEDIA_TYPE),
        (Some(_), None) => Some(A2A_MEDIA_TYPE),
        (None, Some(_)) => Some(JSON_MEDIA_TYPE),
        (None, None) => None,
    }
}

fn media_range_specificity(candidate: &str, media_range: &str) -> Option<u8> {
    let (range_type, range_subtype) = media_range.split_once('/')?;
    if range_type == "*" && range_subtype == "*" {
        return Some(0);
    }
    let (candidate_type, candidate_subtype) = candidate.split_once('/')?;
    if !range_type.eq_ignore_ascii_case(candidate_type) {
        return None;
    }
    if range_subtype == "*" {
        return Some(1);
    }
    range_subtype
        .eq_ignore_ascii_case(candidate_subtype)
        .then_some(2)
}

fn served_response(headers: &HeaderMap, card: &GroupA2aCard) -> Response {
    let Some(media_type) = negotiated_media_type(headers) else {
        return error_response(
            StatusCode::NOT_ACCEPTABLE,
            "CONTENT_TYPE_NOT_SUPPORTED",
            "Accept must allow application/json or application/a2a+json",
        );
    };
    let body = serde_json::to_vec(card).unwrap_or_default();
    (
        StatusCode::OK,
        [
            ("content-type", media_type),
            ("vary", "Accept"),
            ("cache-control", "no-store"),
            ("pragma", "no-cache"),
        ],
        body,
    )
        .into_response()
}

/// The spec §5.4/§11.6 HTTP error body: `error.code` is the HTTP number,
/// `status` the canonical name, with the BCS reasons in the
/// `bcs.avernet.com` domain of `google.rpc.ErrorInfo`.
fn error_response(status: StatusCode, reason: &'static str, message: &'static str) -> Response {
    if status.is_server_error() {
        bcs_observability::business_warning::warn_current(reason, "", message);
    }
    // The `status` field carries the A2A error-contract status name
    // (spec §5.4/§11.6), not the HTTP canonical reason phrase.
    let status_name = match status.as_u16() {
        400 => "INVALID_ARGUMENT",
        404 => "NOT_FOUND",
        406 => "INVALID_ARGUMENT",
        503 => "UNAVAILABLE",
        _ => "INTERNAL",
    };
    let body = json!({
        "error": {
            "code": status.as_u16(),
            "status": status_name,
            "message": message,
            "details": [{
                "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                "reason": reason,
                "domain": "bcs.avernet.com"
            }]
        }
    });
    (
        status,
        [
            ("content-type", JSON_MEDIA_TYPE),
            ("vary", "Accept"),
            ("cache-control", "no-store"),
            ("pragma", "no-cache"),
        ],
        serde_json::to_vec(&body).unwrap_or_default(),
    )
        .into_response()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn accept_headers(media: Option<&[&str]>) -> HeaderMap {
        let mut headers = HeaderMap::new();
        if let Some(values) = media {
            for value in values {
                headers.insert(
                    "accept",
                    axum::http::HeaderValue::from_str(value).expect("header value"),
                );
            }
        }
        headers
    }

    #[test]
    fn negotiation_serves_both_card_media_types() {
        let cases: [(Option<&[&str]>, Option<&'static str>); 9] = [
            (None, Some(JSON_MEDIA_TYPE)),
            (Some(&["application/json"]), Some(JSON_MEDIA_TYPE)),
            (Some(&["application/a2a+json"]), Some(A2A_MEDIA_TYPE)),
            (Some(&["*/*"]), Some(A2A_MEDIA_TYPE)),
            (Some(&["application/*;q=0.9, application/json;q=0.1"]), Some(JSON_MEDIA_TYPE)),
            (Some(&["application/a2a+json;q=0.2, application/json;q=0.9"]), Some(JSON_MEDIA_TYPE)),
            (Some(&["application/json;q=0.5, application/a2a+json"]), Some(A2A_MEDIA_TYPE)),
            (Some(&["text/plain"]), None),
            (Some(&["application/a2a+json;q=0"]), None),
        ];
        for (accept, expected) in cases {
            let headers = accept_headers(accept);
            assert_eq!(negotiated_media_type(&headers), expected, "{accept:?}");
        }
        // Multiple header lines join like one comma-separated list.
        let mut joined = HeaderMap::new();
        joined.insert(
            "accept",
            axum::http::HeaderValue::from_static("application/json;q=0.1"),
        );
        joined.append(
            "accept",
            axum::http::HeaderValue::from_static("application/a2a+json"),
        );
        assert_eq!(negotiated_media_type(&joined), Some(A2A_MEDIA_TYPE));
    }
}
