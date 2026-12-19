use super::*;
use crate::BcsConfig;
use std::path::Path;

const ENVIRONMENTS: [Environment; 5] = [
    Environment::Local, Environment::Dev, Environment::Pre, Environment::Prod, Environment::Gray,
];
const DISABLED: &str = "bcn_url=''\nbaas_url=''\n";

fn write(dir: &Path, environment: Environment, content: &str) {
    std::fs::write(dir.join(format!("agent-card-template{}.toml", environment.config_suffix())), content).unwrap();
}

fn endpoints(name: &str) -> String {
    format!("bcn_url='https://runtime-{name}.example.test/a2a/agents/{{bot_id}}'\nbaas_url='https://rpc-{name}.example.test/a2a/rpc'")
}

#[test]
fn selected_file_alone_controls_both_addresses_including_explicit_shared_endpoints() {
    let dir = tempfile::tempdir().unwrap();
    for env in ENVIRONMENTS { write(dir.path(), env, &endpoints(env.as_str())); }
    for env in ENVIRONMENTS {
        let name = env.as_str();
        let template = load(dir.path(), env).unwrap().unwrap();
        let card = template.build("bot:owner", "Bot", None).unwrap();
        assert_eq!(card["supportedInterfaces"][0]["url"], format!("https://runtime-{name}.example.test/a2a/agents/bot%3Aowner"));
        assert_eq!(card["supportedInterfaces"][1]["url"], format!("https://rpc-{name}.example.test/a2a/rpc"));
        write(dir.path(), env, &endpoints("prod"));
        let shared = load(dir.path(), env).unwrap().unwrap().build("bot:owner", "Bot", None).unwrap();
        assert_eq!(shared["supportedInterfaces"][0]["url"], "https://runtime-prod.example.test/a2a/agents/bot%3Aowner");
        assert_eq!(shared["supportedInterfaces"][1]["url"], "https://rpc-prod.example.test/a2a/rpc");
    }
}

#[test]
fn missing_and_explicitly_empty_disable_generation_without_fallback() {
    assert!(BcsConfig::default().agent_card_template.is_none());
    for env in ENVIRONMENTS {
        let dir = tempfile::tempdir().unwrap();
        for other in ENVIRONMENTS {
            if other != env { write(dir.path(), other, &endpoints("prod")); }
        }
        assert!(load(dir.path(), env).unwrap().is_none());
        write(dir.path(), env, DISABLED);
        assert!(load(dir.path(), env).unwrap().is_none());
    }
}

#[test]
fn malformed_partial_unknown_invalid_and_unreadable_files_are_errors() {
    let dir = tempfile::tempdir().unwrap();
    for content in ["bad toml", "", "baas_url=42", "baas_url='https://rpc.example.test'",
        "bcn_url='https://runtime.example.test/a2a/agents/{bot_id}'", "bcn_url=''\nbaas_url='https://rpc.example.test'",
        "bcn_url='https://runtime.example.test/a2a/agents/{bot_id}'\nbaas_url=''", "bcn_url=''\nbaas_url=''\nunknown=true",
        "bcn_url='https://runtime.example.test/path'\nbaas_url='https://rpc.example.test'",
        "bcn_url='https://runtime.example.test/a2a/agents/{bot_id}'\nbaas_url='invalid'", "bcn_url='  '\nbaas_url=' '"] {
        write(dir.path(), Environment::Local, content);
        let error = load(dir.path(), Environment::Local).unwrap_err();
        assert!(error.contains("agent-card-template-local.toml"), "{error}");
    }
    let path = dir.path().join("agent-card-template-local.toml");
    std::fs::remove_file(&path).unwrap();
    std::fs::create_dir(&path).unwrap();
    assert!(load(dir.path(), Environment::Local).is_err());
}

#[test]
fn directory_single_file_and_standalone_env_use_the_same_validated_template() {
    let directory = tempfile::tempdir().unwrap();
    let dir = directory.path().to_path_buf();
    let path = dir.join("bcs-config.toml");
    std::fs::write(&path, "bots_base_dir='/bots'\n").unwrap();
    std::fs::write(dir.join("catalog-labels.toml"), "[labels]\n").unwrap();
    let environment = Environment::resolve();
    assert!(BcsConfig::from_file(&path).unwrap().agent_card_template.is_none());
    for (content, enabled) in [(endpoints("selected"), true), (DISABLED.into(), false)] {
        write(&dir, environment, &content);
        for config in [BcsConfig::from_file(&path).unwrap(), BcsConfig::try_load_with_env(Some(&dir)).unwrap(),
            BcsConfig::load_with_env(Some(&dir)), BcsConfig::try_load_with_env(Some(&path)).unwrap(),
            BcsConfig::load_with_env(Some(&path))] {
            assert_eq!(config.agent_card_template.is_some(), enabled);
        }
    }
    write(&dir, environment, "baas_url='invalid'");
    assert!(BcsConfig::from_file(&path).is_err());
    assert!(BcsConfig::try_load_with_env(Some(&dir)).is_err());
    assert!(std::panic::catch_unwind(|| BcsConfig::load_with_env(Some(&dir))).is_err());
    std::fs::rename(&path, dir.join(format!("bcs-config{}.toml", environment.config_suffix()))).unwrap();
    write(&dir, environment, &endpoints("selected"));
    assert!(BcsConfig::try_load_with_env(Some(&dir)).unwrap().agent_card_template.is_some());
    assert!(BcsConfig::load_with_env(Some(&dir)).agent_card_template.is_some());
}
