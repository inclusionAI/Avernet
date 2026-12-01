//! Only complete bounded results may become a strict Final.
use bcs_dist_model::*;
pub(super) enum ResultSource { DirectAnswer, TaskQuery }

fn complete_parts(parts: &[serde_json::Value]) -> bool {
    !parts.is_empty() && parts.iter().all(|part| part.as_object().is_some_and(|fields| {
        fields.len() == 1 && (part.get("text").is_some_and(|v| v.is_string()) || fields.contains_key("data"))
    }))
}

pub(super) fn completed_result(snapshot: &Payload, source: ResultSource) -> Result<Payload, &'static str> {
    let Payload::Inline(value) = snapshot else {
        return Err("result_body_by_reference");
    };
    if value.get("state").and_then(|state| state.as_str()) != Some("completed") {
        return Err("result_not_completed");
    }
    // What a complete result is made of: either the whole ordered
    // artifact checklist, or a direct message answer with its parts.
    let (what, content) = if let Some(artifacts) = value.get("artifacts") {
        let artifacts = artifacts.as_array().ok_or("result_artifacts_invalid")?;
        if artifacts.is_empty() {
            return Err("result_artifacts_absent");
        }
        let mut seen = std::collections::BTreeSet::new();
        for artifact in artifacts {
            let id = artifact
                .get("artifactId")
                .and_then(|id| id.as_str())
                .filter(|id| !id.is_empty())
                .ok_or("result_artifact_identity_absent")?;
            if !seen.insert(id.to_owned()) {
                return Err("result_artifact_duplicated");
            }
            if !artifact.get("parts").and_then(|p| p.as_array()).is_some_and(|p| complete_parts(p)) {
                return Err("result_artifact_parts_invalid");
            }
        }
        (
            "artifacts",
            serde_json::to_vec(artifacts).map_err(|_| "result_content_invalid")?,
        )
    } else if matches!(source, ResultSource::DirectAnswer) && let Some(message) = value.get("message") {
        let parts = message
            .get("parts")
            .and_then(|parts| parts.as_array())
            .filter(|parts| complete_parts(parts))
            .ok_or("result_message_parts_absent")?;
        (
            "message",
            serde_json::to_vec(parts).map_err(|_| "result_content_invalid")?,
        )
    } else {
        return Err("result_artifacts_absent");
    };
    let digest = bcs_dist_encoding::digest_fields(&[b"final-result", what.as_bytes(), &content]);
    let verified = match value {
        serde_json::Value::Object(object) => {
            let mut verified = object.clone();
            verified.insert(
                "result_digest".to_owned(),
                serde_json::Value::String(digest.0),
            );
            serde_json::Value::Object(verified)
        }
        other => other.clone(),
    };
    // The complete result, event shell included, must fit the T1
    // inbound budget; an over-budget read is never admitted as a
    // Final (the stop fact stands and the failure is bounded).
    let shell = serde_json::to_vec(&serde_json::json!({
        "schema_version": 1,
        "input_id": "ae:<64 hex>",
        "business_digest": "sha256:<64 hex>",
        "body": { "kind": "agent", "event": {
            "kind": "final", "remote_event_id": serde_json::Value::Null,
            "payload": &verified,
        }},
    }))
    .map_err(|_| "result_content_invalid")?;
    if shell.len() > PHASE_ONE_MAX_INPUT_PAYLOAD_BYTES {
        return Err("result_over_input_budget");
    }
    Ok(Payload::Inline(verified))
}
