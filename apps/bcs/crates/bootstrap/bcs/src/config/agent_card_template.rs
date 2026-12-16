//! Host-owned endpoints for opt-in Bot profile Cards. Public defaults are off.
use bcs_service_api::types::generated_agent_card::AgentCardTemplate;
use serde::{Deserialize, Serialize};
use crate::config_loader::Environment;

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AgentCardTemplateConfig {
    pub pre_rpc_url: String,
    pub production_rpc_url: String,
}

impl AgentCardTemplateConfig {
    pub fn template(&self, environment: Environment) -> Result<AgentCardTemplate, String> {
        // Validate both deployment values, not only the currently selected one.
        let pre = AgentCardTemplate::new(self.pre_rpc_url.clone())
            .map_err(|_| "agent_card_template.pre_rpc_url must be a valid Card URL".to_string())?;
        let production = AgentCardTemplate::new(self.production_rpc_url.clone())
            .map_err(|_| "agent_card_template.production_rpc_url must be a valid Card URL".to_string())?;
        Ok(if environment == Environment::Pre { pre } else { production })
    }
}

impl super::BcsConfig {
    pub fn agent_card_template_for(&self, environment: Environment) -> Result<Option<AgentCardTemplate>, String> {
        self.agent_card_template.as_ref().map(|config| config.template(environment)).transpose()
    }
}

/// Optional environment file kept separate from the strict legacy BCS schema.
/// Missing means legacy fallback; an explicitly empty URL disables generation.
pub(super) fn load_environment_override(
    config: &mut super::BcsConfig,
    directory: &std::path::Path,
    environment: Environment,
) -> Result<(), String> {
    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct EnvironmentTemplate { rpc_url: String }

    let path = directory.join(format!("agent-card-template{}.toml", environment.config_suffix()));
    let content = match std::fs::read_to_string(&path) {
        Ok(content) => content,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(()),
        Err(error) => return Err(format!("{}: {error}", path.display())),
    };
    let selected: EnvironmentTemplate = toml::from_str(&content)
        .map_err(|error| format!("{}: {error}", path.display()))?;
    if selected.rpc_url.is_empty() {
        config.agent_card_template = None;
    } else {
        AgentCardTemplate::new(selected.rpc_url.clone())
            .map_err(|_| format!("{}: rpc_url must be a valid Card URL or an empty string", path.display()))?;
        // Normalize into the existing bootstrap representation. Both slots use
        // the selected environment URL; callers cannot reselect a legacy URL.
        config.agent_card_template = Some(AgentCardTemplateConfig {
            pre_rpc_url: selected.rpc_url.clone(),
            production_rpc_url: selected.rpc_url,
        });
    }
    tracing::info!(
        config_path = %path.display(), environment = %environment,
        generation_enabled = config.agent_card_template.is_some(),
        "Loaded environment-specific AgentCard template override"
    );
    Ok(())
}

#[cfg(test)]
#[path = "agent_card_template_tests.rs"]
mod environment_tests;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_pre_uses_pre_endpoint_and_public_default_is_unconfigured() {
        let config = crate::BcsConfig::default();
        assert!(config.agent_card_template_for(Environment::Local).unwrap().is_none());
        let configured: AgentCardTemplateConfig = toml::from_str(
            "pre_rpc_url='https://pre.example.test/a2a/rpc'\nproduction_rpc_url='https://prod.example.test/a2a/rpc'"
        ).unwrap();
        for environment in [Environment::Pre, Environment::Prod, Environment::Gray, Environment::Dev, Environment::Local] {
            let card = configured.template(environment).unwrap().build("id:owner", "Bot", Some("description")).unwrap();
            let expected = if environment == Environment::Pre { &configured.pre_rpc_url } else { &configured.production_rpc_url };
            assert_eq!(card["supportedInterfaces"][0]["url"].as_str(), Some(expected.as_str()));
        }
    }

    #[test]
    fn rejects_missing_unknown_and_invalid_configuration() {
        assert!(toml::from_str::<AgentCardTemplateConfig>("pre_rpc_url='https://pre.example.test'").is_err());
        assert!(toml::from_str::<AgentCardTemplateConfig>("pre_rpc_url='https://pre.example.test'\nproduction_rpc_url='https://prod.example.test'\nextra=1").is_err());
        let invalid = AgentCardTemplateConfig { pre_rpc_url: "not-url".into(), production_rpc_url: "https://prod.example.test".into() };
        assert!(invalid.template(Environment::Prod).is_err());
    }
}
