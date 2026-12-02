//! Wire parameter extraction for the six group A2A operations (spec §5;
//! group-caller extension U and public-progress extension P).
//!
//! Nothing here trusts the caller: `DeclaredCaller` is a self-declared
//! transport datum, never a credential, principal or tenant. The two
//! carriers are disjoint per operation — request-level `metadata[U]` for
//! send/stream/cancel, the single-valued `BCS-Group-Caller-Params` header
//! for list/get/subscribe — and duplicate carriers, duplicate keys or
//! duplicate headers are rejected before any value is chosen.

use axum::http::HeaderMap;

use bcs_service_api::application::group_a2a::DeclaredCaller;
use bcs_group_a2a_card::{
    CALL_METADATA_EXTENSION_URI as PROGRESS_URI, GROUP_CALLER_EXTENSION_URI as CALLER_URI,
};

use super::errors::GroupA2aError;

/// The header carrying the caller parameter object for the three
/// operations that have no standard request-level metadata.
pub(crate) const CALLER_PARAMS_HEADER: &str = "BCS-Group-Caller-Params";
const A2A_VERSION_HEADER: &str = "A2A-Version";
const EXTENSIONS_HEADER: &str = "A2A-Extensions";
const A2A_MEDIA: &str = "application/a2a+json";
const JSON_MEDIA: &str = "application/json";
const A2A_VERSION_1: &str = "1.0";

/// The activated-extension state of one request. `activated_header` echoes
/// the URIs actually activated (spec §5: 响应只确认本次实际激活的 URI).
pub(crate) struct Negotiation {
    pub progress_extension: bool,
    pub activated_header: Option<String>,
}

impl Negotiation {
    /// URIs the request actually activated, for the response header.
    pub(crate) fn activated(&self) -> Option<&str> {
        self.activated_header.as_deref()
    }
}

/// Parse the `A2A-Extensions` URI list: repeated physical lines are merged
/// and each line splits on commas; the full URI decides membership (the
/// header carries URIs, never parameter values, and never just the last
/// physical line).
pub(crate) fn negotiate(headers: &HeaderMap) -> Result<Negotiation, GroupA2aError> {
    let mut negotiated = false;
    let mut progress_extension = false;
    for value in headers.get_all(EXTENSIONS_HEADER) {
        let Ok(value) = value.to_str() else {
            return Err(GroupA2aError::ExtensionSupportRequired);
        };
        for uri in value.split(',') {
            let uri = uri.trim();
            if uri.is_empty() {
                continue;
            }
            if uri == CALLER_URI {
                negotiated = true;
            } else if uri == PROGRESS_URI {
                progress_extension = true;
            }
        }
    }
    if !negotiated {
        // The required U is not negotiated at all — including the header
        // carrying no URI or only unrelated/legacy URIs.
        return Err(GroupA2aError::ExtensionSupportRequired);
    }
    let activated_header = if progress_extension {
        Some(format!("{CALLER_URI}, {PROGRESS_URI}"))
    } else {
        Some(CALLER_URI.to_string())
    };
    Ok(Negotiation { progress_extension, activated_header })
}

/// The A2A wire version gate: the group binding speaks `1.0` only; a
/// missing header reads as the pre-1.0 default and is rejected by the
/// standard version condition, never silently accepted.
pub(crate) fn require_version_1(headers: &HeaderMap) -> Result<(), GroupA2aError> {
    let mut values = headers.get_all(A2A_VERSION_HEADER).iter();
    let version = values
        .next()
        .and_then(|value| value.to_str().ok())
        .map(str::trim)
        .unwrap_or_default();
    if values.next().is_some() || version != A2A_VERSION_1 {
        return Err(GroupA2aError::VersionNotSupported);
    }
    Ok(())
}

/// The six operations accept `application/a2a+json` (preferred) and plain
/// JSON request bodies; anything else answers the standard content condition.
pub(crate) fn require_request_media(headers: &HeaderMap) -> Result<(), GroupA2aError> {
    let media = headers
        .get("content-type")
        .and_then(|value| value.to_str().ok())
        .map(|value| value.split(';').next().unwrap_or("").trim().to_ascii_lowercase())
        .unwrap_or_default();
    if media != A2A_MEDIA && media != JSON_MEDIA {
        return Err(GroupA2aError::ContentTypeNotSupported);
    }
    Ok(())
}

/// Responses travel as A2A JSON (or, for the two streaming operations
/// whose clients SSE-subscribe, `text/event-stream` is acceptable too): a
/// missing Accept header means "anything", an Accept that excludes every
/// representable media answers the standard content condition with 406.
pub(crate) fn accepts_json_media(headers: &HeaderMap, allows_sse: bool) -> bool {
    if !headers.contains_key("accept") {
        return true;
    }
    for value in headers.get_all("accept") {
        let Ok(value) = value.to_str() else {
            return false;
        };
        for part in value.split(',') {
            let mut fields = part.split(';');
            let Some(media_range) = fields.next().map(str::trim) else { continue };
            let mut q = 1.0;
            for field in fields {
                if let Some((key, value)) = field.trim().split_once('=')
                    && key.eq_ignore_ascii_case("q")
                {
                    q = value.parse::<f32>().ok().unwrap_or(0.0);
                }
            }
            if q <= 0.0 {
                continue;
            }
            let acceptable = match media_range {
                "*/*" | "application/*" => true,
                range if range.eq_ignore_ascii_case(A2A_MEDIA) => true,
                range if range.eq_ignore_ascii_case(JSON_MEDIA) => true,
                range if allows_sse && range.eq_ignore_ascii_case("text/event-stream") => true,
                _ => false,
            };
            if acceptable {
                return true;
            }
        }
    }
    false
}

/// The caller parameter object shared by both carriers, validated against
/// the U parameter Schema: the object holds exactly `caller`; the caller
/// must be an object with the required non-blank `id`, an optional
/// non-null non-blank `name`, and no additional members. The old string
/// caller shape is invalid, never repaired.
pub(crate) fn parse_caller_parameters(
    value: &serde_json::Value,
) -> Result<DeclaredCaller, GroupA2aError> {
    let Some(object) = value.as_object() else {
        return Err(GroupA2aError::InvalidCallParameters);
    };
    if object.len() != 1 {
        // `additionalProperties: false` at the parameters level.
        return Err(GroupA2aError::InvalidCallParameters);
    }
    let Some(caller) = value.get("caller") else {
        return Err(GroupA2aError::InvalidCallParameters);
    };
    let Some(caller) = caller.as_object() else {
        // The pre-v1 string caller shape or any other non-object value.
        return Err(GroupA2aError::InvalidCallParameters);
    };
    let id = caller
        .get("id")
        .and_then(serde_json::Value::as_str)
        .filter(|id| !id.trim().is_empty())
        .ok_or(GroupA2aError::InvalidCallParameters)?;
    if caller.keys().any(|key| key != "id" && key != "name") {
        // `additionalProperties: false` inside the caller object.
        return Err(GroupA2aError::InvalidCallParameters);
    }
    let name = match caller.get("name") {
        None => None,
        Some(serde_json::Value::Null) => {
            // The Schema accepts a present name only as a non-blank
            // string: `null` is not absence, it is an invalid value.
            return Err(GroupA2aError::InvalidCallParameters)
        }
        Some(serde_json::Value::String(name)) if !name.trim().is_empty() => {
            Some(name.to_string())
        }
        Some(_) => return Err(GroupA2aError::InvalidCallParameters),
    };
    Ok(DeclaredCaller { id: id.to_string(), name })
}

/// The caller for list/get/subscribe: the ONE request header, single
/// valued — even two identical copies are ambiguous and rejected; a JSON
/// duplicate key hides which value was intended and is rejected before
/// value selection. Values never come from Card params, top-level fields,
/// the query string or a tenant.
pub(crate) fn caller_from_header(headers: &HeaderMap) -> Result<DeclaredCaller, GroupA2aError> {
    let mut values = headers.get_all(CALLER_PARAMS_HEADER).iter();
    let Some(first) = values.next() else {
        return Err(GroupA2aError::InvalidCallParameters);
    };
    if values.next().is_some() {
        return Err(GroupA2aError::InvalidCallParameters);
    }
    let parsed = bcs_domain_unique(first.as_bytes())
        .map_err(|_| GroupA2aError::InvalidCallParameters)?;
    parse_caller_parameters(&parsed)
}

/// The caller for send/stream/cancel: request-level `metadata[U]` — never
/// `message.metadata`, a top-level `caller` field, a query parameter or a
/// second carrier. The header carrier must not also be present.
pub(crate) fn caller_from_request_metadata(
    body: &serde_json::Value,
    headers: &HeaderMap,
) -> Result<DeclaredCaller, GroupA2aError> {
    if headers.contains_key(CALLER_PARAMS_HEADER) {
        // Both carriers on one request: ambiguous, no value is chosen.
        return Err(GroupA2aError::InvalidCallParameters);
    }
    let parameters = body
        .get("metadata")
        .and_then(|metadata| metadata.get(CALLER_URI))
        .ok_or(GroupA2aError::InvalidCallParameters)?;
    parse_caller_parameters(parameters)
}

/// `includeProgress` on send/stream: `Ok(None)` when omitted (the default
/// is false and P need not be activated), `Ok(Some(value))` for an explicit
/// strict boolean. Explicit presence without P answers the typed
/// CALL_METADATA_NOT_ACTIVATED condition — the field is never silently
/// swallowed and never coerced ((§ P: 不做转换).
pub(crate) fn include_progress(
    body: &serde_json::Value,
    negotiation: &Negotiation,
) -> Result<Option<bool>, GroupA2aError> {
    let Some(value) = body.get("metadata").and_then(|metadata| metadata.get("includeProgress"))
    else {
        return Ok(None);
    };
    if !negotiation.progress_extension {
        return Err(GroupA2aError::CallMetadataNotActivated);
    }
    match value {
        serde_json::Value::Bool(progress) => Ok(Some(*progress)),
        _ => Err(GroupA2aError::InvalidCallParameters),
    }
}

/// A `POST /tasks/{id}` REST-binding body carrying request-level
/// `metadata[U]` — the caller on an operation that has no such carrier —
/// is a wrong carrier, not a value to scrub and serve.
pub(crate) fn wrong_metadata_carrier(body: &serde_json::Value) -> bool {
    body.get("metadata")
        .and_then(|metadata| metadata.get(CALLER_URI))
        .is_some()
}

/// Extension P RESERVES `metadata.includeProgress` to the two send
/// operations' request-level metadata (call-metadata.v1.md: 只拥有
/// SendMessageRequest 请求级 metadata.includeProgress). Its presence on
/// cancel or subscribe — in any request shape — is a reserved-field
/// violation the wire rejects with `INVALID_CALL_PARAMETERS`, never a
/// value this server strips or passes through.
pub(crate) fn reserved_progress_in_body(body: &serde_json::Value) -> bool {
    body.get("metadata")
        .and_then(|metadata| metadata.get("includeProgress"))
        .is_some()
}

/// The same reservation on the query of the request-meta-less operations
/// (get/list): a reserved key in the query is one more way the field
/// cannot be smuggled onto an operation that owns no such flag.
pub(crate) fn reserved_progress_in_query(parameters: &serde_json::Value) -> bool {
    parameters.get("includeProgress").is_some()
}

#[cfg(test)]
mod reserved_progress_tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn progress_is_reserved_to_the_send_family_everywhere() {
        assert!(reserved_progress_in_body(&json!({
            "id": "t-1", "metadata": {"includeProgress": true}
        })));
        assert!(reserved_progress_in_body(&json!({
            "id": "t-1", "metadata": {"includeProgress": null}
        })));
        assert!(!reserved_progress_in_body(&json!({"id": "t-1"})));
        assert!(!reserved_progress_in_body(&json!({
            "id": "t-1", "metadata": {"unrelated": true}
        })));
        assert!(reserved_progress_in_query(&json!({"includeProgress": "true"})));
        assert!(!reserved_progress_in_query(&json!({"historyLength": 3})));
    }
}

/// Duplicate-key-safe JSON parsing for wire bodies and the caller header;
/// `serde_json` proper accepts duplicate members, hiding which value was
/// intended, so the unique-key deserializer is required here.
pub(crate) fn parse_unique_json(bytes: &[u8]) -> Result<serde_json::Value, GroupA2aError> {
    bcs_domain_unique(bytes).map_err(|_| GroupA2aError::InvalidCallParameters)
}

fn bcs_domain_unique(bytes: &[u8]) -> Result<serde_json::Value, serde_json::Error> {
    bcs_service_api::application::v1::a2a::parse_card_json(bytes)
}

#[cfg(test)]
mod tests {
    use super::*;
    use axum::http::HeaderValue;

    fn headers(pairs: &[(&str, &str)]) -> HeaderMap {
        let mut headers = HeaderMap::new();
        for (name, value) in pairs {
            headers.append(
                axum::http::HeaderName::from_bytes(name.as_bytes()).unwrap(),
                HeaderValue::from_str(value).unwrap(),
            );
        }
        headers
    }

    #[test]
    fn extension_negotiation_merges_lines_and_commas() {
        // Repeated physical lines merge: two lines carry U and P together.
        let merged = negotiate(&headers(&[
            ("a2a-extensions", &format!("{CALLER_URI},")),
            ("A2A-extensions", PROGRESS_URI),
        ]))
        .unwrap();
        assert!(merged.progress_extension);
        assert_eq!(merged.activated(), Some(&*format!("{CALLER_URI}, {PROGRESS_URI}")));
        // One comma-separated line is the same negotiation.
        let single_line = negotiate(&headers(&[
            ("a2a-extensions", &format!("{CALLER_URI}, {PROGRESS_URI}")),
        ]))
        .unwrap();
        assert!(single_line.progress_extension);
        let caller_only = negotiate(&headers(&[("a2a-extensions", CALLER_URI)])).unwrap();
        assert!(!caller_only.progress_extension);
        assert_eq!(caller_only.activated(), Some(&*CALLER_URI.to_string()));
    }

    #[test]
    fn missing_or_legacy_extension_negotiation_is_required() {
        assert!(matches!(
            negotiate(&HeaderMap::new()),
            Err(GroupA2aError::ExtensionSupportRequired)
        ));
        assert!(matches!(
            negotiate(&headers(&[("a2a-extensions", "https://example/old-group-caller")])),
            Err(GroupA2aError::ExtensionSupportRequired)
        ));
        assert!(matches!(
            negotiate(&headers(&[("a2a-extensions", PROGRESS_URI)])),
            Err(GroupA2aError::ExtensionSupportRequired)
        ));
    }

    #[test]
    fn caller_parameters_follow_the_schema_exactly() {
        let caller = parse_caller_parameters(&serde_json::json!({
            "caller": {"id": "order-service", "name": "订单服务"}
        }))
        .unwrap();
        assert_eq!(caller.id, "order-service");
        assert_eq!(caller.name.as_deref(), Some("订单服务"));
        let id_only = parse_caller_parameters(&serde_json::json!({"caller": {"id": "app-1"}})).unwrap();
        assert_eq!(id_only.name, None);
        for bad in [
            serde_json::json!({}),
            serde_json::json!({"caller": "order-service"}),
            serde_json::json!({"caller": {}}),
            serde_json::json!({"caller": {"name": "缺 id"}}),
            serde_json::json!({"caller": {"id": " "}}),
            serde_json::json!({"caller": {"id": 7}}),
            serde_json::json!({"caller": {"id": "app", "name": null}}),
            serde_json::json!({"caller": {"id": "app", "extra": true}}),
            serde_json::json!({"caller": {"id": "app"}, "tenant": "t"}),
        ] {
            assert!(
                matches!(parse_caller_parameters(&bad), Err(GroupA2aError::InvalidCallParameters)),
                "{bad}"
            );
        }
    }

    #[test]
    fn header_carriers_must_be_single_valued_unique_json_objects() {
        let caller = serde_json::json!({"caller": {"id": "订单\n服务", "name": "阅"}});
        let encoded = caller.to_string();
        assert!(
            !encoded.contains('\n'),
            "non-ASCII stays JSON-escaped inside one header value"
        );
        let parsed = caller_from_header(&headers(&[
            ("BCS-Group-Caller-Params", encoded.as_str()),
        ]))
        .unwrap();
        assert_eq!(parsed.id, "订单\n服务");
        // Two copies, even identical: ambiguous single-valued headers.
        assert!(matches!(
            caller_from_header(&headers(&[
                ("BCS-Group-Caller-Params", "{\"caller\":{\"id\":\"a\"}}"),
                ("bcs-group-caller-params", "{\"caller\":{\"id\":\"a\"}}"),
            ])),
            Err(GroupA2aError::InvalidCallParameters)
        ));
        // Missing header.
        assert!(matches!(
            caller_from_header(&HeaderMap::new()),
            Err(GroupA2aError::InvalidCallParameters)
        ));
        // Duplicate JSON keys inside the header value.
        assert!(matches!(
            caller_from_header(&headers(&[
                ("BCS-Group-Caller-Params", "{\"caller\":{\"id\":\"a\",\"id\":\"b\"}}"),
            ])),
            Err(GroupA2aError::InvalidCallParameters)
        ));
    }

    #[test]
    fn request_metadata_carriers_reject_ambiguity() {
        let body = serde_json::json!({
            "metadata": {CALLER_URI: {"caller": {"id": "order-service"}}}
        });
        let parsed = caller_from_request_metadata(&body, &HeaderMap::new()).unwrap();
        assert_eq!(parsed.id, "order-service");
        // The wrong carrier pair on the same request.
        let mut both = headers(&[("BCS-Group-Caller-Params", "{\"caller\":{\"id\":\"a\"}}")]);
        both.append(
            axum::http::HeaderName::from_static("other"),
            HeaderValue::from_static("v"),
        );
        assert!(matches!(
            caller_from_request_metadata(&body, &both),
            Err(GroupA2aError::InvalidCallParameters)
        ));
        // message.metadata is NOT the carrier.
        let message_metadata = serde_json::json!({
            "message": {"metadata": {CALLER_URI: {"caller": {"id": "x"}}}},
            "metadata": {"unrelated": true}
        });
        assert!(matches!(
            caller_from_request_metadata(&message_metadata, &HeaderMap::new()),
            Err(GroupA2aError::InvalidCallParameters)
        ));
    }

    #[test]
    fn include_progress_needs_activation_and_strict_booleans() {
        let negotiation_no_p = negotiate(&headers(&[("a2a-extensions", CALLER_URI)])).unwrap();
        let negotiation_with_p =
            negotiate(&headers(&[("a2a-extensions", &format!("{CALLER_URI},{PROGRESS_URI}"))])).unwrap();
        // Omitted: false without activation.
        assert_eq!(
            include_progress(&serde_json::json!({"message": {}}), &negotiation_no_p).unwrap(),
            None
        );
        for explicit in [true, false] {
            let body = serde_json::json!({
                "metadata": {CALLER_URI: {"caller": {"id": "a"}}, "includeProgress": explicit}
            });
            assert_eq!(
                include_progress(&body, &negotiation_no_p).unwrap_err(),
                GroupA2aError::CallMetadataNotActivated
            );
            assert_eq!(include_progress(&body, &negotiation_with_p).unwrap(), Some(explicit));
        }
        for bad in [serde_json::json!(1), serde_json::json!("true"), serde_json::Value::Null] {
            let body = serde_json::json!({
                "metadata": {CALLER_URI: {"caller": {"id": "a"}}, "includeProgress": bad}
            });
            assert_eq!(
                include_progress(&body, &negotiation_with_p).unwrap_err(),
                GroupA2aError::InvalidCallParameters
            );
        }
    }

    #[test]
    fn version_gate_accepts_only_wire_1_0() {
        assert!(require_version_1(&headers(&[("a2a-version", "1.0")])).is_ok());
        // HTTP optional whitespace around the field value is not part of
        // the version token.
        assert!(require_version_1(&headers(&[("a2a-version", " 1.0 ")])).is_ok());
        for reject in [
            HeaderMap::new(),
            headers(&[("a2a-version", "0.3")]),
            headers(&[("a2a-version", "1")]),
            headers(&[("a2a-version", "2.0")]),
        ] {
            assert!(require_version_1(&reject).is_err(), "{:?}", reject.get("a2a-version"));
        }
    }

    #[test]
    fn request_media_accepts_a2a_and_plain_json_only() {
        assert!(require_request_media(&headers(&[("content-type", "application/a2a+json")])).is_ok());
        assert!(require_request_media(&headers(&[("content-type", "application/a2a+json; charset=UTF-8")])).is_ok());
        assert!(require_request_media(&headers(&[("content-type", "application/json")])).is_ok());
        for reject in [
            HeaderMap::new(),
            headers(&[("content-type", "text/plain")]),
            headers(&[("content-type", "application/x-www-form-urlencoded")]),
        ] {
            assert!(require_request_media(&reject).is_err());
        }
    }
}
