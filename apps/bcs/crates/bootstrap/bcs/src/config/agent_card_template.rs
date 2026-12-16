//! Environment-specific endpoints for profile Card generation. No default URLs.
use crate::config_loader::Environment;
use bcs_service_api::types::generated_agent_card::AgentCardTemplate;
use serde::Deserialize;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct EnvironmentTemplate {
    runtime_base_url: String,
    rpc_url: String,
}

pub(super) fn load(
    directory: &std::path::Path,
    environment: Environment,
) -> Result<Option<AgentCardTemplate>, String> {
    let path = directory.join(format!("agent-card-template{}.toml", environment.config_suffix()));
    let content = match std::fs::read_to_string(&path) {
        Ok(content) => content,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(format!("{}: {error}", path.display())),
    };
    let selected: EnvironmentTemplate = toml::from_str(&content)
        .map_err(|error| format!("{}: {error}", path.display()))?;
    if selected.runtime_base_url.is_empty() && selected.rpc_url.is_empty() {
        return Ok(None);
    }
    AgentCardTemplate::new(selected.runtime_base_url, selected.rpc_url)
        .map(Some)
        .map_err(|_| format!("{}: provide a valid runtime_base_url origin and rpc_url, or leave both empty", path.display()))
}

#[cfg(test)]
#[path = "agent_card_template_tests.rs"]
mod tests;
