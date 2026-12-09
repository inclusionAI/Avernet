use anyhow::{Result, ensure};
use axum::{
    body::{Body, Bytes},
    http::{HeaderMap, HeaderName, HeaderValue, Method, Uri, header},
    response::Response,
};
use sha2::{Digest, Sha256};
use std::{collections::BTreeMap, time::Duration};
use subtle::ConstantTimeEq;
use url::Url;

/// Configuration for the authenticated single hop between Gateway instances.
pub struct ForwardingConfig {
    from: HeaderName,
    auth: HeaderName,
    token: HeaderValue,
    digest: [u8; 32],
    trace_names: Vec<HeaderName>,
    trace_prefixes: Vec<String>,
}

impl ForwardingConfig {
    pub fn new(from: HeaderName, auth: HeaderName, token: &str) -> Result<Self> {
        ensure!(
            from != auth,
            "forwarding origin and authentication headers must differ"
        );
        ensure!(
            (16..=512).contains(&token.len()),
            "invalid Cell forwarding secret length"
        );
        let mut header = HeaderValue::from_str(token)
            .map_err(|_| anyhow::anyhow!("invalid Cell forwarding secret"))?;
        header.set_sensitive(true);
        Ok(Self {
            from,
            auth,
            token: header,
            digest: Sha256::digest(token.as_bytes()).into(),
            trace_names: Vec::new(),
            trace_prefixes: Vec::new(),
        })
    }

    pub fn with_trace_header(mut self, name: HeaderName) -> Self {
        self.trace_names.push(name);
        self
    }

    pub fn with_trace_prefix(mut self, prefix: impl Into<String>) -> Self {
        let prefix = prefix.into();
        if !prefix.is_empty() {
            self.trace_prefixes.push(prefix);
        }
        self
    }
}

/// Each remote endpoint must identify a configured HTTP(S) origin. All paths
/// and query strings come from the original request, not the map.
pub fn validate_forward_origins(origins: &BTreeMap<String, Url>) -> Result<()> {
    for origin in origins.values() {
        ensure!(
            matches!(origin.scheme(), "http" | "https")
                && origin.has_host()
                && origin.username().is_empty()
                && origin.password().is_none()
                && origin.path() == "/"
                && origin.query().is_none()
                && origin.fragment().is_none(),
            "Cell Gateway destination must be an HTTP origin"
        );
    }
    Ok(())
}

pub(crate) struct Forwarder {
    client: reqwest::Client,
    streaming_client: reqwest::Client,
    config: ForwardingConfig,
}

impl Forwarder {
    pub(crate) fn new(config: ForwardingConfig) -> Result<Self> {
        let client = || {
            reqwest::Client::builder()
                .no_proxy()
                .redirect(reqwest::redirect::Policy::none())
                .no_gzip()
                .no_brotli()
                .no_deflate()
                .no_zstd()
                .connect_timeout(Duration::from_secs(3))
        };
        Ok(Self {
            client: client().build()?,
            streaming_client: client().read_timeout(Duration::from_secs(45)).build()?,
            config,
        })
    }

    pub(crate) fn incoming_zone(
        &self,
        headers: &mut HeaderMap,
        local: &str,
        remotes: &BTreeMap<String, Url>,
    ) -> Result<bool, ()> {
        let origin = headers.remove(&self.config.from);
        let Some(token) = headers.remove(&self.config.auth) else {
            return Ok(false);
        };
        let supplied: [u8; 32] = Sha256::digest(token.as_bytes()).into();
        if !bool::from(supplied.ct_eq(&self.config.digest)) {
            return Ok(false);
        }
        let origin = origin
            .as_ref()
            .and_then(|value| value.to_str().ok())
            .ok_or(())?;
        if origin == local || !remotes.contains_key(origin) {
            return Err(());
        }
        Ok(true)
    }

    #[allow(clippy::too_many_arguments)]
    pub(crate) async fn forward(
        &self,
        origin: &Url,
        zone: &str,
        method: Method,
        uri: &Uri,
        headers: &HeaderMap,
        body: Bytes,
        streaming: bool,
        trusted_origin: Option<(HeaderName, HeaderValue)>,
    ) -> Result<Response> {
        let mut url = origin.clone();
        url.set_path(uri.path());
        url.set_query(uri.query());

        let mut headers = self.request_headers(headers);
        if let Some((name, value)) = trusted_origin {
            headers.insert(name, value);
        }
        headers.insert(self.config.from.clone(), HeaderValue::from_str(zone)?);
        headers.insert(self.config.auth.clone(), self.config.token.clone());
        headers.insert(
            header::ACCEPT_ENCODING,
            HeaderValue::from_static("identity"),
        );
        let client = if streaming {
            &self.streaming_client
        } else {
            &self.client
        };
        let mut request = client.request(method, url).headers(headers).body(body);
        if !streaming {
            // Include the remote admission wait and ordinary blocking RPC.
            request = request.timeout(Duration::from_secs(75));
        }
        let upstream = request.send().await?;
        let status = upstream.status();
        let headers = self.response_headers(upstream.headers());
        let mut response = Response::new(Body::from_stream(upstream.bytes_stream()));
        *response.status_mut() = status;
        *response.headers_mut() = headers;
        Ok(response)
    }

    fn request_headers(&self, headers: &HeaderMap) -> HeaderMap {
        let blocked = connection_names(headers);
        headers
            .iter()
            .filter(|(name, _)| {
                !blocked.contains(name)
                    && (matches!(
                        name.as_str(),
                        "accept"
                            | "authorization"
                            | "content-type"
                            | "content-encoding"
                            | "cookie"
                            | "a2a-version"
                            | "last-event-id"
                            | "traceparent"
                            | "tracestate"
                    ) || self.config.trace_names.contains(name)
                        || self
                            .config
                            .trace_prefixes
                            .iter()
                            .any(|prefix| name.as_str().starts_with(prefix)))
            })
            .map(|(name, value)| (name.clone(), value.clone()))
            .collect()
    }

    fn response_headers(&self, headers: &HeaderMap) -> HeaderMap {
        let blocked = connection_names(headers);
        headers
            .iter()
            .filter(|(name, _)| {
                !blocked.contains(name)
                    && *name != self.config.from
                    && *name != self.config.auth
                    && !matches!(
                        name.as_str(),
                        "connection"
                            | "keep-alive"
                            | "proxy-authenticate"
                            | "proxy-authorization"
                            | "te"
                            | "trailer"
                            | "transfer-encoding"
                            | "upgrade"
                    )
            })
            .map(|(name, value)| (name.clone(), value.clone()))
            .collect()
    }
}

fn connection_names(headers: &HeaderMap) -> Vec<HeaderName> {
    headers
        .get_all(header::CONNECTION)
        .iter()
        .filter_map(|value| value.to_str().ok())
        .flat_map(|value| value.split(','))
        .filter_map(|name| HeaderName::from_bytes(name.trim().as_bytes()).ok())
        .collect()
}
