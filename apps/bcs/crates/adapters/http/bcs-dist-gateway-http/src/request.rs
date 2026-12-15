//! Inbound JSON-RPC envelope. The method selects its A2A parameter type at extraction.
use a2a::{
    A2AError, CancelTaskRequest, GetTaskRequest, JsonRpcId, ListTasksRequest, SendMessageRequest,
    SubscribeToTaskRequest,
};
use bcs_cell_runtime::{CellHint, InvalidIdentity};
use serde::{Deserialize, de::IgnoredAny};
use crate::{GatewayEvent, GatewayMethod, GatewayObserver};

#[derive(Deserialize)]
pub(crate) struct RpcRequest {
    pub jsonrpc: String,
    pub id: JsonRpcId,
    #[serde(flatten)]
    pub call: Method,
}

#[derive(Deserialize)]
#[serde(tag = "method")]
pub(crate) enum Method {
    SendMessage(Arguments<SendMessageRequest>),
    SendStreamingMessage(Arguments<SendMessageRequest>),
    GetTask(Arguments<GetTaskRequest>),
    SubscribeToTask(Arguments<SubscribeToTaskRequest>),
    CancelTask(Arguments<CancelTaskRequest>),
    ListTasks(Arguments<ListTasksRequest>),
    #[serde(untagged)]
    Other {
        method: String,
    },
}

/// Retain the envelope and request id for invalid params so authentication and
/// protocol version checks still take precedence over the JSON-RPC error.
#[derive(Deserialize)]
#[serde(untagged)]
pub(crate) enum Arguments<T> {
    Parsed { params: Named<T> },
    Invalid(IgnoredAny),
}

/// A2A's JSON-RPC binding uses named fields. Flattening the SDK type into a
/// map rejects positional arrays, even for one-field SDK request structs.
#[derive(Deserialize)]
pub(crate) struct Named<T> {
    #[serde(flatten)]
    value: T,
}

impl<T> Arguments<T> {
    fn value(&self) -> Option<&T> {
        match self {
            Self::Parsed { params } => Some(&params.value),
            Self::Invalid(_) => None,
        }
    }

    pub fn parse(self) -> Result<T, A2AError> {
        match self {
            Self::Parsed { params } => Ok(params.value),
            Self::Invalid(_) => Err(A2AError::invalid_params(
                "expected named parameters matching the A2A method",
            )),
        }
    }
}

impl Method {
    pub(crate) fn observe(&self, observer: &GatewayObserver) {
        let method = match self {
            Self::SendMessage(_) => GatewayMethod::SendMessage,
            Self::SendStreamingMessage(_) => GatewayMethod::SendStreamingMessage,
            Self::GetTask(_) => GatewayMethod::GetTask,
            Self::SubscribeToTask(_) => GatewayMethod::SubscribeToTask,
            Self::CancelTask(_) => GatewayMethod::CancelTask,
            Self::ListTasks(_) => GatewayMethod::ListTasks,
            Self::Other { .. } => GatewayMethod::Other,
        };
        observer.emit(GatewayEvent::Method(method));
        match self {
            Self::SendMessage(args) | Self::SendStreamingMessage(args) => {
                if let Some(request) = args.value() {
                    observer.identity(request.message.context_id.as_deref(), request.message.task_id.as_deref());
                }
            }
            Self::GetTask(args) => observer.identity(None, args.value().map(|request| request.id.as_str())),
            Self::SubscribeToTask(args) => observer.identity(None, args.value().map(|request| request.id.as_str())),
            Self::CancelTask(args) => observer.identity(None, args.value().map(|request| request.id.as_str())),
            Self::ListTasks(args) => observer.identity(args.value().and_then(|request| request.context_id.as_deref()), None),
            Self::Other { .. } => {}
        }
    }
}

/// Parse the same envelope and parameter types as the local adapter. Invalid
/// envelopes keep its normal error handling when there is no routable identity.
/// Returns the Cell hint (a trusted home is added by the caller) and whether
/// the method streams.
pub(crate) fn classify_for_cell(body: &[u8], observer: &GatewayObserver) -> (Result<CellHint, InvalidIdentity>, bool) {
    let home = || Ok(CellHint::Home { trusted: None });
    let Ok(request) = serde_json::from_slice::<RpcRequest>(body) else {
        return (home(), false);
    };
    request.call.observe(observer);
    let streaming = matches!(request.call, Method::SendStreamingMessage(_) | Method::SubscribeToTask(_));
    let hint = match request.call {
        Method::SendMessage(args) | Method::SendStreamingMessage(args) => match args.parse() {
            Ok(request) => {
                let message = request.message;
                CellHint::from_ids(message.context_id.as_deref(), message.task_id.as_deref())
            }
            Err(_) => home(),
        },
        Method::GetTask(args) => args.parse().map_or_else(|_| home(), |request| CellHint::from_ids(None, Some(&request.id))),
        Method::CancelTask(args) => args.parse().map_or_else(|_| home(), |request| CellHint::from_ids(None, Some(&request.id))),
        Method::SubscribeToTask(args) => args.parse().map_or_else(|_| home(), |request| CellHint::from_ids(None, Some(&request.id))),
        Method::ListTasks(args) => args
            .parse()
            .ok()
            .and_then(|request| request.context_id)
            .map_or_else(home, |context| CellHint::from_ids(Some(&context), None)),
        Method::Other { .. } => home(),
    };
    (hint, streaming)
}
