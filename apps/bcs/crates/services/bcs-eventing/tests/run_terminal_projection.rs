use bcs_eventing::{EventCatalog, event_filter_matches, project_event, validate_event_filter};
use bcs_service_api::types::{EventEnvelope, EventPayloadMode};

#[test]
fn run_terminal_facts_match_existing_wildcards_and_project_without_private_content() {
    let catalog = EventCatalog::load_embedded().unwrap();
    for fixture in [
        include_str!("../../../../api-contracts/events/v1/fixtures/state_machine.run.failed.full.json"),
        include_str!("../../../../api-contracts/events/v1/fixtures/state_machine.run.aborted.metadata_only.json"),
    ] {
        let event: EventEnvelope = serde_json::from_str(fixture).unwrap();
        for filter in [event.event_type.as_str(), "state_machine.*", "state_machine.run.*"] {
            validate_event_filter(&catalog, filter).unwrap();
            assert!(event_filter_matches(filter, &event.event_type));
        }
        assert!(!event_filter_matches("state_machine.node.*", &event.event_type));
        assert!(catalog.event(&event.event_type).unwrap().content_fields.is_empty());
        for mode in [EventPayloadMode::Full, EventPayloadMode::MetadataOnly] {
            let body = project_event(&event, &catalog, mode, 4096).unwrap();
            let projected: EventEnvelope = serde_json::from_slice(&body).unwrap();
            assert_eq!(projected.data, event.data);
        }
    }
}
