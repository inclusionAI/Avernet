use std::collections::BTreeMap;

use axum::{
    Json,
    body::Bytes,
    extract::{OriginalUri, Path, State},
    http::{HeaderMap, StatusCode, Uri},
    response::{IntoResponse, Response},
};
use serde::{Deserialize, Serialize};
use serde_json::Value;

use super::caller::authenticated_bot_from_headers;
use super::{reject_judge_definition_value_when_unavailable, reject_judge_yaml_when_unavailable};
use crate::state::HttpAppState;
use bcs_service_api::application::{CreatorRunAccess, SessionRunStartError};
use bcs_service_api::{
    AuthenticatedHumanCaller, CollaborationDefinitionRef, CollaborationRuntimeError,
    HumanResponseSource, ListPendingHumanNodesCommand, RespondHumanNodeCommand,
    RerunStateMachineCommand,
    RuntimeParticipantBinding, SessionStateMachinePermissionCommand,
    StartSessionStateMachineRunCommand, StartStateMachineRunCommand,
    StateMachineRunAccessCommand, StateMachineRunView,
};
use bcs_service_api::types::OpeningMessage;

#[derive(Debug, Deserialize)]
pub struct StartStateMachineRunRequest {
    #[serde(default)]
    pub definition_yaml: Option<String>,
    #[serde(default)]
    pub definition: Option<Value>,
    #[serde(default)]
    pub definition_ref: Option<CollaborationDefinitionRef>,
    #[serde(default)]
    pub session_id: Option<String>,
    #[serde(default)]
    pub input: Value,
}

#[derive(Debug, Deserialize)]
pub struct CancelStateMachineRunRequest {
    #[serde(default)]
    pub reason: Option<String>,
}

#[derive(Debug, Deserialize)]
pub struct StartSessionStateMachineRunRequest {
    pub definition_yaml: String,
    pub participant_bindings: BTreeMap<String, RuntimeParticipantBinding>,
    #[serde(default)]
    pub opening_message: Option<Value>,
    #[serde(default)]
    pub input: Value,
}

#[derive(Debug, Deserialize)]
pub struct RespondHumanNodeRequest {
    pub content: String,
}

#[derive(Debug, Serialize)]
struct RerunStateMachineRunResponse {
    #[serde(flatten)]
    view: StateMachineRunView,
    idempotent_replay: bool,
}

pub async fn start_state_machine_run(
    State(state): State<HttpAppState>,
    Path(group_id): Path<String>,
    headers: HeaderMap,
    OriginalUri(uri): OriginalUri,
    Json(body): Json<StartStateMachineRunRequest>,
) -> Response {
    let authenticated_human = optional_authenticated_human(&state, &headers, &uri).await;
    if let Some(definition_yaml) = body.definition_yaml.as_deref() {
        if let Err(error) =
            reject_judge_yaml_when_unavailable(&state, definition_yaml, "definition_yaml")
        {
            return error.into_response();
        }
    }
    if let Some(definition) = &body.definition {
        if let Err(error) =
            reject_judge_definition_value_when_unavailable(&state, definition, "definition")
        {
            return error.into_response();
        }
    }

    match state
        .services
        .collaboration_runtime
        .start_state_machine_run(StartStateMachineRunCommand {
            group_id,
            session_id: body.session_id,
            definition_yaml: body.definition_yaml,
            definition: body.definition,
            definition_ref: body.definition_ref,
            participant_bindings: None,
            opening_message_override: None,
            input: body.input,
            caller_id: authenticated_human
                .as_ref()
                .map(|human| human.actor_id.clone()),
            authenticated_human,
        })
        .await
    {
        Ok(outcome) => (StatusCode::ACCEPTED, Json(outcome.view)).into_response(),
        Err(error) => collaboration_error_to_response(error),
    }
}

pub async fn get_session_state_machine_permission(
    State(state): State<HttpAppState>,
    Path(session_id): Path<String>,
    headers: HeaderMap,
) -> Response {
    let caller_bot_id = match authenticated_bot_from_headers(&state, &headers).await {
        Ok(bot_id) => bot_id,
        Err(error) => return error.into_response(),
    };
    let result = state
        .services
        .collaboration_runtime
        .get_session_state_machine_permission_snapshot(SessionStateMachinePermissionCommand {
            session_id,
            caller_bot_id,
        })
        .await;
    no_store(creator_response(result))
}

pub async fn start_session_state_machine_run(
    State(state): State<HttpAppState>,
    Path(session_id): Path<String>,
    headers: HeaderMap,
    Json(body): Json<StartSessionStateMachineRunRequest>,
) -> Response {
    // Bind negative receipts to the original caller-supplied UUID. Never echo
    // arbitrary Run input, or infer non-creation from the HTTP status alone.
    let submission = body.input.get("submission_id").and_then(Value::as_str).filter(|id| {
        matches!(id.len(), 32 | 36) && uuid::Uuid::parse_str(id).is_ok_and(|uuid|
            uuid.get_version_num() == 4 && uuid.get_variant() == uuid::Variant::RFC4122)
    }).map(str::to_owned);
    let rejected = |(status, mut error): (StatusCode, Value)| {
        if let Some(id) = &submission
            && status.is_client_error()
        {
            error["rejected_submission_id"] = Value::String(id.clone());
        }
        (status, Json(error)).into_response()
    };
    let caller_bot_id = match authenticated_bot_from_headers(&state, &headers).await {
        Ok(bot_id) => bot_id,
        Err(error) => return rejected(error.into_parts()),
    };
    if let Err(error) =
        reject_judge_yaml_when_unavailable(&state, &body.definition_yaml, "definition_yaml")
    {
        return rejected(error.into_parts());
    }
    let opening_message = match body.opening_message {
        Some(opening_message) => match serde_json::from_value::<OpeningMessage>(opening_message) {
            Ok(opening_message) => Some(opening_message),
            Err(error) => return rejected(invalid_opening_message(error.to_string())),
        },
        None => None,
    };
    match state
        .services
        .collaboration_runtime
        .start_session_state_machine_run_with_receipt(StartSessionStateMachineRunCommand {
            session_id,
            caller_bot_id,
            definition_yaml: body.definition_yaml,
            participant_bindings: body.participant_bindings,
            opening_message,
            input: body.input,
            judge_available: state.judge_enabled,
        })
        .await
    {
        Ok(outcome) => (StatusCode::ACCEPTED, Json(outcome.view)).into_response(),
        Err(SessionRunStartError::Rejected(error)) => rejected(collaboration_error(error)),
        Err(SessionRunStartError::Unconfirmed(error)) => collaboration_error_to_response(error),
    }
}

pub async fn get_state_machine_run(
    State(state): State<HttpAppState>,
    Path(run_id): Path<String>,
    headers: HeaderMap,
    OriginalUri(uri): OriginalUri,
) -> Response {
    let authenticated_human = optional_authenticated_human(&state, &headers, &uri).await;
    match state
        .services
        .collaboration_runtime
        .get_state_machine_run_with_access(StateMachineRunAccessCommand {
            run_id,
            authenticated_human,
        })
        .await
    {
        Ok(Some(view)) => Json(view).into_response(),
        Ok(None) => (
            StatusCode::NOT_FOUND,
            Json(serde_json::json!({"error": "not_found"})),
        )
            .into_response(),
        Err(error) => collaboration_error_to_response(error),
    }
}

fn creator_response<T: Serialize>(result: Result<T, CollaborationRuntimeError>) -> Response {
    match result {
        Ok(view) => Json(view).into_response(),
        Err(CollaborationRuntimeError::Internal(_)) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(serde_json::json!({"error": "internal_error"})),
        ).into_response(),
        Err(error) => collaboration_error_to_response(error),
    }
}

fn no_store(mut response: Response) -> Response {
    response.headers_mut().insert(axum::http::header::CACHE_CONTROL,
        axum::http::HeaderValue::from_static("no-store"));
    response
}

pub async fn get_creator_result(
    State(state): State<HttpAppState>,
    Path(run_id): Path<String>,
    headers: HeaderMap,
) -> Response {
    no_store(match authenticated_bot_from_headers(&state, &headers).await {
        Ok(caller_bot_id) => creator_response(state.services.collaboration_runtime
            .get_creator_run_result(CreatorRunAccess { run_id, caller_bot_id }).await),
        Err(error) => error.into_response(),
    })
}

pub async fn verify_creator_submission(
    State(state): State<HttpAppState>,
    Path((run_id, submission_id)): Path<(String, String)>,
    headers: HeaderMap,
) -> Response {
    no_store(match authenticated_bot_from_headers(&state, &headers).await {
        Ok(caller_bot_id) => creator_response(state.services.collaboration_runtime
            .verify_creator_submission(CreatorRunAccess { run_id, caller_bot_id }, &submission_id)
            .await.map(|run| serde_json::json!({ "run": run }))),
        Err(error) => error.into_response(),
    })
}

pub async fn rerun_state_machine_run(
    State(state): State<HttpAppState>,
    Path(source_run_id): Path<String>,
    headers: HeaderMap,
    OriginalUri(uri): OriginalUri,
    body: Bytes,
) -> Response {
    if !body.is_empty() {
        return collaboration_error_to_response(CollaborationRuntimeError::InvalidRequest(
            "state-machine rerun request must not contain a body".to_string(),
        ));
    }
    let authenticated_human = optional_authenticated_human(&state, &headers, &uri).await;
    match state
        .services
        .collaboration_runtime
        .rerun_state_machine_run(RerunStateMachineCommand {
            source_run_id,
            authenticated_human,
        })
        .await
    {
        Ok(outcome) => {
            let status = if outcome.created {
                StatusCode::CREATED
            } else {
                StatusCode::OK
            };
            (
                status,
                Json(RerunStateMachineRunResponse {
                    view: outcome.view,
                    idempotent_replay: !outcome.created,
                }),
            )
                .into_response()
        }
        Err(error) => collaboration_error_to_response(error),
    }
}

pub async fn get_state_machine_run_graph(
    State(state): State<HttpAppState>,
    Path(run_id): Path<String>,
    headers: HeaderMap,
    OriginalUri(uri): OriginalUri,
) -> Response {
    let authenticated_human = optional_authenticated_human(&state, &headers, &uri).await;
    match state
        .services
        .collaboration_runtime
        .get_state_machine_run_graph_with_access(StateMachineRunAccessCommand {
            run_id,
            authenticated_human,
        })
        .await
    {
        Ok(Some(view)) => Json(view).into_response(),
        Ok(None) => (
            StatusCode::NOT_FOUND,
            Json(serde_json::json!({"error": "not_found"})),
        )
            .into_response(),
        Err(error) => collaboration_error_to_response(error),
    }
}

pub async fn get_state_machine_node_run(
    State(state): State<HttpAppState>,
    Path((run_id, node_id)): Path<(String, String)>,
    headers: HeaderMap,
    OriginalUri(uri): OriginalUri,
) -> Response {
    let authenticated_human = optional_authenticated_human(&state, &headers, &uri).await;
    match state
        .services
        .collaboration_runtime
        .get_state_machine_node_run_with_access(
            StateMachineRunAccessCommand {
                run_id,
                authenticated_human,
            },
            &node_id,
        )
        .await
    {
        Ok(Some(view)) => Json(view).into_response(),
        Ok(None) => (
            StatusCode::NOT_FOUND,
            Json(serde_json::json!({"error": "not_found"})),
        )
            .into_response(),
        Err(error) => collaboration_error_to_response(error),
    }
}

pub async fn cancel_state_machine_run(
    State(state): State<HttpAppState>,
    Path(run_id): Path<String>,
    headers: HeaderMap,
    OriginalUri(uri): OriginalUri,
    Json(body): Json<CancelStateMachineRunRequest>,
) -> Response {
    let authenticated_human = optional_authenticated_human(&state, &headers, &uri).await;
    match state
        .services
        .collaboration_runtime
        .cancel_state_machine_run_with_access(
            StateMachineRunAccessCommand {
                run_id,
                authenticated_human,
            },
            body.reason,
        )
        .await
    {
        Ok(view) => Json(view).into_response(),
        Err(error) => collaboration_error_to_response(error),
    }
}

pub async fn list_pending_human_nodes(
    State(state): State<HttpAppState>,
    Path(run_id): Path<String>,
    headers: HeaderMap,
    OriginalUri(uri): OriginalUri,
) -> Response {
    let human = match authenticated_human(&state, &headers, &uri).await {
        Ok(human) => human,
        Err(response) => return response,
    };
    match state
        .services
        .collaboration_runtime
        .list_pending_human_nodes(ListPendingHumanNodesCommand {
            run_id,
            caller_actor_id: human.actor_id,
        })
        .await
    {
        Ok(nodes) => Json(nodes).into_response(),
        Err(error) => collaboration_error_to_response(error),
    }
}

pub async fn respond_human_node(
    State(state): State<HttpAppState>,
    Path((run_id, node_id)): Path<(String, String)>,
    headers: HeaderMap,
    OriginalUri(uri): OriginalUri,
    Json(body): Json<RespondHumanNodeRequest>,
) -> Response {
    let human = match authenticated_human(&state, &headers, &uri).await {
        Ok(human) => human,
        Err(response) => return response,
    };
    match state
        .services
        .collaboration_runtime
        .respond_human_node(RespondHumanNodeCommand {
            run_id,
            node_id,
            caller_actor_id: human.actor_id,
            content: body.content,
            source: HumanResponseSource::Http,
        })
        .await
    {
        Ok(outcome) => (StatusCode::OK, Json(outcome)).into_response(),
        Err(error) => collaboration_error_to_response(error),
    }
}

async fn authenticated_human(
    state: &HttpAppState,
    headers: &HeaderMap,
    uri: &Uri,
) -> Result<AuthenticatedHumanCaller, Response> {
    optional_authenticated_human(state, headers, uri)
        .await
        .ok_or_else(unauthenticated_response)
}

pub(super) async fn optional_authenticated_human(
    state: &HttpAppState,
    headers: &HeaderMap,
    uri: &Uri,
) -> Option<AuthenticatedHumanCaller> {
    // COSEC: Human identity is derived only from the server-side identity
    // extractor; request payloads cannot assert a Human actor ID.
    let identity = state.user_identity.extract(headers, uri).await;
    let identity = identity?;
    let staff_no = identity.staff_no.filter(|value| !value.trim().is_empty())?;
    let display_name = identity
        .nick_name
        .map(|value| value.trim().to_string())
        .filter(|value| !value.is_empty());
    Some(AuthenticatedHumanCaller {
        actor_id: format!("human_{staff_no}"),
        display_name,
    })
}

fn unauthenticated_response() -> Response {
    (
        StatusCode::UNAUTHORIZED,
        Json(serde_json::json!({
            "error": "unauthenticated",
            "message": "valid Human identity is required"
        })),
    )
        .into_response()
}

pub(crate) fn collaboration_error_to_response(error: CollaborationRuntimeError) -> Response {
    let (status, body) = collaboration_error(error);
    (status, Json(body)).into_response()
}

fn collaboration_error(error: CollaborationRuntimeError) -> (StatusCode, Value) {
    let (status, code) = match &error {
        CollaborationRuntimeError::RunNotFound(_) => (StatusCode::NOT_FOUND, "not_found"),
        CollaborationRuntimeError::NodeNotFound { .. } => (StatusCode::NOT_FOUND, "not_found"),
        CollaborationRuntimeError::DefinitionNotFound(_, _) => (StatusCode::NOT_FOUND, "not_found"),
        CollaborationRuntimeError::InvalidDefinition(_) => {
            (StatusCode::BAD_REQUEST, "invalid_definition")
        }
        CollaborationRuntimeError::InvalidParticipantBinding(_) => {
            (StatusCode::BAD_REQUEST, "invalid_participant_binding")
        }
        CollaborationRuntimeError::InvalidRequest(message)
            if message.starts_with("invalid_opening_message:") =>
        {
            (StatusCode::BAD_REQUEST, "invalid_opening_message")
        }
        CollaborationRuntimeError::InvalidRequest(_) => {
            (StatusCode::BAD_REQUEST, "invalid_request")
        }
        CollaborationRuntimeError::Unauthenticated => (StatusCode::UNAUTHORIZED, "unauthenticated"),
        CollaborationRuntimeError::Forbidden(_) => (StatusCode::FORBIDDEN, "forbidden"),
        CollaborationRuntimeError::JudgeUnavailable(_) => {
            (StatusCode::SERVICE_UNAVAILABLE, "judge_unavailable")
        }
        CollaborationRuntimeError::Conflict(_) => (StatusCode::CONFLICT, "conflict"),
        CollaborationRuntimeError::Internal(_) => {
            (StatusCode::INTERNAL_SERVER_ERROR, "internal_error")
        }
    };
    (
        status,
        serde_json::json!({
            "error": code,
            "message": error.to_string()
        }),
    )
}

fn invalid_opening_message(message: String) -> (StatusCode, Value) {
    (
        StatusCode::BAD_REQUEST,
        serde_json::json!({
            "error": "invalid_opening_message",
            "message": message,
        }),
    )
}
