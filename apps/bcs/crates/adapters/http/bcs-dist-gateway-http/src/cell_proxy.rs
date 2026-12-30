//! The authenticated single hop between Gateway instances, and the public
//! helper other inbound adapters use to forward an A2A JSON-RPC request to the
//! HTTP Gateway of the zone that owns its Cell.

use anyhow::{Context, Result, ensure};
use axum::{
    body::{Body, Bytes},
    http::{HeaderMap, HeaderName, HeaderValue, Method, StatusCode, Uri, header},
    response::Response,
};
use bcs_cell_runtime::{CellDispatcher, Hop, RemoteCell};
use futures::{StreamExt, stream::BoxStream};
use sha2::{Digest, Sha256};
use std::{collections::BTreeSet, sync::Arc, time::Duration};
use subtle::ConstantTimeEq;
use url::Url;

use crate::sse::{SseEvent, sse_events};
use crate::{GatewayEvent, GatewayObserver};

fn observe_error(observer: &GatewayObserver, error: &reqwest::Error) {
    observer.emit(GatewayEvent::ForwardError { timeout: error.is_timeout() });
}

/// Configuration for the authenticated single hop between Gateway instances.
///
/// Every zone's Gateways share one secret. A forwarding Gateway sends its own
/// zone name in the `from` header and the secret in the `auth` header; the
/// receiving Gateway accepts the request as [`Hop::Peer`] only if the secret
/// matches and `from` names one of its remote zones. Both headers are removed
/// from every inbound request, so a client can neither pass them on nor read
/// them.
pub struct ForwardingConfig {
    /// Header carrying the sending zone's name, e.g. `x-cell-from: cell-a`.
    from: HeaderName,
    /// Header carrying the shared secret.
    auth: HeaderName,
    /// The shared secret, marked sensitive so it is never logged.
    token: HeaderValue,
    /// SHA-256 of the secret, compared in constant time with the digest of a
    /// supplied one.
    digest: [u8; 32],
    /// Extra request headers copied onto forwarded requests, by exact name.
    trace_names: Vec<HeaderName>,
    /// Extra request headers copied onto forwarded requests, by name prefix.
    trace_prefixes: Vec<String>,
}

impl ForwardingConfig {
    /// `from` and `auth` are the header names (they must differ); `token` is
    /// the shared secret, 16 to 512 bytes of valid header text.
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

    /// Also copies the request header `name` onto forwarded requests.
    pub fn with_trace_header(mut self, name: HeaderName) -> Self {
        self.trace_names.push(name);
        self
    }

    /// Also copies every request header whose name starts with `prefix`
    /// onto forwarded requests. An empty prefix is ignored.
    pub fn with_trace_prefix(mut self, prefix: impl Into<String>) -> Self {
        let prefix = prefix.into();
        if !prefix.is_empty() {
            self.trace_prefixes.push(prefix);
        }
        self
    }
}

struct Forwarder {
    /// For unary calls: 75 s per request.
    client: reqwest::Client,
    /// For streaming calls: no total limit, 45 s at most between chunks.
    streaming_client: reqwest::Client,
    config: ForwardingConfig,
}

/// One A2A JSON-RPC call to forward to the zone that owns its Cell.
#[derive(Debug, Clone)]
pub struct ForwardA2a {
    /// Direct-agent target: the request goes to `/a2a/agents/{agent}`.
    pub agent: String,
    /// The A2A JSON-RPC request envelope.
    pub body: Bytes,
    /// `true` for `SendStreamingMessage` and `SubscribeToTask`.
    pub streaming: bool,
    /// Caller headers. Only the forwarding allow-list passes: `accept`,
    /// `authorization`, `content-type`, `content-encoding`, `cookie`,
    /// `a2a-version`, `a2a-extensions`, `last-event-id`, `traceparent`, `tracestate` and the
    /// configured trace headers. `content-type` defaults to JSON.
    pub headers: HeaderMap,
    /// Trusted home-cell metadata to relay for a new session, if any.
    pub relay: Option<(HeaderName, HeaderValue)>,
}

/// The remote Gateway's answer.
pub enum ForwardedA2a {
    /// A complete response: a JSON-RPC result or error, or an HTTP error.
    Json { status: StatusCode, headers: HeaderMap, body: Bytes },
    /// A Server-Sent Events stream, parsed as it arrives.
    Events {
        status: StatusCode,
        headers: HeaderMap,
        events: BoxStream<'static, Result<SseEvent>>,
    },
}

/// Forwards requests over the authenticated hop between Gateways. Cheap to
/// clone; share one between the HTTP router and other inbound adapters so they
/// share connections.
#[derive(Clone)]
pub struct CellForwarder {
    inner: Arc<Forwarder>,
    /// This Gateway's zone, sent in the `from` header.
    zone: String,
    /// The zones a peer request may come from: the dispatcher's remote zones.
    remotes: Arc<BTreeSet<String>>,
}

impl CellForwarder {
    /// The hop of this dispatcher's zone to its configured remote zones.
    /// Requests use no proxy, follow no redirect and are never decompressed;
    /// connecting times out after 3 s.
    pub fn new(config: ForwardingConfig, dispatcher: &CellDispatcher) -> Result<Self> {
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
            inner: Arc::new(Forwarder {
                client: client().build()?,
                streaming_client: client().read_timeout(Duration::from_secs(45)).build()?,
                config,
            }),
            zone: dispatcher.local_zone().to_owned(),
            remotes: Arc::new(dispatcher.remote_origins().keys().cloned().collect()),
        })
    }

    /// Removes the hop's headers from an inbound request. A request with the
    /// peer credential must name a configured remote zone other than this one.
    pub(crate) fn incoming_zone(&self, headers: &mut HeaderMap) -> Result<Hop, ()> {
        let config = &self.inner.config;
        let origin = headers.remove(&config.from);
        let Some(token) = headers.remove(&config.auth) else {
            return Ok(Hop::Client);
        };
        let supplied: [u8; 32] = Sha256::digest(token.as_bytes()).into();
        if !bool::from(supplied.ct_eq(&config.digest)) {
            return Ok(Hop::Client);
        }
        let origin = origin
            .as_ref()
            .and_then(|value| value.to_str().ok())
            .ok_or(())?;
        if origin == self.zone || !self.remotes.contains(origin) {
            return Err(());
        }
        Ok(Hop::Peer)
    }

    /// Forwards an HTTP request with its own method, path and query.
    #[allow(clippy::too_many_arguments)]
    pub(crate) async fn forward_http(
        &self,
        remote: &RemoteCell,
        method: Method,
        uri: &Uri,
        headers: &HeaderMap,
        body: Bytes,
        streaming: bool,
        relay: Option<(HeaderName, HeaderValue)>,
        observer: GatewayObserver,
    ) -> Result<Response> {
        let mut url = remote.origin.clone();
        url.set_path(uri.path());
        url.set_query(uri.query());
        let upstream = self.send(url, method, headers, body, streaming, relay, &observer).await?;
        let status = upstream.status();
        let headers = self.inner.response_headers(upstream.headers());
        let chunks = upstream.bytes_stream().map(move |chunk| {
            chunk.inspect_err(|error| observe_error(&observer, error))
        });
        let mut response = Response::new(Body::from_stream(chunks));
        *response.status_mut() = status;
        *response.headers_mut() = headers;
        Ok(response)
    }

    /// Forwards an A2A JSON-RPC request to the HTTP Gateway of `remote`, for
    /// an inbound adapter that is not HTTP. The remote Gateway sees one
    /// authenticated peer hop and never forwards it again.
    pub async fn forward_a2a(&self, remote: &RemoteCell, call: ForwardA2a) -> Result<ForwardedA2a> {
        self.forward_a2a_observed(remote, call, GatewayObserver::default()).await
    }

    pub async fn forward_a2a_observed(
        &self,
        remote: &RemoteCell,
        call: ForwardA2a,
        observer: GatewayObserver,
    ) -> Result<ForwardedA2a> {
        ensure!(
            !call.agent.is_empty() && !call.agent.contains('/'),
            "invalid direct-agent target"
        );
        let mut url = remote.origin.clone();
        url.path_segments_mut()
            .map_err(|()| anyhow::anyhow!("Cell Gateway destination must be an HTTP origin"))?
            .clear()
            .extend(["a2a", "agents", call.agent.as_str()]);
        url.set_query(None);
        let mut headers = call.headers;
        headers
            .entry(header::CONTENT_TYPE)
            .or_insert(HeaderValue::from_static("application/json"));
        let upstream = self
            .send(url, Method::POST, &headers, call.body, call.streaming, call.relay, &observer)
            .await?;
        let status = upstream.status();
        let headers = self.inner.response_headers(upstream.headers());
        let event_stream = headers
            .get(header::CONTENT_TYPE)
            .and_then(|value| value.to_str().ok())
            .is_some_and(|value| value.starts_with("text/event-stream"));
        if event_stream {
            let chunks = upstream.bytes_stream().map(move |chunk| {
                chunk.inspect_err(|error| observe_error(&observer, error)).context("forwarded stream failed")
            });
            return Ok(ForwardedA2a::Events { status, headers, events: sse_events(chunks) });
        }
        let body = upstream.bytes().await
            .inspect_err(|error| observe_error(&observer, error))
            .context("forwarded response failed")?;
        Ok(ForwardedA2a::Json { status, headers, body })
    }

    #[allow(clippy::too_many_arguments)]
    async fn send(
        &self,
        url: Url,
        method: Method,
        headers: &HeaderMap,
        body: Bytes,
        streaming: bool,
        relay: Option<(HeaderName, HeaderValue)>,
        observer: &GatewayObserver,
    ) -> Result<reqwest::Response> {
        let forwarder = &self.inner;
        let mut headers = forwarder.request_headers(headers);
        if let Some((name, value)) = relay {
            headers.insert(name, value);
        }
        headers.insert(forwarder.config.from.clone(), HeaderValue::from_str(&self.zone)?);
        headers.insert(forwarder.config.auth.clone(), forwarder.config.token.clone());
        headers.insert(
            header::ACCEPT_ENCODING,
            HeaderValue::from_static("identity"),
        );
        let client = if streaming {
            &forwarder.streaming_client
        } else {
            &forwarder.client
        };
        let mut request = client.request(method, url).headers(headers).body(body);
        if !streaming {
            // Include the remote admission wait and ordinary blocking RPC.
            request = request.timeout(Duration::from_secs(75));
        }
        observer.emit(GatewayEvent::ForwardStarted);
        let response = request.send().await.inspect_err(|error| observe_error(observer, error))?;
        observer.emit(GatewayEvent::ForwardHeaders(response.status()));
        Ok(response)
    }
}

impl Forwarder {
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
                            | "a2a-extensions"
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
