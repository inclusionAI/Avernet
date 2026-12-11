//! Host-supplied HTTP binding for a resolved Connector target. The host owns the
//! protocol codec. BCS supplies the checked connection, credentials and call digest.
use std::sync::{Arc, Mutex, MutexGuard, atomic::AtomicUsize};

use a2a::A2AError;
use bcs_a2a_binding_api::{Client, Events};
use bcs_network_tracing::ClientWithDefaults;
use bcs_service_api::types::a2a_bot::{A2aBinding, A2aInterface};
use futures::{StreamExt, stream};

use crate::digest::{DigestGuard, DigestStart, InvokeType, Protocol, rest_canonical_path};

pub type HttpBindingFactory = fn(HttpTarget) -> Result<Arc<dyn Client>, String>;

pub struct HttpTarget {
    interface: A2aInterface,
    url: reqwest::Url,
    transport: ClientWithDefaults<reqwest::Client>,
}

impl HttpTarget {
    pub(super) fn new(
        interface: A2aInterface,
        transport: ClientWithDefaults<reqwest::Client>,
    ) -> Result<Self, String> {
        let url = reqwest::Url::parse(&interface.url).map_err(|_| "address_rejected")?;
        Ok(Self {
            interface,
            url,
            transport,
        })
    }

    pub fn interface(&self) -> &A2aInterface {
        &self.interface
    }
    pub fn url(&self) -> &reqwest::Url {
        &self.url
    }

    pub fn begin(&self, method: HttpOperation) -> HttpCall {
        use HttpOperation::*;
        let (name, suffix, invocation) = match method {
            SendMessage => ("SendMessage", "/message:send", InvokeType::Sync),
            SendStreamingMessage => (
                "SendStreamingMessage",
                "/message:stream",
                InvokeType::Stream,
            ),
            GetTask => ("GetTask", "/tasks/{id}", InvokeType::Sync),
            CancelTask => ("CancelTask", "/tasks/{id}:cancel", InvokeType::Sync),
            SubscribeToTask => (
                "SubscribeToTask",
                "/tasks/{id}:subscribe",
                InvokeType::Stream,
            ),
        };
        let rest = self.interface.binding == A2aBinding::HttpJson;
        let url = &self.interface.url;
        let digest = DigestGuard::start(DigestStart {
            protocol: if rest {
                Protocol::HttpJson
            } else {
                Protocol::JsonRpc
            },
            invoke_type: invocation,
            method: name,
            url,
            canonical_path: rest.then(|| rest_canonical_path(url, suffix)),
            tenant: self.interface.tenant.as_deref(),
            context: &Default::default(),
        });
        HttpCall {
            url: self.url.clone(),
            transport: self.transport.clone(),
            digest: Mutex::new(digest),
        }
    }
}

#[derive(Clone, Copy)]
pub enum HttpOperation {
    SendMessage,
    SendStreamingMessage,
    GetTask,
    CancelTask,
    SubscribeToTask,
}

/// One exchange. The SDK's executor records the network observation and its
/// protocol client finishes the same digest on a unary reply, stream end or drop.
pub struct HttpCall {
    url: reqwest::Url,
    transport: ClientWithDefaults<reqwest::Client>,
    digest: Mutex<DigestGuard>,
}

impl HttpCall {
    fn digest(&self) -> MutexGuard<'_, DigestGuard> {
        self.digest.lock().unwrap_or_else(|p| p.into_inner())
    }

    /// Execute the binding's same-origin request using the pre-checked transport.
    pub async fn execute(&self, request: reqwest::Request) -> Result<reqwest::Response, A2AError> {
        if request.url().origin() != self.url.origin()
            || !bcs_service_api::types::a2a_bot::http_interface_address_allowed(
                request.url().as_str(),
            )
        {
            return Err(not_connected());
        }
        self.digest().record_request(&request);
        let (response, correlation) = self
            .transport
            .execute_traced_with_correlation(request)
            .await;
        crate::http_client::observe_response(
            &mut self.digest(),
            response,
            correlation,
            "A2A HTTP exchange interrupted",
        )
    }

    pub fn response_bytes(&self) -> Arc<AtomicUsize> {
        self.digest().resp_bytes_counter()
    }

    pub fn finish<T>(&self, result: Result<T, A2AError>) -> Result<T, A2AError> {
        self.digest().observe(result)
    }

    pub fn stream(self: Arc<Self>, events: Events) -> Events {
        stream::try_unfold((self, events), |(call, mut events)| async move {
            match events.next().await {
                Some(Ok(event)) => {
                    call.digest().inc_stream_events();
                    Ok(Some((event, (call, events))))
                }
                Some(Err(error)) => call.finish(Err(error)),
                None => {
                    call.digest().finish_ok();
                    Ok(None)
                }
            }
        })
        .boxed()
    }
}

/// Keep transport evidence in the form the distributed send classifier consumes.
pub fn not_connected() -> A2AError {
    A2AError::internal(crate::transport_error::NOT_CONNECTED)
}

pub fn rpc_failure(code: i32) -> A2AError {
    A2AError::new(code, "A2A JSON-RPC failure")
}

/// Only a correlated RPC error or a typed REST ErrorInfo proves an A2A reason.
pub fn http_failure(status: u16, body: &[u8], rpc_id: Option<&str>) -> A2AError {
    if let Some(id) = rpc_id
        && let Ok(envelope) = serde_json::from_slice::<serde_json::Value>(body)
        && envelope.get("jsonrpc").is_some()
        && let Err(error) = crate::jsonrpc::decode(envelope, id)
    {
        return error;
    }
    crate::client_json::http_error(status, body)
}
