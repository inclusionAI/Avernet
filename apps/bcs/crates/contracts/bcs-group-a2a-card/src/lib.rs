//! The single shared HTTP+JSON wire projection of a published
//! collaboration group's A2A Agent Card (group A2A publication spec §4).
//!
//! This is the LEAF contracts crate every consumer of the group A2A Card
//! and its extension URIs depends on: the ordinary host's anonymous Card
//! route, the application publication read boundary, the catalog writer
//! (T5) and the outbound client stack. Both public read boundaries call
//! this one encoder: they build the exact same typed projection from the
//! same authoritative snapshot facts. It deliberately carries no Group
//! context, members, workflow, chat history, credentials or LOCAL
//! template content, and its strongly-typed shape cannot encode
//! `securitySchemes`, `securityRequirements`, interface-level security or
//! an interface `tenant` at all. The crate depends on nothing but
//! serde + url — transport and service-API crates stay unaware of it.

use serde::{Deserialize, Serialize};

/// `G` of spec §4: the operation root every public group exposes under the
/// trusted public base. The Card GET address is `G/agent-card.json` and the
/// single interface URL is the public base plus `G` — never a per-method
/// URL, the Card URL itself, or anything derived from a request.
pub const GROUP_A2A_GROUP_PATH: &str = "/api/v1/collaboration/a2a/groups";

/// The Card GET discovery segment (spec §4): `G/agent-card.json`.
pub const GROUP_A2A_CARD_SEGMENT: &str = "agent-card.json";

/// Required group-caller extension U (spec §5).
///
/// ROLES NEVER COLLAPSE: the extension URI — what `A2A-Extensions`
/// negotiates and what `capabilities.extensions[].uri` declares — is the
/// NORMATIVE-DOC URL (the `.md` contract). The parameter Schema's `$id`
/// (the `.schema.json` URL) appears ONLY as the declaration's
/// `params.metadataSchema.$ref`; two constants per extension keep the
/// roles apart.
pub const GROUP_CALLER_EXTENSION_URI: &str = "https://github.com/inclusionAI/Avernet/blob/dev/apps/bcs/assets/group-a2a/group-caller.v1.md";
/// The U parameter Schema's `$id` — the value of the declaration's
/// `params.metadataSchema.$ref`, never an extension URI.
pub const GROUP_CALLER_SCHEMA_ID: &str = "https://github.com/inclusionAI/Avernet/blob/dev/apps/bcs/assets/group-a2a/group-caller.v1.schema.json";

/// Optional public-progress extension P (spec §5): same `required:false`
/// so clients that never send `includeProgress` can still select the
/// interface; its URI is the normative-doc URL and its parameter Schema
/// `$id` travels only inside `params.metadataSchema.$ref`.
pub const CALL_METADATA_EXTENSION_URI: &str = "https://github.com/inclusionAI/Avernet/blob/dev/apps/bcs/assets/group-a2a/call-metadata.v1.md";
/// The P parameter Schema's `$id` — `params.metadataSchema.$ref` only.
pub const CALL_METADATA_SCHEMA_ID: &str = "https://github.com/inclusionAI/Avernet/blob/dev/apps/bcs/assets/group-a2a/call-metadata.v1.schema.json";

/// The one fixed, non-sensitive skill a collaboration group publishes.
pub const GROUP_A2A_SKILL_ID: &str = "group.execute";

/// The frozen wire projection revision this phase's HTTP Card publishes;
/// the Card's own version, not a Group, switch or catalog revision.
const CARD_VERSION: &str = "1";

/// The fixed non-sensitive description of every group Card. Never carries
/// Group context, template text or member data.
const CARD_DESCRIPTION: &str = "Avernet public collaboration group agent interface";

/// URL-shaped failures of the shared projection; never derived from
/// request data and never carrying credentials.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum GroupA2aCardError {
    /// The trusted public base is not a usable absolute http(s) URL.
    InvalidPublicBase,
    /// The Group ID cannot be addressed as one public path segment.
    UnsupportedGroupId,
}

impl std::fmt::Display for GroupA2aCardError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::InvalidPublicBase => write!(
                f,
                "the public base must be an absolute http(s) URL without userinfo, query or fragment"
            ),
            Self::UnsupportedGroupId => {
                write!(f, "the group id must match [A-Za-z0-9_-]{{1,64}}")
            }
        }
    }
}

impl std::error::Error for GroupA2aCardError {}

/// Independent, fail-closed addressability check over the raw ID bytes:
/// ASCII `[A-Za-z0-9_-]{1,64}`, no trimming, no percent-decoding, no
/// renaming. The manual-enable qualification decision (spec §3 地址限制)
/// lives in the V1 application layer; this check only guards URL
/// construction so a drifted caller can never publish an unaddressable or
/// traversable path segment.
fn is_addressable_group_id(group_id: &str) -> bool {
    (1..=64).contains(&group_id.len())
        && group_id.bytes().all(|byte| {
            byte.is_ascii_alphanumeric() || byte == b'_' || byte == b'-'
        })
}

/// The strongly typed HTTP+JSON Card. The field set is exactly the public
/// projection: no security declarations, no tenant, no context, members or
/// inherited LOCAL template extensions can be represented.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct GroupA2aCard {
    /// Display name, falling back to the group ID when absent or blank.
    pub name: String,
    /// Fixed non-sensitive description; never Group context.
    pub description: String,
    /// The frozen wire projection revision of this Card.
    pub version: String,
    /// Exactly one `HTTP+JSON` / `1.0` interface at the public base + `G`.
    pub supported_interfaces: Vec<GroupA2aInterface>,
    /// `streaming=true` declares the protocol; no `pushNotifications` or
    /// extended Card is published.
    pub capabilities: GroupA2aCapabilities,
    pub default_input_modes: Vec<String>,
    pub default_output_modes: Vec<String>,
    /// Exactly one fixed `group.execute` skill.
    pub skills: Vec<GroupA2aSkill>,
    /// Deployment-owned group access documentation URL, bound by the
    /// trusted configuration at each public boundary; never request data.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub documentation_url: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct GroupA2aInterface {
    /// Trusted public base + `G`, with no method-name suffix.
    pub url: String,
    /// Always `HTTP+JSON` on the final binding (spec §4).
    pub protocol_binding: String,
    /// Always A2A wire `1.0`.
    pub protocol_version: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct GroupA2aCapabilities {
    pub streaming: bool,
    /// Required caller extension U and optional progress extension P, each
    /// declared exactly once with its versioned parameter Schema `$ref`.
    pub extensions: Vec<GroupA2aExtension>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct GroupA2aExtension {
    pub uri: String,
    pub required: bool,
    pub params: GroupA2aExtensionParams,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct GroupA2aExtensionParams {
    pub metadata_schema: GroupA2aMetadataSchemaRef,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct GroupA2aMetadataSchemaRef {
    /// The versioned parameter Schema's `$id`.
    #[serde(rename = "$ref")]
    pub reference: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct GroupA2aSkill {
    pub id: String,
    pub name: String,
    pub description: String,
    pub tags: Vec<String>,
}

fn caller_extension() -> GroupA2aExtension {
    GroupA2aExtension {
        uri: GROUP_CALLER_EXTENSION_URI.to_string(),
        required: true,
        params: GroupA2aExtensionParams {
            metadata_schema: GroupA2aMetadataSchemaRef {
                reference: GROUP_CALLER_SCHEMA_ID.to_string(),
            },
        },
    }
}

fn progress_extension() -> GroupA2aExtension {
    GroupA2aExtension {
        uri: CALL_METADATA_EXTENSION_URI.to_string(),
        required: false,
        params: GroupA2aExtensionParams {
            metadata_schema: GroupA2aMetadataSchemaRef {
                reference: CALL_METADATA_SCHEMA_ID.to_string(),
            },
        },
    }
}

/// Build the public HTTP+JSON group Card from trusted facts only: the
/// deployment-configured public base, the qualified group ID and the
/// display name (blank falls back to the ID). Pure projection — no store,
/// Runner, catalog or network input returns inside the Card.
pub fn http_group_card(
    public_base: &str,
    group_id: &str,
    display_name: &str,
) -> Result<GroupA2aCard, GroupA2aCardError> {
    let base = public_base.trim().trim_end_matches('/');
    let parsed = url::Url::parse(base).map_err(|_| GroupA2aCardError::InvalidPublicBase)?;
    if parsed.scheme() != "https" && parsed.scheme() != "http" {
        return Err(GroupA2aCardError::InvalidPublicBase);
    }
    if parsed.username() != "" || parsed.password().is_some() {
        return Err(GroupA2aCardError::InvalidPublicBase);
    }
    if parsed.query().is_some() || parsed.fragment().is_some() {
        return Err(GroupA2aCardError::InvalidPublicBase);
    }
    if parsed.host_str().is_none() {
        return Err(GroupA2aCardError::InvalidPublicBase);
    }
    if !is_addressable_group_id(group_id) {
        return Err(GroupA2aCardError::UnsupportedGroupId);
    }
    let name = display_name.trim();
    let name = if name.is_empty() { group_id } else { name };
    Ok(GroupA2aCard {
        name: name.to_string(),
        description: CARD_DESCRIPTION.to_string(),
        version: CARD_VERSION.to_string(),
        supported_interfaces: vec![GroupA2aInterface {
            url: format!("{base}{}/{group_id}", GROUP_A2A_GROUP_PATH),
            protocol_binding: "HTTP+JSON".to_string(),
            protocol_version: "1.0".to_string(),
        }],
        capabilities: GroupA2aCapabilities {
            streaming: true,
            extensions: vec![caller_extension(), progress_extension()],
        },
        default_input_modes: vec!["text/plain".to_string()],
        default_output_modes: vec!["text/plain".to_string()],
        skills: vec![GroupA2aSkill {
            id: GROUP_A2A_SKILL_ID.to_string(),
            name: GROUP_A2A_SKILL_ID.to_string(),
            description: CARD_DESCRIPTION.to_string(),
            tags: Vec::new(),
        }],
        documentation_url: None,
    })
}

/// Shared public and Fuse projection. Only Fuse adds its catalog identity and labels.
pub fn documented_group_card(base: &str, id: &str, name: &str, documentation: Option<&str>) -> Result<GroupA2aCard, GroupA2aCardError> {
    let mut card = http_group_card(base, id, name)?;
    card.documentation_url = documentation.map(str::trim).filter(|url| !url.is_empty()).map(str::to_owned);
    Ok(card)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    const BASE: &str = "https://gateway.example.test";

    #[test]
    fn builds_the_single_final_binding_card_from_trusted_facts() {
        let card = http_group_card(BASE, "orders-1_x", "订单协作").expect("card builds");
        assert_eq!(
            card.supported_interfaces,
            vec![GroupA2aInterface {
                url: "https://gateway.example.test/api/v1/collaboration/a2a/groups/orders-1_x"
                    .to_string(),
                protocol_binding: "HTTP+JSON".to_string(),
                protocol_version: "1.0".to_string(),
            }]
        );
        assert_eq!(card.skills.len(), 1);
        assert_eq!(card.skills[0].id, "group.execute");
        assert!(card.capabilities.streaming);
        assert_eq!(card.default_input_modes, vec!["text/plain"]);
        assert_eq!(card.default_output_modes, vec!["text/plain"]);
        raw_lease(&card);
    }

    fn raw_lease(card: &GroupA2aCard) {
        let raw = serde_json::to_value(card).expect("serializable");
        // U required exactly once; P optional exactly once. The declared
        // `uri` is the normative-doc URL, and `$ref` names that
        // extension's OWN parameter Schema `$id` — the two roles are the
        // two distinct constants and never collapse into one string.
        for (uri, schema_id, required) in [
            (GROUP_CALLER_EXTENSION_URI, GROUP_CALLER_SCHEMA_ID, true),
            (CALL_METADATA_EXTENSION_URI, CALL_METADATA_SCHEMA_ID, false),
        ] {
            let matching: Vec<_> = raw.pointer("/capabilities/extensions")
                .and_then(serde_json::Value::as_array).expect("extensions")
                .iter().filter(|extension| extension.get("uri").and_then(serde_json::Value::as_str) == Some(uri)).collect();
            assert_eq!(matching.len(), 1, "{uri} declared exactly once");
            assert_eq!(matching[0].get("required"), Some(&json!(required)), "{uri}");
            assert_eq!(
                matching[0].pointer("/params/metadataSchema/$ref").and_then(serde_json::Value::as_str),
                Some(schema_id), "{uri} references its own parameter Schema $id"
            );
            assert_ne!(uri, schema_id);
        }
        let text = raw.to_string();
        assert!(!text.contains("securitySchemes"), "no security schemes");
        assert!(!text.contains("securityRequirements"), "no security requirements");
        assert!(!text.contains("tenant"), "no tenant declaration");
        assert!(!text.contains("LOCAL"), "no LOCAL projection inheritance");
        assert!(!text.contains("security"), "no interface-level security");
    }

    #[test]
    fn extension_identifiers_match_the_published_assets() {
        for (uri, schema_id, document, schema) in [
            (GROUP_CALLER_EXTENSION_URI, GROUP_CALLER_SCHEMA_ID,
             include_str!("../../../../assets/group-a2a/group-caller.v1.md"),
             include_str!("../../../../assets/group-a2a/group-caller.v1.schema.json")),
            (CALL_METADATA_EXTENSION_URI, CALL_METADATA_SCHEMA_ID,
             include_str!("../../../../assets/group-a2a/call-metadata.v1.md"),
             include_str!("../../../../assets/group-a2a/call-metadata.v1.schema.json")),
        ] {
            let declaration = document.lines().find(|line| line.starts_with("URI")).expect("document URI");
            assert!(declaration.contains(&format!("`{uri}`")), "{uri}");
            let schema: serde_json::Value = serde_json::from_str(schema).expect("parameter schema");
            assert_eq!(schema["$id"].as_str(), Some(schema_id));
        }
    }

    #[test]
    fn blank_display_names_fall_back_to_the_group_id() {
        let card = http_group_card(BASE, "orders", "  ").expect("card builds");
        assert_eq!(card.name, "orders");
        let named = http_group_card(BASE, "orders", "订单协作").expect("card builds");
        assert_eq!(named.name, "订单协作");
    }

    #[test]
    fn accepts_whitelist_boundary_ids_unmodified() {
        for id in ["a", "0", "-", "_", "aZ9_-", &"-".repeat(64)] {
            let card = http_group_card(BASE, id, "name").unwrap_or_else(|error| panic!("{id}: {error}"));
            assert!(card.supported_interfaces[0].url.ends_with(&format!("/groups/{id}")), "{id}");
        }
        // 64 is the maximum; no lossy transcoding of longer or unsafe IDs.
        assert!(http_group_card(BASE, &"-".repeat(65), "name").is_err());
        for id in ["", "a b", "a/b", "a%2Fb", "über", ".", "..", "a.b"] {
            assert!(
                matches!(http_group_card(BASE, id, "name"), Err(GroupA2aCardError::UnsupportedGroupId)),
                "unaddressable id {id:?} must not reach a URL"
            );
        }
    }

    #[test]
    fn only_absolute_http_bases_without_extras_are_accepted() {
        for base in [
            "https://gateway.example.test",
            "http://127.0.0.1:8000",
            "https://gateway.example.test/avernet",
            "https://gateway.example.test/",
        ] {
            assert!(http_group_card(base, "orders", "name").is_ok(), "{base}");
        }
        for base in [
            "",
            "  ",
            "ftp://gateway.example.test",
            "https://user:pass@gateway.example.test",
            "https://gateway.example.test?q=1",
            "https://gateway.example.test#frag",
            "not-a-url",
        ] {
            assert!(
                matches!(http_group_card(base, "orders", "name"), Err(GroupA2aCardError::InvalidPublicBase)),
                "base {base:?} must be rejected"
            );
        }
    }

    #[test]
    fn the_projection_round_trips_with_no_unexpected_fields() {
        let card = http_group_card(BASE, "orders", "name").expect("card builds");
        let raw = serde_json::to_value(&card).expect("serializable");
        let parsed: GroupA2aCard = serde_json::from_value(raw.clone()).expect("round trip");
        assert_eq!(parsed, card);
        assert_eq!(raw.pointer("/documentationUrl"), None);
        let bound = GroupA2aCard { documentation_url: Some("https://docs.example.test/groups-a2a".into()), ..card };
        assert_eq!(
            serde_json::to_value(&bound).expect("serializable").pointer("/documentationUrl"),
            Some(&json!("https://docs.example.test/groups-a2a"))
        );
    }
}
