//! Trusted public address configuration for group A2A publication.

use serde::{Deserialize, Serialize};

/// Trusted-address + entry configuration of the anonymous public group
/// A2A Card route.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct GroupPublicationConfig {
    /// Whether the ordinary host mounts the anonymous public Card route.
    #[serde(default)]
    pub enabled: bool,
    /// Trusted external base of the deployment; `supportedInterfaces[0].url`
    /// is this base plus `G`. Production accepts only external `https`
    /// without userinfo, query or fragment; only the explicit test profile
    /// admits loopback `http` (spec §4).
    #[serde(default)]
    pub public_base_url: Option<String>,
    /// `documentationUrl` published on the Card — the deployment's group
    /// access documentation; validated to the same shape as the base when
    /// the entry is enabled.
    #[serde(default)]
    pub documentation_url: Option<String>,
}

#[cfg(test)]
mod tests {
    use super::GroupPublicationConfig;
    use crate::config::BcsConfig;
    use crate::config::validation::validate_loaded_config_for_environment;
    use crate::config_loader::Environment;

    #[test]
    fn group_publication_defaults_off_and_round_trips() {
        let config = BcsConfig::default();
        assert!(!config.group_publication.enabled);
        assert!(config.group_publication.public_base_url.is_none());
        assert!(config.group_publication.documentation_url.is_none());
        let reloaded: BcsConfig =
            serde_json::from_value(serde_json::to_value(&config).unwrap()).unwrap();
        assert!(!reloaded.group_publication.enabled);
        let parsed: GroupPublicationConfig = toml::from_str("").unwrap();
        assert!(!parsed.enabled);
    }


    #[test]
    fn group_publication_addresses_follow_the_deployment_profile() {
        let mut config = BcsConfig::default();
        // Enabled without a base or documentation URL fails even locally.
        config.group_publication.enabled = true;
        assert!(
            validate_loaded_config_for_environment(&config, Environment::Local).is_err()
        );
        // The explicit test profile admits loopback HTTP with both URLs.
        config.group_publication.public_base_url = Some("http://127.0.0.1:8000".to_string());
        config.group_publication.documentation_url =
            Some("https://gateway.example.test/docs/group-a2a".to_string());
        assert!(validate_loaded_config_for_environment(&config, Environment::Local).is_ok());

        for profile in [Environment::Local, Environment::Dev] {
            for base in ["http://localhost", "http://[::1]", "http://127.1.2.3"] {
                config.group_publication.public_base_url = Some(base.into());
                assert!(validate_loaded_config_for_environment(&config, profile).is_ok(), "{base}");
            }
            for base in ["http://gateway.example.test", "http://localhost.example.test", "http://10.0.0.2", "http://[::]"] {
                config.group_publication.public_base_url = Some(base.into());
                assert!(validate_loaded_config_for_environment(&config, profile).is_err(), "{base}");
            }
        }
        // Production requires an external https without userinfo, query or
        // fragment, and a host-literal policy check that refuses loopback,
        // intranet IPs and `localhost` names.
        for base in [
            "http://127.0.0.1:8000",
            "ftp://gateway.example.test",
            "https://user:pass@gateway.example.test",
            "https://gateway.example.test?q=1",
            "https://gateway.example.test#frag",
            "https://localhost",
            "https://127.0.0.1",
            "https://10.0.0.1",
            "https://192.168.1.1",
        ] {
            config.group_publication.public_base_url = Some(base.to_string());
            let outcome = validate_loaded_config_for_environment(&config, Environment::Prod);
            assert!(outcome.is_err(), "base {base:?} must be rejected in prod");
        }
        config.group_publication.public_base_url =
            Some("https://gateway.example.test/avernet".to_string());
        config.group_publication.documentation_url =
            Some("https://docs.example.test/group-a2a".to_string());
        assert!(validate_loaded_config_for_environment(&config, Environment::Prod).is_ok());
        // A production profile also demands an https documentationUrl.
        config.group_publication.documentation_url =
            Some("http://docs.example.test/group-a2a".to_string());
        assert!(
            validate_loaded_config_for_environment(&config, Environment::Prod).is_err(),
            "http documentationUrl must be rejected in prod"
        );
        assert!(validate_loaded_config_for_environment(&config, Environment::Local).is_ok());
        config.group_publication.documentation_url = Some("https://name:password@docs.example.test/help".into());
        for profile in [Environment::Local, Environment::Prod] {
            assert!(validate_loaded_config_for_environment(&config, profile).is_err());
        }
        // Disabled entries escape the whole policy.
        config.group_publication.enabled = false;
        assert!(validate_loaded_config_for_environment(&config, Environment::Prod).is_ok());
    }
}
