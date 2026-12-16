//! Compatibility contract for environment-specific profile Card endpoints.
use super::*;
use crate::BcsConfig;
use std::path::Path;

const LEGACY: &str = "[agent_card_template]\npre_rpc_url='https://pre.example.test/a2a/rpc'\nproduction_rpc_url='https://prod.example.test/a2a/rpc'\n";
const ENVIRONMENTS: [Environment; 5] = [
    Environment::Local, Environment::Dev, Environment::Pre, Environment::Prod, Environment::Gray,
];

fn legacy() -> BcsConfig {
    toml::from_str(&format!("bots_base_dir='/bots'\n{LEGACY}")).unwrap()
}

fn write_override(directory: &Path, environment: Environment, content: &str) {
    std::fs::write(directory.join(format!("agent-card-template{}.toml", environment.config_suffix())), content).unwrap();
}

fn card_url(config: &BcsConfig, environment: Environment) -> Option<String> {
    config.agent_card_template_for(environment).unwrap().map(|template| {
        template.build("bot:owner", "Bot", Some("")).unwrap()["supportedInterfaces"][0]["url"]
            .as_str().unwrap().to_owned()
    })
}

#[test]
fn each_environment_overrides_both_legacy_slots_without_cross_environment_fallback() {
    let directory = tempfile::tempdir().unwrap();
    for environment in ENVIRONMENTS {
        write_override(directory.path(), environment,
            &format!("rpc_url='https://{}.example.test/a2a/rpc'", environment.as_str()));
    }
    for environment in ENVIRONMENTS {
        let mut config = legacy();
        load_environment_override(&mut config, directory.path(), environment).unwrap();
        for consumer_environment in ENVIRONMENTS {
            assert_eq!(card_url(&config, consumer_environment),
                Some(format!("https://{}.example.test/a2a/rpc", environment.as_str())));
        }
    }
}

#[test]
fn absent_file_keeps_legacy_and_empty_file_url_disables_instead_of_falling_back() {
    let directory = tempfile::tempdir().unwrap();
    for environment in ENVIRONMENTS {
        let mut config = legacy();
        let expected = card_url(&config, environment);
        load_environment_override(&mut config, directory.path(), environment).unwrap();
        assert_eq!(card_url(&config, environment), expected);
        write_override(directory.path(), environment, "rpc_url=''\n");
        load_environment_override(&mut config, directory.path(), environment).unwrap();
        assert!(card_url(&config, environment).is_none());
    }
    let mut config = BcsConfig::default();
    let other_directory = tempfile::tempdir().unwrap();
    load_environment_override(&mut config, other_directory.path(), Environment::Local).unwrap();
    assert!(card_url(&config, Environment::Local).is_none());
    write_override(other_directory.path(), Environment::Local, "rpc_url='https://local.example.test/a2a/rpc'");
    load_environment_override(&mut config, other_directory.path(), Environment::Local).unwrap();
    assert_eq!(card_url(&config, Environment::Local), Some("https://local.example.test/a2a/rpc".into()));
}

#[test]
fn malformed_missing_key_unknown_key_invalid_url_and_io_errors_never_fall_back() {
    let directory = tempfile::tempdir().unwrap();
    for content in ["bad toml", "", "rpc_url=42", "rpc_url='https://example.test'\nunknown=true",
        "rpc_url='not-a-url'", "rpc_url='   '", "rpc_url='${UNEXPANDED}'"] {
        write_override(directory.path(), Environment::Local, content);
        let mut config = legacy();
        let error = load_environment_override(&mut config, directory.path(), Environment::Local).unwrap_err();
        assert!(error.contains("agent-card-template-local.toml"), "{error}");
        assert_eq!(card_url(&config, Environment::Local), card_url(&legacy(), Environment::Local));
    }
    let path = directory.path().join("agent-card-template-local.toml");
    std::fs::remove_file(&path).unwrap();
    std::fs::create_dir(&path).unwrap();
    assert!(load_environment_override(&mut legacy(), directory.path(), Environment::Local).is_err());
}

#[test]
fn all_loading_entry_points_apply_override_and_fail_closed_on_invalid_override() {
    let directory = tempfile::tempdir().unwrap();
    let dir = directory.path().to_path_buf();
    let path = dir.join("bcs-config.toml");
    std::fs::write(&path, format!("bots_base_dir='/bots'\n{LEGACY}")).unwrap();
    std::fs::write(dir.join("catalog-labels.toml"), "[labels]\n").unwrap();
    let environment = Environment::resolve();
    for (content, expected) in [
        ("rpc_url='https://selected.example.test/a2a/rpc'", Some("https://selected.example.test/a2a/rpc".to_owned())),
        ("rpc_url=''", None),
    ] {
        write_override(&dir, environment, content);
        for config in [
            BcsConfig::from_file(&path).unwrap(),
            BcsConfig::try_load_with_env(Some(&dir)).unwrap(),
            BcsConfig::load_with_env(Some(&dir)),
            BcsConfig::try_load_with_env(Some(&path)).unwrap(),
            BcsConfig::load_with_env(Some(&path)),
        ] {
            assert_eq!(card_url(&config, environment), expected);
        }
    }
    write_override(&dir, environment, "rpc_url='invalid'");
    assert!(BcsConfig::from_file(&path).unwrap_err().to_string().contains("rpc_url"));
    assert!(BcsConfig::try_load_with_env(Some(&dir)).unwrap_err().contains("rpc_url"));
    assert!(std::panic::catch_unwind(|| BcsConfig::load_with_env(Some(&dir))).is_err());
    // Environment-only installations use the same sibling file contract.
    std::fs::rename(&path, dir.join(format!("bcs-config{}.toml", environment.config_suffix()))).unwrap();
    write_override(&dir, environment, "rpc_url=''");
    assert!(card_url(&BcsConfig::try_load_with_env(Some(&dir)).unwrap(), environment).is_none());
    assert!(card_url(&BcsConfig::load_with_env(Some(&dir)), environment).is_none());
}
