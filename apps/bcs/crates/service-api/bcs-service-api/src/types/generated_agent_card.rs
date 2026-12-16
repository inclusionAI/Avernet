//! Opt-in Bot profile Card generation. No environment access or persistence.
use crate::{ServiceError, ServiceResult};
use crate::types::a2a_bot::a2a_management::{self, ManagementCode, ManagementError};
use serde_json::{Value, json};

/// Deployment-selected runtime and business endpoints. Corporate addresses belong to the host.
#[derive(Clone, Debug)]
pub struct AgentCardTemplate {
    bcn_url: String,
    baas_url: String,
}

impl AgentCardTemplate {
    pub fn new(bcn_url: String, baas_url: String) -> ServiceResult<Self> {
        if !bcs_domain::a2a::valid_agent_runtime_origin(&bcn_url) {
            return Err(ManagementError::new(ManagementCode::InvalidCard,
                "bcn_url", "INVALID_RUNTIME_ORIGIN").into());
        }
        a2a_management::validate_card_url(&baas_url)?;
        Ok(Self { bcn_url: bcn_url.trim_end_matches('/').into(), baas_url })
    }

    pub fn build(&self, bot_uuid: &str, name: &str, summary: Option<&str>) -> ServiceResult<Value> {
        if matches!(bot_uuid, "" | "." | "..") || bot_uuid != bot_uuid.trim() || bot_uuid.chars().any(char::is_control) {
            return Err(ManagementError::new(ManagementCode::InvalidCard,
                "supportedInterfaces[1].tenant", "INVALID_BOT_ID").into());
        }
        let card = json!({
            "name": name,
            "description": summary.unwrap_or(""),
            "version": "1.0.0",
            "supportedInterfaces": [{
                "url": format!("{}{}", self.bcn_url, bcs_domain::a2a::agent_runtime_path(bot_uuid)),
                "protocolBinding": "JSONRPC",
                "protocolVersion": "1.0",
            }, {
                "url": self.baas_url,
                "protocolBinding": "JSONRPC",
                "protocolVersion": "1.0",
                "tenant": bot_uuid,
            }],
            "capabilities": {"streaming": true},
            "defaultInputModes": ["text/plain"],
            "defaultOutputModes": ["text/plain"],
            "skills": [],
        });
        a2a_management::validate_management_card(&card)?;
        Ok(card)
    }
}

fn invalid_info() -> ServiceError {
    ManagementError::new(ManagementCode::InvalidRequest, "bot_info.summary", "INVALID_BOT_INFO").into()
}

/// Read both historical encodings without normalizing or writing the source.
/// Only SQL NULL, outer JSON null and missing/null summary mean no description.
pub fn summary_from_bot_info(raw: Option<&str>) -> ServiceResult<Option<String>> {
    let Some(raw) = raw else { return Ok(None); };
    let outer: Value = serde_json::from_str(raw).map_err(|_| invalid_info())?;
    if outer.is_null() { return Ok(None); }
    let value = match outer {
        Value::String(encoded) => serde_json::from_str(&encoded).map_err(|_| invalid_info())?,
        object => object,
    };
    let object = value.as_object().ok_or_else(invalid_info)?;
    match object.get("summary") {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(summary)) => Ok(Some(summary.clone())),
        _ => Err(invalid_info()),
    }
}

#[cfg(test)]
#[path = "generated_agent_card_tests.rs"]
mod tests;
