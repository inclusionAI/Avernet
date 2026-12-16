use std::{collections::BTreeMap, fmt};

use serde::{Deserialize, Serialize};

use bcs_domain::{HumanMentionNotifyMode, MessageViewScope, OpeningMessage};

/// Participant info for group creation.
#[derive(Debug, Serialize, Deserialize)]
pub struct ParticipantInfo {
    pub bot_uuid: String,
    pub role: Option<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub tags: Vec<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub message_view_scope: Option<MessageViewScope>,
}

/// Participant slot binding for state-machine group creation.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ParticipantBindingInfo {
    #[serde(default)]
    pub source: String,
    #[serde(default)]
    pub bot_ids: Vec<String>,
}

#[derive(Debug, Clone, Copy, Default, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum InlineEventPayloadMode {
    #[default]
    MetadataOnly,
    Full,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct InlineEventPayloadInfo {
    #[serde(default)]
    pub mode: InlineEventPayloadMode,
}

#[derive(Clone, Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case", deny_unknown_fields)]
pub enum InlineEventSinkInfo {
    Webhook {
        url: String,
        #[serde(default)]
        request_timeout_ms: Option<u64>,
    },
}

impl fmt::Debug for InlineEventSinkInfo {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Webhook {
                request_timeout_ms, ..
            } => formatter
                .debug_struct("Webhook")
                .field("url", &"[REDACTED]")
                .field("request_timeout_ms", request_timeout_ms)
                .finish(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct InlineGroupEventSubscriptionInfo {
    pub name: String,
    pub event_filters: Vec<String>,
    #[serde(default)]
    pub payload: InlineEventPayloadInfo,
    pub sink: InlineEventSinkInfo,
}

/// Request to create a group.
#[derive(Debug, Serialize, Deserialize)]
pub struct CreateGroupRequest {
    #[serde(default,skip_serializing_if="Option::is_none",deserialize_with="bcs_domain::catalog_labels::present_input")]
    pub catalog_labels:Option<bcs_domain::catalog_labels::CatalogLabelsInput>,
    /// Optional create-only identity. An existing ID conflicts; use authorized
    /// PATCH instead of replacing an existing Group through creation.
    pub id: Option<String>,
    pub label: Option<String>,
    /// Mode is deprecated - kept for backward compatibility, defaults to "agent"
    #[serde(skip_serializing_if = "Option::is_none")]
    pub mode: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub driver_bot: Option<String>,
    #[serde(default)]
    pub participants: Vec<ParticipantInfo>,
    /// Group-scoped state-machine participant slot bindings.
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub participant_bindings: BTreeMap<String, ParticipantBindingInfo>,
    /// Target actor for `group_kind=dm` creation. Preferred over legacy
    /// `participants[0].bot_uuid` when creating Human↔Bot DMs.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub target_actor_id: Option<String>,
    /// Routing policy for the group (optional, defaults to Hybrid + SendToDriver).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub routing_policy: Option<serde_json::Value>,
    /// User-provided group context (optional description of collaboration goal/background).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub context: Option<String>,
    /// Optional Group opening-message template. Chat and Manager-Worker use a
    /// Session scope; StateMachine uses a Run scope.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub opening_message: Option<OpeningMessage>,
    /// Group topic (sets the group label as "Group: {topic}").
    #[serde(skip_serializing_if = "Option::is_none")]
    pub topic: Option<String>,
    /// Group kind: "normal" (default) or "dm" (1:1 direct message).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub group_kind: Option<String>,
    /// Accepted legacy input; ignored and absent from responses and runtime configuration.
    #[serde(default, rename = "service_spec", skip_serializing, deserialize_with = "ignore_retired_service_spec")]
    pub retired_service_spec: (),
    /// Group strategy: "chat" (default), "manager_worker", or "state_machine".
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub group_strategy: Option<String>,
    /// Create the initial Session during normal group creation, including StateMachine.
    /// Defaults to true. False is unsupported for DM and non-empty inline
    /// event subscriptions; it does not prevent later explicit Session creation.
    #[serde(default = "default_create_initial_session")]
    pub create_initial_session: bool,
    /// External Human-mention notifications for normal Groups. Defaults to all.
    #[serde(default)]
    pub human_mention_notify_mode: HumanMentionNotifyMode,
    /// Actor (bot_uuid or human_xxx) that initiated group creation.
    /// Defaults to driver_bot when not specified (backward compatible).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub originator: Option<String>,
    /// Optional CollaborationDefinition YAML to persist and bind as the
    /// group's default state-machine definition.
    #[serde(
        default,
        alias = "definition_yaml",
        skip_serializing_if = "Option::is_none"
    )]
    pub collaboration_definition_yaml: Option<String>,
    /// Whether service invocation session creation should auto-start the
    /// bound state-machine definition. This is persisted in the runtime
    /// binding when `collaboration_definition_yaml` is provided.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub auto_start_on_service_invocation: Option<bool>,
    /// Whether group creation should immediately start the initial
    /// service-invocation run. Defaults to true for backward compatibility.
    /// Only applies when create_initial_session is true.
    /// Clients that must provision group-scoped runtime resources first can
    /// set this to false and explicitly start the returned `session_id`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub start_initial_run: Option<bool>,
    /// Group visibility: "public" or "private" (default). Public groups allow
    /// any actor to create sessions.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub visibility: Option<String>,
    /// Whether this Group is configured as an A2A Agent. The wire key is
    /// exactly `supportA2A`. Omission resolves to `false` at command
    /// assembly; an explicit `true` is only legal for a `public` `normal`
    /// Group with a routable ASCII `[A-Za-z0-9_-]{1,64}` id and is rejected
    /// before any DM pair reuse, definition save, or Group write.
    /// `null` and non-boolean values are rejected.
    #[serde(
        rename = "supportA2A",
        default,
        deserialize_with = "deserialize_present_non_null",
        skip_serializing_if = "Option::is_none"
    )]
    pub support_a2a: Option<bool>,
    /// Event Subscriptions provisioned atomically with this Group.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub event_subscriptions: Vec<InlineGroupEventSubscriptionInfo>,
}

fn default_create_initial_session() -> bool {
    true
}

fn deserialize_present_non_null<'de, D, T>(deserializer: D) -> Result<Option<T>, D::Error>
where
    D: serde::Deserializer<'de>,
    T: Deserialize<'de>,
{
    T::deserialize(deserializer).map(Some)
}

/// Response from group creation.
#[derive(Debug, Deserialize)]
pub struct CreateGroupResponse {
    /// Group ID. Supports both "id" (current) and "group_id" (legacy pre-prod) field names.
    #[serde(alias = "group_id")]
    pub id: String,
    /// Mode is deprecated - may not be present in new responses
    #[serde(default)]
    pub mode: Option<String>,
    pub driver_bot: String,
    pub participants: Vec<String>,
    /// Chat URL for the group (if botchat_url is configured on server)
    #[serde(default)]
    pub chat_url: Option<String>,
    /// Initial BCS session created for the group. The alias preserves
    /// compatibility with servers that expose the detail field name.
    #[serde(default, alias = "latest_running_session_id")]
    pub session_id: Option<String>,
    /// Group kind returned by the server ("normal" or "dm").
    #[serde(default)]
    pub group_kind: Option<String>,
    /// Canonical pair key for DM groups.
    #[serde(default)]
    pub dm_pair_key: Option<String>,
    /// Whether this request created a new group. For DM creation this is
    /// false when an existing canonical pair is reused.
    #[serde(default)]
    pub created: Option<bool>,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn create_group_request_notify_mode_defaults_and_accepts_known_values() {
        for mode in [None, Some("all"), Some("driver_bot_only"), Some("none")] {
            let mut value = serde_json::json!({"driver_bot": "driver"});
            if let Some(mode) = mode {
                value["human_mention_notify_mode"] = serde_json::json!(mode);
            }
            let request: CreateGroupRequest = serde_json::from_value(value).unwrap();
            assert_eq!(serde_json::to_value(request.human_mention_notify_mode).unwrap(), mode.unwrap_or("all"));
        }
    }

    #[test]
    fn create_group_request_rejects_invalid_notify_modes() {
        for mode in [serde_json::Value::Null, serde_json::json!("invalid"), serde_json::json!(1),
            serde_json::json!(false), serde_json::json!([]), serde_json::json!({})] {
            assert!(serde_json::from_value::<CreateGroupRequest>(serde_json::json!({
                "driver_bot": "driver", "human_mention_notify_mode": mode
            })).is_err());
        }
    }

    #[test]
    fn create_group_request_defaults_to_creating_initial_session() {
        let request: CreateGroupRequest = serde_json::from_value(serde_json::json!({
            "driver_bot": "driver"
        }))
        .unwrap();
        assert_eq!(serde_json::to_value(request).unwrap()["create_initial_session"], true);
    }

    #[test]
    fn create_group_request_preserves_explicit_no_session() {
        let request: CreateGroupRequest = serde_json::from_value(serde_json::json!({
            "driver_bot": "driver",
            "create_initial_session": false
        }))
        .unwrap();
        assert_eq!(serde_json::to_value(request).unwrap()["create_initial_session"], false);
    }

    #[test]
    fn create_group_request_rejects_non_boolean_session_choice() {
        for value in [serde_json::Value::Null, serde_json::json!("false"), serde_json::json!(0)] {
            assert!(serde_json::from_value::<CreateGroupRequest>(serde_json::json!({
                "driver_bot": "driver",
                "create_initial_session": value
            })).is_err());
        }
    }

    #[test]
    fn create_group_request_supports_dm_without_driver_bot() {
        let req: CreateGroupRequest = serde_json::from_value(serde_json::json!({
            "group_kind": "dm",
            "target_actor_id": "bot_1",
            "participants": []
        }))
        .expect("dm create request should not require driver_bot");

        assert_eq!(req.driver_bot, None);
        assert_eq!(req.target_actor_id.as_deref(), Some("bot_1"));
        assert_eq!(req.group_kind.as_deref(), Some("dm"));
    }

    #[test]
    fn create_group_request_accepts_inline_event_subscriptions_without_exposing_url_in_debug() {
        let req: CreateGroupRequest = serde_json::from_value(serde_json::json!({
            "driver_bot": "bot_1",
            "participants": [{"bot_uuid": "bot_1", "role": "driver"}],
            "event_subscriptions": [{
                "name": "group-webhook",
                "event_filters": ["group.*", "session.*"],
                "payload": {"mode": "metadata_only"},
                "sink": {
                    "type": "webhook",
                    "url": "http://127.0.0.1:28082/events",
                    "request_timeout_ms": 2000
                }
            }]
        }))
        .expect("legacy create request should accept inline subscriptions");

        assert_eq!(req.event_subscriptions.len(), 1);
        let debug = format!("{req:?}");
        assert!(!debug.contains("127.0.0.1"));
        assert!(debug.contains("[REDACTED]"));
    }

    #[test]
    fn create_group_response_accepts_legacy_payload() {
        let res: CreateGroupResponse = serde_json::from_value(serde_json::json!({
            "id": "group_1",
            "driver_bot": "bot_a",
            "participants": ["bot_a", "bot_b"]
        }))
        .expect("legacy create response should deserialize");

        assert_eq!(res.created, None);
        assert_eq!(res.group_kind, None);
        assert_eq!(res.session_id, None);
    }

    #[test]
    fn group_creation_responses_expose_initial_session_id() {
        let created: CreateGroupResponse = serde_json::from_value(serde_json::json!({
            "id": "group_1",
            "driver_bot": "bot_a",
            "participants": ["bot_a", "bot_b"],
            "latest_running_session_id": "group_1:initial"
        }))
        .expect("create response session alias should deserialize");
        assert_eq!(created.session_id.as_deref(), Some("group_1:initial"));

    }

    #[test]
    fn create_group_request_support_a2_a_defaults_none_and_keeps_present_values() {
        let omitted: CreateGroupRequest = serde_json::from_value(serde_json::json!({
            "driver_bot": "driver"
        }))
        .expect("omitted");
        assert_eq!(omitted.support_a2a, None);

        for value in [true, false] {
            let request: CreateGroupRequest = serde_json::from_value(serde_json::json!({
                "driver_bot": "driver",
                "supportA2A": value
            }))
            .expect("explicit boolean");
            assert_eq!(request.support_a2a, Some(value));
        }

        // The legacy create body does not reject unknown fields (historical
        // clients send extra keys), so the snake_case spelling is simply
        // ignored — it never reaches the switch.
        let misspelled: CreateGroupRequest = serde_json::from_value(serde_json::json!({
            "driver_bot": "driver",
            "support_a2a": true
        }))
        .expect("unknown fields are tolerated on the legacy body");
        assert_eq!(misspelled.support_a2a, None);
    }

    #[test]
    fn create_group_request_rejects_null_and_non_boolean_support_a2_a() {
        for value in [serde_json::Value::Null, serde_json::json!("true"), serde_json::json!(0)] {
            assert!(
                serde_json::from_value::<CreateGroupRequest>(serde_json::json!({
                    "driver_bot": "driver",
                    "supportA2A": value
                }))
                .is_err()
            );
        }
    }

    #[test]
    fn create_group_response_exposes_dm_created_semantics() {
        let res: CreateGroupResponse = serde_json::from_value(serde_json::json!({
            "id": "dm_1",
            "driver_bot": "bot_a",
            "participants": ["human_1", "bot_a"],
            "group_kind": "dm",
            "dm_pair_key": "bot_a|human_1",
            "created": false
        }))
        .expect("dm create response should deserialize");

        assert_eq!(res.group_kind.as_deref(), Some("dm"));
        assert_eq!(res.dm_pair_key.as_deref(), Some("bot_a|human_1"));
        assert_eq!(res.created, Some(false));
    }
}

fn ignore_retired_service_spec<'de, D: serde::Deserializer<'de>>(deserializer: D) -> Result<(), D::Error> {
    let _ = <serde::de::IgnoredAny as Deserialize>::deserialize(deserializer)?;
    Ok(())
}
