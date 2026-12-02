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

use super::{accept::{Accept, JSON}, errors::GroupA2aError};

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

fn served_response(headers: &HeaderMap, card: &GroupA2aCard) -> Response {
    let Some(media_type) = Accept::from_headers(headers).preferred_json() else {
        return GroupA2aError::UnacceptableMedia.into_response();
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
            ("content-type", JSON),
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
    use super::super::accept::A2A_JSON;

    fn accept_headers(media: Option<&[&str]>) -> HeaderMap {
        let mut headers = HeaderMap::new();
        if let Some(values) = media {
            for value in values {
                headers.append(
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
            (None, Some(JSON)),
            (Some(&["application/json"]), Some(JSON)),
            (Some(&["application/a2a+json"]), Some(A2A_JSON)),
            (Some(&["*/*"]), Some(A2A_JSON)),
            (Some(&["application/*;q=0.9, application/json;q=0.1"]), Some(A2A_JSON)),
            (Some(&["application/a2a+json;q=0.2, application/json;q=0.9"]), Some(JSON)),
            (Some(&["application/json;q=0.5, application/a2a+json"]), Some(A2A_JSON)),
            (Some(&["text/plain"]), None),
            (Some(&["application/a2a+json;q=0"]), None),
        ];
        for (accept, expected) in cases {
            let headers = accept_headers(accept);
            assert_eq!(Accept::from_headers(&headers).preferred_json(), expected, "{accept:?}");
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
        assert_eq!(Accept::from_headers(&joined).preferred_json(), Some(A2A_JSON));
    }
}
