//! The group A2A calling client (group A2A publication spec §5): the
//! required group-caller extension U rides the REQUEST-LEVEL metadata of
//! the pinned SDK models for send/stream/cancel and the single-valued
//! `BCS-Group-Caller-Params` header for list/get/subscribe — never
//! `message.metadata`, never a query parameter, never a shared client
//! default. Every request carries per-call negotiation headers, A2A wire
//! `1.0` and the standard binding (POST subscribe; no legacy fallback);
//! nothing here is forwarded to any downstream Bot call.

use a2a::{A2AError, SendMessageRequest, Task};
use bcs_network_tracing::ClientWithDefaults;

use crate::client_json::{json_response, task_url};
use crate::digest::{A2aCallContext, DigestGuard, DigestStart, InvokeType, Protocol, rest_canonical_path};
use crate::http_client::HttpClient;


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
        Self { id: id.into(), name: None }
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

/// The group A2A HTTP+JSON client. The caller is a per-call argument: two
/// concurrent calls through one client never borrow each other's
/// identities, and the negotiation headers ride each request only.
pub struct GroupRestClient {
    http: HttpClient,
    base_url: String,
    context: A2aCallContext,
}

impl GroupRestClient {
    pub fn with_call_context(mut self, context: A2aCallContext) -> Self {
        self.context = context;
        self
    }

    fn start_digest(
        &self,
        invoke_type: InvokeType,
        method: &'static str,
        url: &str,
        suffix: &str,
    ) -> DigestGuard {
        DigestGuard::start(DigestStart {
            protocol: Protocol::HttpJson,
            invoke_type,
            method,
            url,
            canonical_path: Some(rest_canonical_path(&self.base_url, suffix)),
            tenant: None,
            context: &self.context,
        })
    }

    /// `POST /message:send`: the caller rides request-level
    /// `metadata[U]`; an explicit progress value rides request-level
    /// `metadata.includeProgress` AND activates P in the negotiation
    /// header — it is never written into the caller object.
    pub async fn send_message(
        &self,
        caller: &GroupCaller,
        request: &SendMessageRequest,
        progress: GroupProgress,
    ) -> Result<a2a::SendMessageResponse, A2AError> {
        let (request, extensions) =
            Self::attach_caller(request.clone(), caller, progress).map_err(duplicate)?;
        let url = format!("{}/message:send", self.base_url.trim_end_matches('/'));
        let guard =
            self.start_digest(InvokeType::Sync, "SendMessage", &url, "/message:send");
        let builder = self
            .http
            .transport
            .request(move |http| http.post(&url).header("A2A-Extensions", extensions).json(&request));
        json_response(&self.http, builder, guard).await
    }

    /// `POST /message:stream`: same carriers as send; the stream opens
    /// only when the call succeeds.
    pub async fn send_streaming_message(
        &self,
        caller: &GroupCaller,
        request: &SendMessageRequest,
        progress: GroupProgress,
    ) -> Result<
        futures::stream::BoxStream<'static, Result<a2a::StreamResponse, A2AError>>,
        A2AError,
    > {
        let (request, extensions) =
            Self::attach_caller(request.clone(), caller, progress).map_err(duplicate)?;
        let url = format!("{}/message:stream", self.base_url.trim_end_matches('/'));
        let guard =
            self.start_digest(InvokeType::Stream, "SendStreamingMessage", &url, "/message:stream");
        crate::subscribe::post_stream_with_headers(
            &self.http,
            &url,
            &request,
            None,
            &[("A2A-Extensions", extensions)],
            guard,
        )
        .await
    }

    /// `GET /tasks/{id}`: the three operations without request-level
    /// metadata carry the SAME parameter object in the single header.
    pub async fn get_task(&self, caller: &GroupCaller, request: &a2a::GetTaskRequest) -> Result<Task, A2AError> {
        let mut guard = self.start_digest(InvokeType::Sync, "GetTask", &self.base_url, "/tasks/{id}");
        let url = guard.observe_err(task_url(&self.base_url, &request.id, ""))?;
        let mut query = Vec::new();
        if let Some(length) = request.history_length {
            query.push(("historyLength", length.to_string()));
        }
        let builder = self.http.transport.request(|http| {
            http.get(url)
                .query(&query)
                .header("A2A-Extensions", GROUP_CALLER_EXTENSION_URI)
                .header(CALLER_PARAMS_HEADER, caller_header_value(caller))
        });
        crate::client_json::task_response(&self.http, builder, guard).await
    }

    /// `GET /tasks` — the binding has no SDK convenience in the pinned
    /// client, so the group client speaks the raw REST query form of the
    /// SDK model's standard fields.
    pub async fn list_tasks(
        &self,
        caller: &GroupCaller,
        request: &a2a::ListTasksRequest,
    ) -> Result<a2a::ListTasksResponse, A2AError> {
        let url = format!("{}/tasks", self.base_url.trim_end_matches('/'));
        let guard = self.start_digest(InvokeType::Sync, "ListTasks", &url, "/tasks");
        let mut query = Vec::new();
        if let Some(context_id) = &request.context_id {
            query.push(("contextId", context_id.clone()));
        }
        if let Some(status) = &request.status {
            query.push(("status", serde_json::to_value(status).ok()
                .and_then(|value| match value {
                    serde_json::Value::String(status) => Some(status),
                    _ => None,
                })
                .unwrap_or_else(|| format!("{status:?}"))));
        }
        if let Some(size) = request.page_size {
            query.push(("pageSize", size.to_string()));
        }
        if let Some(token) = &request.page_token {
            query.push(("pageToken", token.clone()));
        }
        if let Some(length) = request.history_length {
            query.push(("historyLength", length.to_string()));
        }
        if let Some(after) = &request.status_timestamp_after {
            query.push(("statusTimestampAfter", after.to_rfc3339_opts(chrono::SecondsFormat::AutoSi, true)));
        }
        if request.include_artifacts == Some(true) {
            query.push(("includeArtifacts", "true".to_string()));
        }
        let builder = self.http.transport.request(|http| {
            http.get(&url)
                .query(&query)
                .header("A2A-Extensions", GROUP_CALLER_EXTENSION_URI)
                .header(CALLER_PARAMS_HEADER, caller_header_value(caller))
        });
        json_response(&self.http, builder, guard).await
    }

    /// `POST /tasks/{id}:cancel`: the caller rides the standard
    /// `CancelTaskRequest.metadata[U]`.
    pub async fn cancel_task(&self, caller: &GroupCaller, request: &a2a::CancelTaskRequest) -> Result<Task, A2AError> {
        let mut guard =
            self.start_digest(InvokeType::Sync, "CancelTask", &self.base_url, "/tasks/{id}:cancel");
        let url = guard.observe_err(task_url(&self.base_url, &request.id, ":cancel"))?;
        let mut request = request.clone();
        let mut metadata = request.metadata.take().unwrap_or_default();
        if metadata.contains_key(&caller_key()) {
            return Err(duplicate(GroupCallBuildError::DuplicateCallerParameter));
        }
        metadata.insert(caller_key(), caller.parameters());
        request.metadata = Some(metadata);
        let builder = self.http.transport.request(|http| {
            http.post(url)
                .header("A2A-Extensions", GROUP_CALLER_EXTENSION_URI)
                .json(&request)
        });
        crate::client_json::task_response(&self.http, builder, guard).await
    }

    /// `POST /tasks/{id}:subscribe` — the standard REST binding only,
    /// never GET.
    pub async fn subscribe_to_task(
        &self,
        caller: &GroupCaller,
        request: &a2a::SubscribeToTaskRequest,
    ) -> Result<
        futures::stream::BoxStream<'static, Result<a2a::StreamResponse, A2AError>>,
        A2AError,
    > {
        let mut guard = self.start_digest(
            InvokeType::Stream,
            "SubscribeToTask",
            &self.base_url,
            "/tasks/{id}:subscribe",
        );
        let url = guard.observe_err(task_url(&self.base_url, &request.id, ":subscribe"))?;
        crate::subscribe::post_stream_with_headers(
            &self.http,
            &url,
            &request,
            None,
            &[
                ("A2A-Extensions", GROUP_CALLER_EXTENSION_URI.to_string()),
                (CALLER_PARAMS_HEADER, caller_header_value(caller)),
            ],
            guard,
        )
        .await
    }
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

/// Bind a previously validated group interface URL. Custom defaults belong
/// on the transport, not on this client: the group negotiation and
/// parameter headers ride each request only and are never shared state.
pub fn bind_group_rest_client(
    http: impl Into<ClientWithDefaults<reqwest::Client>>,
    group_interface_url: String,
) -> GroupRestClient {
    GroupRestClient {
        http: HttpClient::new(http.into()),
        base_url: group_interface_url,
        context: A2aCallContext::default(),
    }
}
