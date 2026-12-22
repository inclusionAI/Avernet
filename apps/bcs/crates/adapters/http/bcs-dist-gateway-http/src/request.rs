//! Inbound JSON-RPC envelope. The method selects its A2A parameter type at extraction.
use a2a::{
    A2AError, CancelTaskRequest, GetTaskRequest, JsonRpcId, ListTasksRequest, SendMessageRequest,
    SubscribeToTaskRequest,
};
use bcs_cell_runtime::{CellHint, InvalidIdentity};
use serde::{Deserialize, de::{DeserializeOwned, Error as _, IgnoredAny}};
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
#[serde(bound(deserialize = "T: DeserializeOwned"))]
pub(crate) enum Arguments<T> {
    Parsed { params: Named<T> },
    Invalid(IgnoredAny),
}

/// A2A's JSON-RPC binding uses named fields. Flattening the SDK type into a
/// map rejects positional arrays, even for one-field SDK request structs.
pub(crate) struct Named<T> {
    // Retain request metadata for routing inspection while deserializing the
    // complete SDK request from the same object. This avoids consuming the
    // SDK request's own metadata field at the wrapper boundary.
    metadata: Option<std::collections::HashMap<String, IgnoredAny>>,
    value: T,
}

impl<'de, T> Deserialize<'de> for Named<T>
where
    T: DeserializeOwned,
{
    fn deserialize<D>(deserializer: D) -> Result<Self, D::Error>
    where
        D: serde::Deserializer<'de>,
    {
        let raw = serde_json::Value::deserialize(deserializer)?;
        if !raw.is_object() {
            return Err(D::Error::custom("expected named parameters"));
        }
        let metadata = raw
            .get("metadata")
            .cloned()
            .map(serde_json::from_value)
            .transpose()
            .map_err(D::Error::custom)?;
        let value = serde_json::from_value(raw).map_err(D::Error::custom)?;
        Ok(Self { metadata, value })
    }
}

impl<T> Arguments<T> {
    fn has_context_mode(&self) -> bool {
        matches!(self, Self::Parsed { params } if params.metadata.as_ref()
            .is_some_and(|metadata| metadata.contains_key("contextMode")))
    }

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
    /// This adapter has no pre-routing external session directory.
    pub(crate) fn context_mode_error(&self) -> Option<A2AError> {
        let supplied = match self {
            Self::SendMessage(args) | Self::SendStreamingMessage(args) => args.has_context_mode(),
            Self::GetTask(args) => args.has_context_mode(),
            Self::SubscribeToTask(args) => args.has_context_mode(),
            Self::CancelTask(args) => args.has_context_mode(),
            Self::ListTasks(_) | Self::Other { .. } => false,
        };
        supplied.then(|| A2AError::invalid_params("contextMode is not configured"))
    }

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

pub(crate) enum CellRequest {
    Route(CellHint, bool),
    Reject { id: JsonRpcId, jsonrpc: String, error: A2AError },
}

pub(crate) fn classify_for_cell(body: &[u8], observer: &GatewayObserver) -> Result<CellRequest, InvalidIdentity> {
    let home = || Ok(CellHint::Home { trusted: None });
    let Ok(request) = serde_json::from_slice::<RpcRequest>(body) else {
        return Ok(CellRequest::Route(home()?, false));
    };
    request.call.observe(observer);
    if let Some(error) = request.call.context_mode_error() {
        return Ok(CellRequest::Reject { id: request.id, jsonrpc: request.jsonrpc, error });
    }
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
        Method::ListTasks(args) => return Ok(CellRequest::Reject {
            id: request.id, jsonrpc: request.jsonrpc, error: crate::rpc::list_tasks_error(args),
        }),
        Method::Other { .. } => home(),
    };
    Ok(CellRequest::Route(hint?, streaming))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn request_metadata_is_preserved_when_the_wrapper_inspects_context_mode() {
        let request: RpcRequest = serde_json::from_value(json!({
            "jsonrpc": "2.0",
            "id": "r1",
            "method": "SendMessage",
            "params": {
                "metadata": {
                    "contextMode": "caller_provided",
                    "trace": "trace-1"
                },
                "message": {
                    "messageId": "m1",
                    "role": "ROLE_USER",
                    "parts": [{"text": "hello"}]
                }
            }
        })).unwrap();

        let Method::SendMessage(args) = request.call else {
            panic!("expected SendMessage");
        };
        assert!(args.has_context_mode());
        assert_eq!(
            args.value().and_then(|value| value.metadata.as_ref())
                .and_then(|metadata| metadata.get("trace")),
            Some(&json!("trace-1"))
        );
    }

    #[test]
    fn positional_params_remain_invalid_after_custom_named_deserialization() {
        let request: RpcRequest = serde_json::from_value(json!({
            "jsonrpc": "2.0",
            "id": "r1",
            "method": "GetTask",
            "params": ["s0001.abc.def"]
        })).unwrap();

        let Method::GetTask(args) = request.call else {
            panic!("expected GetTask");
        };
        assert!(matches!(args, Arguments::Invalid(_)));
    }
}
