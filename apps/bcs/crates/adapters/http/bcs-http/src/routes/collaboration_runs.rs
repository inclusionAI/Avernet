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
use bcs_service_api::{
    AuthenticatedHumanCaller, CancelStateMachineRunCommand, CollaborationDefinitionRef,
    CollaborationRuntimeError, HumanResponseSource, ListPendingHumanNodesCommand,
    RespondHumanNodeCommand, RerunStateMachineCommand,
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
            authenticated_human, caller_association: None,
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
    match state
        .services
        .collaboration_runtime
        .get_session_state_machine_permission(SessionStateMachinePermissionCommand {
            session_id,
            caller_bot_id,
        })
        .await
    {
        Ok(permission) => Json(permission).into_response(),
        Err(error) => collaboration_error_to_response(error),
    }
}

pub async fn start_session_state_machine_run(
    State(state): State<HttpAppState>,
    Path(session_id): Path<String>,
    headers: HeaderMap,
    _uri: OriginalUri,
    Json(body): Json<StartSessionStateMachineRunRequest>,
) -> Response {
    let caller_bot_id = match authenticated_bot_from_headers(&state, &headers).await {
        Ok(bot_id) => bot_id,
        Err(error) => return error.into_response(),
    };
    // §15.83 S2 (spec §8.5, 拍板A): the run-submission route PARALLELY
    // accepts the server-side Human identity chain — a Human-triggered
    // caller-aware run carries its instance-association template. The
    // trusted subject is exactly the identity extractor's derivation
    // (never the body); Bot-only submissions keep None and the run
    // executes caller-closed. The runtime stamps the created run id and
    // the scope facts; the composition's registrar owns the only identity
    // material.
    let now_ms = bcs_protocol::now_ms() as i64;
    let caller_association = match &state.caller_ingress_source {
        Some(source) => source.extract_caller_request(&headers, now_ms).await.ok().map(|request| {
            bcs_service_api::port::OrchestrationInstanceAssociation {
                workflow_run_id: String::new(), environment: state.manifest_env.clone(),
                group_id: String::new(), session_id: session_id.clone(),
                message_turn_id: String::new(), history_cutoff_seq: 0,
                // Run-budget fact, not an identity window: the association is
                // bounded by the instance budget so the lineage ledger ages out.
                expires_at_ms: now_ms + 86400000, ingress: request.ingress, now_ms,
            }
        }),
        None => None,
    };
    if let Err(error) =
        reject_judge_yaml_when_unavailable(&state, &body.definition_yaml, "definition_yaml")
    {
        return error.into_response();
    }
    let opening_message = match body.opening_message {
        Some(opening_message) => match serde_json::from_value::<OpeningMessage>(opening_message) {
            Ok(opening_message) => Some(opening_message),
            Err(error) => return invalid_opening_message_response(error.to_string()),
        },
        None => None,
    };
    match state
        .services
        .collaboration_runtime
        .start_session_state_machine_run(StartSessionStateMachineRunCommand {
            session_id,
            caller_bot_id,
            definition_yaml: body.definition_yaml,
            participant_bindings: body.participant_bindings,
            opening_message,
            input: body.input,
            judge_available: state.judge_enabled,
            caller_association,
        })
        .await
    {
        Ok(outcome) => (StatusCode::ACCEPTED, Json(outcome.view)).into_response(),
        Err(error) => collaboration_error_to_response(error),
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
    // A driver Bot can cancel a Run it created even when that Run contains
    // HumanInput (and therefore the human-access check would reject a Bot
    // token). The creator check is the server-side authority for this path;
    // every other caller still goes through `..._with_access`.
    let authenticated_bot = authenticated_bot_from_headers(&state, &headers).await.ok();
    let bot_owns_run = match authenticated_bot.as_deref() {
        Some(bot_id) => state
            .services
            .collaboration_runtime
            .get_state_machine_run(&run_id)
            .await
            .ok()
            .flatten()
            .is_some_and(|view| view.run.created_by.as_deref() == Some(bot_id)),
        None => false,
    };
    let cancelled = if bot_owns_run {
        state
            .services
            .collaboration_runtime
            .cancel_state_machine_run(CancelStateMachineRunCommand {
                run_id,
                reason: body.reason,
            })
            .await
    } else {
        state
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
    };
    match cancelled {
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
        Json(serde_json::json!({
            "error": code,
            "message": error.to_string()
        })),
    )
        .into_response()
}

fn invalid_opening_message_response(message: String) -> Response {
    (
        StatusCode::BAD_REQUEST,
        Json(serde_json::json!({
            "error": "invalid_opening_message",
            "message": message,
        })),
    )
        .into_response()
}
