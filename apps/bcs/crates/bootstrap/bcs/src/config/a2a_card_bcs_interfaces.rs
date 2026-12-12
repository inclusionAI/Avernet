//! `[a2a_card_bcs_interfaces]`: BCS's own A2A addresses added to business
//! AgentCards. Set it per environment only; arrays in an env file replace the
//! base file's arrays. Absent or empty means the Cards are left unchanged.
use std::sync::Arc;
use serde::{Deserialize, Serialize};
use bcs_service_api::types::a2a_bot::a2a_card_bcs_interfaces::{BcsInterface, BcsInterfacePolicy};

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct A2aCardBcsInterfacesConfig {
    /// Current BCS interfaces, prepended to every Card in this order.
    #[serde(default)]
    pub active: Vec<BcsInterface>,
    /// Retired BCS interfaces: stripped from Cards and never added.
    #[serde(default)]
    pub previous: Vec<BcsInterface>,
}

impl A2aCardBcsInterfacesConfig {
    /// The validated policy; an invalid section refuses startup.
    pub fn policy(&self) -> Result<Arc<BcsInterfacePolicy>, String> {
        BcsInterfacePolicy::new(self.active.clone(), self.previous.clone())
            .map(Arc::new).map_err(|e| format!("a2a_card_bcs_interfaces: {e}"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn absent_section_is_disabled_and_invalid_entries_refuse_startup() {
        let config = crate::BcsConfig::default();
        assert!(config.a2a_card_bcs_interfaces.policy().unwrap().is_disabled());
        let parsed: A2aCardBcsInterfacesConfig = toml::from_str(r#"
            [[active]]
            url = "https://bcs.example.com/bcs/a2a/agents/{bot_id}"
            protocol_binding = "JSONRPC"
            protocol_version = "1.0"
            [[previous]]
            url = "https://old.example.com/a2a/{bot_id}"
            protocol_binding = "JSONRPC"
            protocol_version = "1.0"
        "#).unwrap();
        let policy = parsed.policy().unwrap();
        assert_eq!((policy.active().len(), policy.previous().len()), (1, 1));
        for bad in [
            "[[active]]\nurl='https://bcs.example.com/{bot_id}'\nprotocol_binding='JSONRPC'\nprotocol_version='0.3'",
            "[[active]]\nurl='https://bcs.example.com/?bot={bot_id}'\nprotocol_binding='JSONRPC'\nprotocol_version='1.0'",
            "[[active]]\nurl='https://{bot_id}.example.com/'\nprotocol_binding='JSONRPC'\nprotocol_version='1.0'",
        ] {
            let parsed: A2aCardBcsInterfacesConfig = toml::from_str(bad).unwrap();
            assert!(parsed.policy().is_err(), "{bad}");
        }
        assert!(toml::from_str::<A2aCardBcsInterfacesConfig>("recognized_urls=[]").is_err());
        assert!(toml::from_str::<A2aCardBcsInterfacesConfig>("[[active]]\nurl='u'\nprotocol_binding='JSONRPC'\nprotocol_version='1.0'\nextra=1").is_err());
    }

    #[test]
    fn environment_file_replaces_the_base_arrays() {
        let mut base: serde_json::Value = serde_json::json!({"a2a_card_bcs_interfaces": {"active": [
            {"url": "https://base.example.com/a2a/{bot_id}", "protocol_binding": "JSONRPC", "protocol_version": "1.0"}]}});
        let env = serde_json::json!({"a2a_card_bcs_interfaces": {"active": [
            {"url": "https://prod.example.com/a2a/{bot_id}", "protocol_binding": "JSONRPC", "protocol_version": "1.0"}]}});
        crate::config_loader::deep_merge(&mut base, &env);
        let merged: A2aCardBcsInterfacesConfig = serde_json::from_value(base["a2a_card_bcs_interfaces"].clone()).unwrap();
        assert_eq!(merged.active.len(), 1);
        assert_eq!(merged.active[0].url, "https://prod.example.com/a2a/{bot_id}");
        assert!(merged.previous.is_empty());
    }
}
