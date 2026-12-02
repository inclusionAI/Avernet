//! Group operation encoding only. The caller supplies the HTTP peer; this module performs no I/O.
use a2a::{A2AError, SendMessageRequest, Task};
use bcs_a2a_binding_api::{
    Events,
    group_http::{GroupHttpPeer, GroupHttpRequest},
};
use http::Method;
use serde::{Serialize, de::DeserializeOwned};
use std::sync::Arc;

/// The versioned group-caller extension U and the optional progress
/// extension P — the SAME protocol constants the public Card declares
/// with; re-exported, never re-stringified here.
pub use bcs_group_a2a_card::{CALL_METADATA_EXTENSION_URI, GROUP_CALLER_EXTENSION_URI};

/// The single header carrier of list/get/subscribe.
const CALLER_PARAMS_HEADER: &str = "BCS-Group-Caller-Params";

/// The self-declared caller of one call: `id` is required and is the only
/// identity key; `name` is presentation.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GroupCaller {
    pub id: String,
    pub name: Option<String>,
}

impl GroupCaller {
    pub fn new(id: impl Into<String>) -> Self {
        Self {
            id: id.into(),
            name: None,
        }
    }

    pub fn with_name(mut self, name: impl Into<String>) -> Self {
        self.name = Some(name.into());
        self
    }

    /// The `{"caller":{"id":…,"name":…}}` parameter object shared by both
    /// carriers.
    fn parameters(&self) -> serde_json::Value {
        let mut caller = serde_json::json!({"id": self.id});
        if let Some(name) = &self.name {
            caller["name"] = serde_json::json!(name);
        }
        serde_json::json!({"caller": caller})
    }
}

/// The `includeProgress` choice of one send: omitted defaults to false
/// without activating P; an explicit value activates P too
/// (`extension-client` 合同：显式传 true 或 false 均须激活).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum GroupProgress {
    Omitted,
    Include(bool),
}

/// Errors of the group wire building: ambiguous inputs are refused BEFORE
/// any byte leaves the process (扩展合同: 不得重复键、不得覆盖) .
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum GroupCallBuildError {
    DuplicateCallerParameter,
    DuplicateProgressParameter,
}

impl std::fmt::Display for GroupCallBuildError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::DuplicateCallerParameter => write!(
                f,
                "the request already carries the group caller extension parameter"
            ),
            Self::DuplicateProgressParameter => {
                write!(f, "the request already carries includeProgress")
            }
        }
    }
}

impl std::error::Error for GroupCallBuildError {}

/// Group-only client. The host binds a previously validated interface and a transport explicitly.
pub struct GroupRestClient {
    peer: Arc<dyn GroupHttpPeer>,
    base_url: String,
}

pub fn bind_group_rest_client(peer: Arc<dyn GroupHttpPeer>, base_url: String) -> GroupRestClient {
    GroupRestClient {
        peer,
        base_url: base_url.trim_end_matches('/').to_owned(),
    }
}

fn task_path(id: &str, suffix: &str) -> Result<String, A2AError> {
    if matches!(id, "" | "." | "..") {
        return Err(A2AError::invalid_params("Task ID is not addressable"));
    }
    Ok(format!(
        "/tasks/{}{suffix}",
        percent_encoding::utf8_percent_encode(id, percent_encoding::NON_ALPHANUMERIC)
    ))
}

impl GroupRestClient {
    fn wire(
        &self,
        method: Method,
        path: &str,
        extensions: &str,
        caller: Option<&GroupCaller>,
        stream: bool,
    ) -> http::request::Builder {
        let mut wire = http::Request::builder()
            .method(method)
            .uri(format!("{}{path}", self.base_url))
            .header("A2A-Version", "1.0")
            .header("A2A-Extensions", extensions)
            .header(
                "Accept",
                if stream {
                    "text/event-stream"
                } else {
                    "application/a2a+json, application/json"
                },
            );
        if let Some(caller) = caller {
            wire = wire.header(CALLER_PARAMS_HEADER, caller_header_value(caller));
        }
        wire
    }
    async fn unary<T: DeserializeOwned>(&self, request: GroupHttpRequest) -> Result<T, A2AError> {
        serde_json::from_value(self.peer.unary(request).await?)
            .map_err(|_| A2AError::parse_error("invalid group response"))
    }
    pub async fn send_message(
        &self,
        caller: &GroupCaller,
        request: &SendMessageRequest,
        progress: GroupProgress,
    ) -> Result<a2a::SendMessageResponse, A2AError> {
        let (msg, extensions) =
            Self::attach_caller(request.clone(), caller, progress).map_err(duplicate)?;
        self.unary(body(
            self.wire(Method::POST, "/message:send", &extensions, None, false),
            &msg,
        )?)
        .await
    }
    pub async fn send_streaming_message(
        &self,
        caller: &GroupCaller,
        request: &SendMessageRequest,
        progress: GroupProgress,
    ) -> Result<Events, A2AError> {
        let (msg, extensions) =
            Self::attach_caller(request.clone(), caller, progress).map_err(duplicate)?;
        self.peer
            .stream(body(
                self.wire(Method::POST, "/message:stream", &extensions, None, true),
                &msg,
            )?)
            .await
    }
    pub async fn get_task(
        &self,
        caller: &GroupCaller,
        request: &a2a::GetTaskRequest,
    ) -> Result<Task, A2AError> {
        let mut path = task_path(&request.id, "")?;
        if let Some(n) = request.history_length {
            path.push_str(&format!("?historyLength={n}"));
        }
        self.unary(empty(self.wire(
            Method::GET,
            &path,
            GROUP_CALLER_EXTENSION_URI,
            Some(caller),
            false,
        ))?)
        .await
    }
    pub async fn list_tasks(
        &self,
        caller: &GroupCaller,
        request: &a2a::ListTasksRequest,
    ) -> Result<a2a::ListTasksResponse, A2AError> {
        let path = list_path(request)?;
        self.unary(empty(self.wire(
            Method::GET,
            &path,
            GROUP_CALLER_EXTENSION_URI,
            Some(caller),
            false,
        ))?)
        .await
    }
    pub async fn cancel_task(
        &self,
        caller: &GroupCaller,
        request: &a2a::CancelTaskRequest,
    ) -> Result<Task, A2AError> {
        let mut req = request.clone();
        let metadata = req.metadata.get_or_insert_with(Default::default);
        if metadata.insert(caller_key(), caller.parameters()).is_some() {
            return Err(duplicate(GroupCallBuildError::DuplicateCallerParameter));
        }
        self.unary(body(
            self.wire(
                Method::POST,
                &task_path(&req.id, ":cancel")?,
                GROUP_CALLER_EXTENSION_URI,
                None,
                false,
            ),
            &req,
        )?)
        .await
    }
    pub async fn subscribe_to_task(
        &self,
        caller: &GroupCaller,
        req: &a2a::SubscribeToTaskRequest,
    ) -> Result<Events, A2AError> {
        self.peer
            .stream(body(
                self.wire(
                    Method::POST,
                    &task_path(&req.id, ":subscribe")?,
                    GROUP_CALLER_EXTENSION_URI,
                    Some(caller),
                    true,
                ),
                req,
            )?)
            .await
    }
}
fn list_path(request: &a2a::ListTasksRequest) -> Result<String, A2AError> {
    let mut query = url::form_urlencoded::Serializer::new(String::new());
    if let Some(v) = &request.context_id {
        query.append_pair("contextId", v);
    }
    if let Some(v) = &request.status {
        let value =
            serde_json::to_value(v).map_err(|_| A2AError::invalid_params("invalid task status"))?;
        query.append_pair(
            "status",
            value
                .as_str()
                .ok_or_else(|| A2AError::invalid_params("invalid task status"))?,
        );
    }
    if let Some(n) = request.page_size {
        query.append_pair("pageSize", &n.to_string());
    }
    if let Some(v) = &request.page_token {
        query.append_pair("pageToken", v);
    }
    if let Some(n) = request.history_length {
        query.append_pair("historyLength", &n.to_string());
    }
    if let Some(t) = request.status_timestamp_after {
        query.append_pair(
            "statusTimestampAfter",
            &t.to_rfc3339_opts(chrono::SecondsFormat::AutoSi, true),
        );
    }
    if request.include_artifacts == Some(true) {
        query.append_pair("includeArtifacts", "true");
    }
    let query = query.finish();
    let path = if query.is_empty() {
        "/tasks".to_owned()
    } else {
        format!("/tasks?{query}")
    };
    Ok(path)
}
fn empty(wire: http::request::Builder) -> Result<GroupHttpRequest, A2AError> {
    wire.body(Vec::new())
        .map_err(|_| A2AError::invalid_params("invalid group request"))
}
fn body(
    wire: http::request::Builder,
    value: &impl Serialize,
) -> Result<GroupHttpRequest, A2AError> {
    wire.header("Content-Type", "application/a2a+json")
        .body(
            serde_json::to_vec(value)
                .map_err(|_| A2AError::invalid_params("invalid group parameters"))?,
        )
        .map_err(|_| A2AError::invalid_params("invalid group request"))
}

fn duplicate(error: GroupCallBuildError) -> A2AError {
    A2AError::invalid_params(error.to_string())
}

fn caller_key() -> String {
    GROUP_CALLER_EXTENSION_URI.to_string()
}

/// The single header carrier value: the same JSON object as the request
/// carrier, ASCII-only through JSON escaping so non-ASCII caller data
/// stays one legal header value (非 ASCII 以 JSON 转义; server and client
/// apply the identical shape).
fn caller_header_value(caller: &GroupCaller) -> String {
    match &caller.name {
        Some(name) => format!(
            "{{\"caller\":{{\"id\":{},\"name\":{}}}}}",
            json_ascii_string(&caller.id),
            json_ascii_string(name)
        ),
        None => format!(
            "{{\"caller\":{{\"id\":{}}}}}",
            json_ascii_string(&caller.id)
        ),
    }
}

/// One JSON string literal guaranteed to be printable ASCII: every code
/// point the HTTP header grammar cannot carry is \u-escaped.
fn json_ascii_string(value: &str) -> String {
    let mut out = String::with_capacity(value.len() + 2);
    out.push('"');
    for character in value.chars() {
        match character {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => {
                out.push_str(&format!("\\u{:04x}", c as u32));
            }
            c if (c as u32) < 0x7f => out.push(c),
            c => {
                for unit in c.encode_utf16(&mut [0; 2]) {
                    out.push_str(&format!("\\u{unit:04x}"));
                }
            }
        }
    }
    out.push('"');
    out
}

impl GroupRestClient {
    /// Attach the caller parameter and (optionally) the progress flag to a
    /// request's request-level metadata, preserving every unrelated key.
    /// The negotiation header value reflects what the request actually
    /// uses: U always, P only with an explicit progress value.
    fn attach_caller(
        mut request: SendMessageRequest,
        caller: &GroupCaller,
        progress: GroupProgress,
    ) -> Result<(SendMessageRequest, String), GroupCallBuildError> {
        let mut metadata = request.metadata.take().unwrap_or_default();
        let caller_key = caller_key();
        if metadata.contains_key(&caller_key) {
            return Err(GroupCallBuildError::DuplicateCallerParameter);
        }
        metadata.insert(caller_key.clone(), caller.parameters());
        let mut extensions = GROUP_CALLER_EXTENSION_URI.to_string();
        if let GroupProgress::Include(value) = progress {
            if metadata.contains_key("includeProgress") {
                return Err(GroupCallBuildError::DuplicateProgressParameter);
            }
            metadata.insert("includeProgress".to_string(), serde_json::json!(value));
            extensions = format!("{extensions}, {CALL_METADATA_EXTENSION_URI}");
        }
        request.metadata = Some(metadata);
        Ok((request, extensions))
    }
}
