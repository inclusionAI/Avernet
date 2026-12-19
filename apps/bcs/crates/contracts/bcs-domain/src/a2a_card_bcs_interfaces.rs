//! BCS's own A2A interfaces written into registered AgentCards.
//!
//! Pure policy: no environment, storage or network access. `active` entries are
//! prepended to `supportedInterfaces`; `active` and `previous` URLs are
//! recognized as BCS addresses and stripped before that, so normalizing is
//! idempotent and a Card read back from BCS or BCSFuse round-trips unchanged.
//! Recognition compares only the URL value (after canonicalization), never the
//! binding, tenant or path meaning.
use crate::a2a_management::{validate_interface, ManagementCode, ManagementError, MAX_CARD_BYTES};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::HashSet;

pub const BOT_ID_PLACEHOLDER: &str = "{bot_id}";
pub const MAX_ACTIVE: usize = 8;
pub const MAX_PREVIOUS: usize = 16;
pub const MAX_URL_BYTES: usize = 1024;
const SAMPLE_BOT_ID: &str = "bot-sample";
/// Stands for `{bot_id}` when matching a template; survives canonicalization.
const ADDRESS_SENTINEL: &str = "bcsbotidsentinel0";
const BINDINGS: [&str; 3] = ["JSONRPC", "HTTP+JSON", "GRPC"];

/// One configured BCS interface. `url` may hold `{bot_id}` in its path, encoded
/// as one path segment; `tenant` may hold `{bot_id}`, substituted verbatim.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BcsInterface {
    pub url: String,
    pub protocol_binding: String,
    pub protocol_version: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub tenant: Option<String>,
}

/// Validated `active` and `previous` interfaces.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct BcsInterfacePolicy {
    active: Vec<BcsInterface>,
    previous: Vec<BcsInterface>,
}

impl BcsInterfacePolicy {
    /// Neither adds nor strips anything.
    pub fn disabled() -> Self {
        Self::default()
    }

    pub fn new(active: Vec<BcsInterface>, previous: Vec<BcsInterface>) -> Result<Self, String> {
        if active.len() > MAX_ACTIVE {
            return Err(format!("active: at most {MAX_ACTIVE} entries"));
        }
        if previous.len() > MAX_PREVIOUS {
            return Err(format!("previous: at most {MAX_PREVIOUS} entries"));
        }
        let mut pairs = HashSet::new();
        let mut active_urls = HashSet::new();
        for (index, entry) in active.iter().enumerate() {
            let url = validate_entry(entry, &format!("active[{index}]"))?;
            if !pairs.insert((url.clone(), entry.protocol_binding.clone())) {
                return Err(format!("active[{index}]: duplicate url and protocol_binding"));
            }
            active_urls.insert(url);
        }
        for (index, entry) in previous.iter().enumerate() {
            let url = validate_entry(entry, &format!("previous[{index}]"))?;
            if active_urls.contains(&url) {
                return Err(format!("previous[{index}].url: also listed in active"));
            }
            if !pairs.insert((url, entry.protocol_binding.clone())) {
                return Err(format!("previous[{index}]: duplicate url and protocol_binding"));
            }
        }
        Ok(Self { active, previous })
    }

    pub fn is_disabled(&self) -> bool {
        self.active.is_empty() && self.previous.is_empty()
    }

    pub fn active(&self) -> &[BcsInterface] {
        &self.active
    }

    pub fn previous(&self) -> &[BcsInterface] {
        &self.previous
    }

    /// Whether `url` equals, after canonicalization, the expanded URL of an
    /// `active` or `previous` entry for this Bot. Unparseable URLs are not BCS's.
    pub fn is_bcs_url(&self, bot_id: &str, url: &str) -> bool {
        canonical_url(url).is_some_and(|url| self.bcs_urls(bot_id).contains(&url))
    }

    /// Whether `url` is a BCS address of any Bot: it matches an `active` or
    /// `previous` template with `{bot_id}` standing for one non-empty path
    /// segment. Admission uses this before a `bot_uuid` exists, so a Card is
    /// never admitted on the strength of a BCS address alone.
    pub fn is_bcs_address(&self, url: &str) -> bool {
        let Some(url) = canonical_url(url) else { return false };
        self.active.iter().chain(&self.previous).any(|entry| {
            let Some(template) = canonical_url(&expand_url(&entry.url, ADDRESS_SENTINEL)) else { return false };
            match template.split_once(ADDRESS_SENTINEL) {
                None => template == url,
                Some((prefix, suffix)) => url.len() > prefix.len() + suffix.len()
                    && url.starts_with(prefix) && url.ends_with(suffix)
                    && !url[prefix.len()..url.len() - suffix.len()].contains(['/', '?', '#']),
            }
        })
    }

    /// Strip recognized BCS interfaces, then prepend `active` in configured
    /// order. Other Card fields are untouched.
    pub fn normalize(&self, bot_id: &str, card: &Value) -> Result<Value, ManagementError> {
        if self.is_disabled() {
            return Ok(card.clone());
        }
        const FIELD: &str = "agent_card.supportedInterfaces";
        let interfaces = card
            .get("supportedInterfaces")
            .and_then(Value::as_array)
            .ok_or_else(|| ManagementError::new(ManagementCode::InvalidCard, FIELD, "NONEMPTY_ARRAY_REQUIRED"))?;
        let bcs = self.bcs_urls(bot_id);
        let business: Vec<Value> = interfaces
            .iter()
            .filter(|interface| {
                !interface
                    .get("url")
                    .and_then(Value::as_str)
                    .and_then(canonical_url)
                    .is_some_and(|url| bcs.contains(&url))
            })
            .cloned()
            .collect();
        if business.is_empty() && (!self.active.is_empty() || interfaces.len() > business.len()) {
            return Err(ManagementError::new(ManagementCode::InvalidCard, FIELD, "BUSINESS_INTERFACE_REQUIRED"));
        }
        let mut list: Vec<Value> = self.active.iter().map(|entry| interface_json(entry, bot_id)).collect();
        list.extend(business);
        let mut card = card.clone();
        if let Some(object) = card.as_object_mut() {
            object.insert("supportedInterfaces".into(), Value::Array(list));
        }
        // The stored Card must pass the same size limit as a submitted one, so
        // it can always be read back and submitted unchanged.
        if serde_json::to_vec(&card).map_or(true, |bytes| bytes.len() > MAX_CARD_BYTES) {
            return Err(ManagementError::new(ManagementCode::CardTooLarge, "agent_card", "SIZE_LIMIT_EXCEEDED"));
        }
        Ok(card)
    }

    fn bcs_urls(&self, bot_id: &str) -> HashSet<String> {
        self.active
            .iter()
            .chain(&self.previous)
            .filter_map(|entry| canonical_url(&expand_url(&entry.url, bot_id)))
            .collect()
    }
}

/// The A2A JSON for one entry, as it is written into the Card.
pub fn interface_json(entry: &BcsInterface, bot_id: &str) -> Value {
    let mut value = json!({
        "url": expand_url(&entry.url, bot_id),
        "protocolBinding": entry.protocol_binding,
        "protocolVersion": entry.protocol_version,
    });
    if let Some(tenant) = &entry.tenant {
        value["tenant"] = Value::String(tenant.replace(BOT_ID_PLACEHOLDER, bot_id));
    }
    value
}

/// Substitute `{bot_id}` encoded as one path segment: only ASCII letters,
/// digits and `-_~` stay literal, so `.` and `/` cannot change the path.
pub fn expand_url(template: &str, bot_id: &str) -> String {
    template.replace(BOT_ID_PLACEHOLDER, &path_segment(bot_id))
}

fn path_segment(id: &str) -> String {
    const HEX: &[u8; 16] = b"0123456789ABCDEF";
    let mut encoded = String::new();
    for byte in id.bytes() {
        if byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_' | b'~') {
            encoded.push(char::from(byte));
        } else {
            encoded.push('%');
            encoded.push(char::from(HEX[(byte >> 4) as usize]));
            encoded.push(char::from(HEX[(byte & 15) as usize]));
        }
    }
    encoded
}

/// Lowercase scheme and host, drop the default port and a trailing path `/`,
/// and uppercase percent-escapes. `None` when the URL cannot be parsed.
pub fn canonical_url(raw: &str) -> Option<String> {
    let mut url = url::Url::parse(raw.trim()).ok()?;
    let path = url.path().trim_end_matches('/').to_owned();
    url.set_path(&path);
    let mut text = url.as_str();
    if url.path() == "/" && url.query().is_none() && url.fragment().is_none() {
        text = text.strip_suffix('/').unwrap_or(text);
    }
    let bytes = text.as_bytes();
    let mut out = String::with_capacity(text.len());
    let mut index = 0;
    while index < bytes.len() {
        if bytes[index] == b'%' && index + 2 < bytes.len() && bytes[index + 1].is_ascii_hexdigit() && bytes[index + 2].is_ascii_hexdigit() {
            out.push('%');
            out.push(char::from(bytes[index + 1].to_ascii_uppercase()));
            out.push(char::from(bytes[index + 2].to_ascii_uppercase()));
            index += 3;
        } else {
            let ch = text[index..].chars().next()?;
            out.push(ch);
            index += ch.len_utf8();
        }
    }
    Some(out)
}

fn placeholders_ok(value: &str, field: &str, allow: bool) -> Result<(), String> {
    let count = value.matches(BOT_ID_PLACEHOLDER).count();
    if count > usize::from(allow) {
        return Err(format!("{field}: {{bot_id}} may appear at most once"));
    }
    let rest = value.replace(BOT_ID_PLACEHOLDER, "");
    if rest.contains('{') || rest.contains('}') {
        return Err(format!("{field}: only the {{bot_id}} placeholder is supported"));
    }
    Ok(())
}

/// Generated Cards require exactly one Bot ID occupying a complete path segment.
/// Reject templates whose URL parsing could discard the ID (e.g. `/../`).
pub fn valid_agent_runtime_template(raw: &str) -> bool {
    if raw.len() > MAX_URL_BYTES || placeholders_ok(raw, "bcn_url", true).is_err() {
        return false;
    }
    let sample = expand_url(raw, SAMPLE_BOT_ID);
    let Ok(url) = url::Url::parse(&sample) else { return false };
    if !matches!(url.scheme(), "http" | "https") || url.host_str().is_none() {
        return false;
    }
    let origin = url.origin().ascii_serialization();
    let Some(path) = raw.strip_prefix(&origin) else { return false };
    path.starts_with('/') && path.split('/').any(|part| part == BOT_ID_PLACEHOLDER)
        && url.query().is_none() && url.fragment().is_none()
        && url.path() == expand_url(path, SAMPLE_BOT_ID)
}

/// Validate one entry; returns its canonical URL expanded for a sample Bot.
fn validate_entry(entry: &BcsInterface, field: &str) -> Result<String, String> {
    let url_field = format!("{field}.url");
    if entry.url.trim().is_empty() || entry.url.len() > MAX_URL_BYTES {
        return Err(format!("{url_field}: required, at most {MAX_URL_BYTES} bytes"));
    }
    placeholders_ok(&entry.url, &url_field, true)?;
    let sample = expand_url(&entry.url, SAMPLE_BOT_ID);
    let parsed = url::Url::parse(&sample).map_err(|_| format!("{url_field}: absolute URL required"))?;
    if parsed.host_str().is_none() || !parsed.username().is_empty() || parsed.password().is_some() {
        return Err(format!("{url_field}: host required, user information not allowed"));
    }
    if parsed.query().is_some() || parsed.fragment().is_some() {
        return Err(format!("{url_field}: query and fragment are not allowed"));
    }
    if let Some(at) = entry.url.find(BOT_ID_PLACEHOLDER) {
        let authority_end = entry.url.find("://").map(|start| start + 3)
            .and_then(|start| entry.url[start..].find('/').map(|slash| start + slash));
        if authority_end.is_none_or(|end| at < end) {
            return Err(format!("{url_field}: {{bot_id}} is only allowed in the path"));
        }
    }
    if !BINDINGS.contains(&entry.protocol_binding.as_str()) {
        return Err(format!("{field}.protocol_binding: one of JSONRPC, HTTP+JSON, GRPC"));
    }
    if entry.protocol_version != "1.0" {
        return Err(format!("{field}.protocol_version: must be 1.0"));
    }
    if let Some(tenant) = &entry.tenant {
        placeholders_ok(tenant, &format!("{field}.tenant"), true)?;
    }
    validate_interface(&interface_json(entry, SAMPLE_BOT_ID), field)
        .map_err(|error| format!("{}: {}", error.field, error.reason))?;
    canonical_url(&sample).ok_or_else(|| format!("{url_field}: absolute URL required"))
}

#[cfg(test)]
#[path = "a2a_card_bcs_interfaces_tests.rs"]
mod tests;
