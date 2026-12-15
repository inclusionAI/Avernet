use bcs_service_api::types::a2a_card_projection::project_agent_card_capabilities;
use serde_json::json;

#[test]
fn management_admitted_empty_descriptions_project_without_losing_whitespace() {
    for description in ["", " \t\n", "多语言简介"] {
        let card = json!({
            "name": "Example Bot",
            "description": description,
            "version": "1.0.0",
            "supportedInterfaces": [{
                "url": "https://example.org/a2a/rpc",
                "protocolBinding": "JSONRPC",
                "protocolVersion": "1.0"
            }],
            "capabilities": {"streaming": true},
            "defaultInputModes": ["text/plain"],
            "defaultOutputModes": ["text/plain"],
            "skills": []
        });
        bcs_domain::a2a_management::validate_management_card(&card).unwrap();
        let projected = project_agent_card_capabilities(Some(&card)).unwrap();
        assert_eq!(projected.summary.as_deref(), Some(description));
        assert_eq!(projected.skills, Some(vec![]));
    }
}

#[test]
fn description_projection_rejects_non_strings_and_preserves_absent_legacy_field() {
    for value in [json!(null), json!(42), json!([]), json!({})] {
        assert!(project_agent_card_capabilities(Some(&json!({"description": value}))).is_err());
    }
    // Partial legacy projections have no description; their existing None
    // behavior is distinct from a present, intentionally empty string.
    assert_eq!(project_agent_card_capabilities(Some(&json!({}))).unwrap().summary, None);
}

#[test]
fn empty_card_description_does_not_relax_skill_description_projection() {
    for description in ["", " \t\n"] {
        let card = json!({"description":"", "skills":[{"id":"query","description":description}]});
        assert!(project_agent_card_capabilities(Some(&card)).is_err());
    }
}
