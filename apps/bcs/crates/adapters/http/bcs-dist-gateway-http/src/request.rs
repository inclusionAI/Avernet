//! Inbound JSON-RPC envelope. The method selects its A2A parameter type at extraction.
use a2a::{
    A2AError, CancelTaskRequest, GetTaskRequest, JsonRpcId, ListTasksRequest, SendMessageRequest,
    SubscribeToTaskRequest,
};
use serde::{Deserialize, de::IgnoredAny};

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
    pub fn parse(self) -> Result<T, A2AError> {
        match self {
            Self::Parsed { params } => Ok(params.value),
            Self::Invalid(_) => Err(A2AError::invalid_params(
                "expected named parameters matching the A2A method",
            )),
        }
    }
}

#[derive(Debug, PartialEq, Eq)]
pub(crate) enum CellRoute {
    Home,
    Cell(String),
    InvalidIdentity,
}

/// Parse the same envelope and parameter types as the local adapter. Invalid
/// envelopes keep its normal error handling when there is no routable identity.
pub(crate) fn classify_for_cell(body: &[u8]) -> (CellRoute, bool) {
    let Ok(request) = serde_json::from_slice::<RpcRequest>(body) else {
        return (CellRoute::Home, false);
    };
    let streaming = matches!(request.call, Method::SendStreamingMessage(_) | Method::SubscribeToTask(_));
    let (identity, task) = match request.call {
        Method::SendMessage(args) | Method::SendStreamingMessage(args) => {
            let Ok(request) = args.parse() else { return (CellRoute::Home, streaming) };
            let message = request.message;
            match message.task_id {
                Some(task) => (Some(task), true),
                None => (message.context_id, false),
            }
        }
        Method::GetTask(args) => (args.parse().ok().map(|request| request.id), true),
        Method::CancelTask(args) => (args.parse().ok().map(|request| request.id), true),
        Method::SubscribeToTask(args) => (args.parse().ok().map(|request| request.id), true),
        Method::ListTasks(args) => (args.parse().ok().and_then(|request| request.context_id), false),
        Method::Other { .. } => (None, false),
    };
    let route = identity.map_or(CellRoute::Home, |id| {
        cell_of(&id, task).map_or(CellRoute::InvalidIdentity, CellRoute::Cell)
    });
    (route, streaming)
}

fn cell_of(identity: &str, task: bool) -> Option<String> {
    const MAX_PINNED_ID_BYTES: usize = 200;
    if identity.len() > MAX_PINNED_ID_BYTES {
        return None;
    }
    let session = if task {
        let (session, nonce) = identity.rsplit_once('.')?;
        if !identity_part(nonce) {
            return None;
        }
        session
    } else {
        identity
    };
    let sid = bcs_dist_model::Sid(session.to_owned());
    let (_, digits, key) = sid.parts().ok()?;
    let (cell, nonce) = key.split_once('_')?;
    if digits.len() > 9 || !identity_part(nonce) || !bcs_cell_runtime::valid_name(cell) {
        return None;
    }
    Some(cell.to_owned())
}

fn identity_part(part: &str) -> bool {
    !part.is_empty()
        && part.bytes().all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_'))
}
