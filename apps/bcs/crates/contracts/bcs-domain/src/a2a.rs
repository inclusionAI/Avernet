//! Protocol, binding and update mode are independent delivery dimensions.
use serde::{Deserialize, Serialize};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum A2aBinding { HttpJson, JsonRpc, Grpc, Custom }

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum A2aUpdateMode { Stream, Poll }

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ConnectorAuthMode {
    #[default]
    AgentCard,
    ProviderDownlink,
}

#[derive(Clone, Debug)]
pub struct ConnectorA2aPolicy {
    pub auth_mode: ConnectorAuthMode,
    pub gateway_url: url::Url,
    pub gateway_listen: std::net::SocketAddr,
}

impl ConnectorA2aPolicy {
    pub fn allows_http(&self, raw: &str) -> bool {
        let Ok(target) = url::Url::parse(raw) else { return false; };
        let Some(host) = target.host_str() else { return false; };
        let host = host.trim_end_matches('.');
        let listener_port = target.port_or_known_default() == Some(self.gateway_listen.port());
        if self.gateway_url.host_str().is_some_and(|own| own.trim_end_matches('.') == host)
            && (listener_port || target.port() == self.gateway_url.port()
                || target.port_or_known_default() == self.gateway_url.port_or_known_default())
        {
            return false;
        }
        if !listener_port {
            return true;
        }
        let ip = match target.host() {
            Some(url::Host::Ipv4(ip)) => std::net::IpAddr::V4(ip),
            Some(url::Host::Ipv6(ip)) => std::net::IpAddr::V6(ip).to_canonical(),
            _ => return host != "localhost",
        };
        !ip.is_loopback() && !ip.is_unspecified() && ip != self.gateway_listen.ip().to_canonical()
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum ChatRoute {
    Legacy,
    Gateway { url: String },
    FrozenGateway(FrozenGateway),
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct FrozenGateway {
    pub interface: A2aInterface,
    pub card_revision: u64,
    pub extensions: Vec<String>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(default, deny_unknown_fields)]
pub struct ChatGatewayConfig {
    pub base_url: String,
    pub token_secret: String,
}

impl ChatGatewayConfig {
    pub fn validate(&self) -> Result<(), &'static str> {
        let origin = url::Url::parse(&self.base_url).map_err(|_| "invalid chat gateway URL")?;
        if origin.scheme() != "https" || origin.host_str().is_none()
            || self.base_url.trim_end_matches('/') != origin.origin().ascii_serialization()
            || self.token_secret.trim().is_empty()
        {
            return Err("chat gateway requires an HTTPS origin and a secret reference");
        }
        Ok(())
    }

    pub fn endpoint(&self, bot_id: &str) -> String {
        let path = crate::a2a_card_bcs_interfaces::expand_url("/a2a/agents/{bot_id}", bot_id);
        format!("{}{path}", self.base_url.trim_end_matches('/'))
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct A2aInterface {
    pub url: String,
    pub tenant: Option<String>,
    pub protocol_version: String,
    pub binding: A2aBinding,
    pub update_mode: A2aUpdateMode,
}

/// Complete declaration passed to the outbound adapter for negotiation. Core
/// projects Card data without interpreting extension-specific parameters.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct A2aExtensionDeclaration {
    pub uri: String,
    #[serde(default)]
    pub required: Option<bool>,
    #[serde(default)]
    pub params: serde_json::Value,
}


/// Select from an already validated Card using current deployment policy.
/// No SDK, networking or credentials enter this domain policy; callers validate
/// a newly supplied Card at the boundary before persisting it.
pub fn select_a2a_interface(
    card:&serde_json::Value, allow:impl Fn(A2aBinding,&str)->bool,
)->Result<A2aInterface,&'static str> {
    let interfaces=card.get("supportedInterfaces").and_then(serde_json::Value::as_array).ok_or("missing supportedInterfaces")?;
    for interface in interfaces {
        if interface.get("protocolVersion").and_then(serde_json::Value::as_str)!=Some("1.0") {continue;}
        let binding=match interface.get("protocolBinding").and_then(serde_json::Value::as_str) {
            Some("HTTP+JSON")=>A2aBinding::HttpJson,Some("JSONRPC")=>A2aBinding::JsonRpc,Some("GRPC")=>A2aBinding::Grpc,Some("CUSTOM")=>A2aBinding::Custom,_=>continue,
        };
        let url=interface.get("url").and_then(serde_json::Value::as_str).filter(|url|!url.trim().is_empty()).ok_or("missing interface URL")?;
        if allow(binding,url) {
            let tenant=match interface.get("tenant") {None|Some(serde_json::Value::Null)=>None,
                Some(serde_json::Value::String(v))=>Some(v.clone()),_=>return Err("invalid tenant")};
            return Ok(A2aInterface {url:url.into(),tenant,protocol_version:"1.0".into(),binding,update_mode:if card.pointer("/capabilities/streaming").and_then(serde_json::Value::as_bool)==Some(true) {A2aUpdateMode::Stream} else {A2aUpdateMode::Poll}});
        }
    }
    Err("no supported A2A interface")
}

/// Shared lexical policy used both at Card admission and route derivation.
/// HTTP and HTTPS are supported; network policy and DNS pinning remain the
/// outbound adapter's responsibility on every attempt.
pub fn http_interface_address_allowed(raw:&str)->bool {
    let Ok(url)=url::Url::parse(raw) else {return false;};
    if raw!=raw.trim() || !url.username().is_empty() || url.password().is_some() || url.fragment().is_some() {return false;}
    url.host_str().is_some() && matches!(url.scheme(), "http" | "https")
}
