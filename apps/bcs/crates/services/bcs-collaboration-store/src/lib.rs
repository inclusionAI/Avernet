pub mod draft;
use std::{
    collections::{BTreeMap, BTreeSet},
    sync::Arc,
};

use async_trait::async_trait;
use bcs_db_api::{
    DbError, DbPlugin, DbRow, DbSqlFlavor, DbStatement, DbTransactionParam, DbTransactionStep,
    DbTransactionStepResult, DbValue, db_get_column, db_get_column_opt,
};
use bcs_domain::{
    CollaborationDefinition, CollaborationDefinitionRef, GroupRuntimeBinding,
    OpeningMessage, ResolvedParticipantBinding, RuntimeParticipantBinding,
    StateMachineDeliveryCorrelation, StateMachineNodeRun, StateMachineNodeStatus, StateMachineRun,
    StateMachineRunStatus,
};
use bcs_event_store::{EventAppendTransactionPlan, MemoryEventStore};
use bcs_service_api::port::repo::{
    StateMachineEventfulTransition, StateMachineExecutionPlanSnapshot, StateMachineRunSnapshot,
    TerminateStateMachineRun,
};
use bcs_service_api::{
    CollaborationDefinitionRecord, CollaborationEventRecord, CollaborationEventRepoPort,
    CollaborationTemplateEntry, CollaborationTemplateRepoPort, GroupRuntimeBindingRepoPort,
    CreateStateMachineRerun, CreateStateMachineRerunOutcome, MarkHumanNodeRunningCommand,
    ServiceError, ServiceResult, SessionRepoPort, StateMachineDefinitionRepoPort,
    FailStateMachineNodeAttempt, StateMachineFailureGuard, StateMachineFailureAction, StateMachineNodeAttemptFailure,
    StateMachineRunRepoPort, StateMachineDispatchPayload, StateMachineDispatchCheckpoint, StateMachineDispatchClaim, StateMachineDispatchResult,
};
use sha2::{Digest, Sha256};
use tokio::sync::RwLock;

mod judge;
mod history;
use bcs_service_api::port::repo::collaboration_history::*;
mod opening;
mod dispatch;
mod publication;
mod terminal_im;
mod recovery_gap;
mod terminal_cleanup;
mod branch_skip;
mod definitions;
mod memory_runs;
mod sql_correlations;
mod sql_create;
mod sql_events;
mod sql_runs;
mod templates;
mod terminal;
mod run_result_delivery;
pub use templates::DbCollaborationTemplateRepo;

const CURRENT_GROUP_VERSION_SENTINEL: i32 = 2_147_483_647;
const RUN_OPENING_MESSAGE_OVERRIDE_PARAM_INDEX: usize = 13;
const SM_RUN_SELECT_COLS: &str = "run_id, root_run_id, rerun_of, definition_id, \
    definition_version, group_id, group_version, session_id, session_activation_count, \
    created_by, status, input_json, opening_message_override_json, output_text, error_message, \
    created_at_ms, updated_at_ms, completed_at_ms";
const SM_NODE_SELECT_COLS: &str = "run_id, node_id, status, attempt, node_timeout_ms, \
    timeout_deadline_ms, max_attempts, assignee_bot_id, outcome, responded_by, \
    delivery_request_id, bot_delivery_run_id, artifact_text, error_message, \
    started_at_ms, completed_at_ms";
const SM_CORRELATION_SELECT_COLS: &str = "state_machine_run_id, node_id, attempt, \
    assignee_bot_id, delivery_request_id, bot_delivery_run_id";

fn validate_snapshot_envelope(
    definition: &CollaborationDefinition,
    execution_plan: Option<&StateMachineExecutionPlanSnapshot>,
) -> ServiceResult<()> {
    let v2 = matches!(&definition.runtime,
        bcs_domain::CollaborationRuntimeDefinition::StateMachine(machine) if machine.version == 2);
    if v2 != execution_plan.is_some() {
        return Err(ServiceError::InternalError(
            "v2 snapshot requires an execution plan; v1 snapshot must omit it".into(),
        ));
    }
    if let Some(snapshot) = execution_plan {
        if snapshot.compiler_version.is_empty()
            || snapshot.compiler_version != snapshot.plan.compiler_version
            || snapshot.content_hash.len() != 64
            || !snapshot.content_hash.bytes().all(|byte| byte.is_ascii_hexdigit())
        {
            return Err(ServiceError::InternalError("invalid execution plan snapshot envelope".into()));
        }
    }
    Ok(())
}

fn snapshot_column(row: &DbRow, column: &str) -> ServiceResult<Option<String>> {
    db_get_column_opt(row, column)
        .map_err(|error| ServiceError::InternalError(format!("snapshot {column}: {error}")))
}

#[derive(Debug, Default, Clone)]
struct StoreInner {
    history_messages: BTreeMap<String, StateMachineHistoryCheckpoint>,
    repaired_history_runs: BTreeSet<String>,
    definitions: BTreeMap<(String, i32), CollaborationDefinition>,
    definition_sources: BTreeMap<(String, i32), DefinitionSourceRecord>,
    run_snapshots: BTreeMap<String, StateMachineRunSnapshot>,
    run_resolved_participant_bindings:
        BTreeMap<String, BTreeMap<String, ResolvedParticipantBinding>>,
    bindings: BTreeMap<String, GroupRuntimeBinding>,
    runs: BTreeMap<String, StateMachineRun>,
    nodes: BTreeMap<(String, String), StateMachineNodeRun>,
    openings: BTreeMap<String, bcs_service_api::StateMachineOpeningCheckpoint>,
    dispatches: BTreeMap<String, StateMachineDispatchCheckpoint>,
    publications: BTreeMap<String, bcs_service_api::StateMachineChatResultCheckpoint>,
    run_results: BTreeMap<String, run_result_delivery::Saved>,
    human_timeouts: BTreeSet<(String, String)>,
    startup_failures: BTreeMap<String, bcs_service_api::StateMachineStartupFailure>,
    terminal_notifications: BTreeMap<String, bcs_service_api::StateMachineTerminalImCheckpoint>,
    judge_leases: BTreeMap<(String, String), judge::JudgeLease>,
    node_failure_actions: BTreeMap<(String, String), StateMachineFailureAction>,
    correlations: BTreeMap<String, StateMachineDeliveryCorrelation>,
    correlation_aliases: BTreeMap<String, String>,
    events: Vec<CollaborationEventRecord>,
}

#[derive(Debug, Clone)]
struct DefinitionSourceRecord {
    source_format: String,
    yaml_text: Option<String>,
    content_hash: String,
}

#[derive(Default, Clone)]
pub struct MemoryCollaborationStore {
    inner: Arc<RwLock<StoreInner>>,
    event_store: Option<Arc<MemoryEventStore>>,
    session_repo: Option<Arc<dyn SessionRepoPort>>,
}

impl MemoryCollaborationStore {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn with_event_store(mut self, event_store: Arc<MemoryEventStore>) -> Self {
        self.event_store = Some(event_store);
        self
    }

    pub fn with_session_repo(mut self, session_repo: Arc<dyn SessionRepoPort>) -> Self {
        self.session_repo = Some(session_repo);
        self
    }
}

#[async_trait]
impl CollaborationEventRepoPort for MemoryCollaborationStore {
    async fn append_event(
        &self,
        state_machine_run_id: &str,
        node_id: Option<&str>,
        attempt: Option<i32>,
        event_type: &str,
        payload: serde_json::Value,
        created_at: u64,
    ) -> ServiceResult<()> {
        let mut inner = self.inner.write().await;
        inner.events.push(CollaborationEventRecord {
            state_machine_run_id: state_machine_run_id.to_string(),
            node_id: node_id.map(str::to_string),
            attempt,
            event_type: event_type.to_string(),
            payload,
            created_at,
        });
        Ok(())
    }

    async fn list_events_by_run_and_type(
        &self,
        state_machine_run_id: &str,
        event_type: &str,
    ) -> ServiceResult<Vec<CollaborationEventRecord>> {
        let inner = self.inner.read().await;
        Ok(inner
            .events
            .iter()
            .filter(|event| {
                event.state_machine_run_id == state_machine_run_id && event.event_type == event_type
            })
            .cloned()
            .collect())
    }

    async fn list_events_by_run_node_and_type(
        &self,
        state_machine_run_id: &str,
        node_id: &str,
        event_type: &str,
    ) -> ServiceResult<Vec<CollaborationEventRecord>> {
        let inner = self.inner.read().await;
        Ok(inner
            .events
            .iter()
            .filter(|event| {
                event.state_machine_run_id == state_machine_run_id
                    && event.node_id.as_deref() == Some(node_id)
                    && event.event_type == event_type
            })
            .cloned()
            .collect())
    }
}

fn state_machine_transition_events(
    transition: &StateMachineEventfulTransition,
) -> Vec<bcs_service_api::port::repo::AppendEventRecord> {
    match transition {
        StateMachineEventfulTransition::TerminateRun(command) => command.event.iter().cloned().collect(),
        StateMachineEventfulTransition::AcceptHistory(command) => command.event.iter().cloned().collect(),
        StateMachineEventfulTransition::FinishJudge(command) => command.event.iter().cloned().collect(),
        StateMachineEventfulTransition::StartRun { events, .. } => events.clone(),
        StateMachineEventfulTransition::StartBotNode { event, .. }
        | StateMachineEventfulTransition::StartHumanNode { event, .. }
        | StateMachineEventfulTransition::CompleteNode { event, .. }
        | StateMachineEventfulTransition::ScheduleNodeRetry { event, .. }
        | StateMachineEventfulTransition::CompleteRun { event, .. } => vec![event.clone()],
    }
}

#[derive(Clone)]
pub struct MySqlCollaborationStore {
    db: Arc<dyn DbPlugin>,
    env: String,
    flavor: DbSqlFlavor,
}

impl MySqlCollaborationStore {
    pub fn new(db: Arc<dyn DbPlugin>, env: String) -> Self {
        Self {
            db,
            env,
            flavor: DbSqlFlavor::Mysql,
        }
    }

    pub fn sqlite(db: Arc<dyn DbPlugin>, env: String) -> Self {
        Self {
            db,
            env,
            flavor: DbSqlFlavor::Sqlite,
        }
    }
}

fn definition_json(definition: &CollaborationDefinition) -> ServiceResult<String> {
    serde_json::to_string(definition)
        .map_err(|error| ServiceError::InternalError(format!("definition serialize: {error}")))
}

fn sha256_hex(bytes: &[u8]) -> String {
    hex::encode(Sha256::digest(bytes))
}

fn definition_conflict_error(
    definition_id: &str,
    version: i32,
    existing_hash: &str,
    incoming_hash: &str,
) -> ServiceError {
    ServiceError::Conflict(format!(
        "CollaborationDefinition '{}@{}' already exists with different content \
         (existing_hash={}, incoming_hash={})",
        definition_id,
        version,
        short_hash(existing_hash),
        short_hash(incoming_hash)
    ))
}

fn short_hash(value: &str) -> &str {
    value.get(..16).unwrap_or(value)
}

fn current_millis() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|duration| duration.as_millis() as u64)
        .unwrap_or(0)
}

fn optional_u64_value(value: Option<u64>) -> DbValue {
    value.map(DbValue::from).unwrap_or(DbValue::Null)
}

fn row_to_state_machine_run(row: DbRow) -> ServiceResult<StateMachineRun> {
    let status_raw: String = db_get_column(&row, "status")
        .map_err(|error| ServiceError::InternalError(format!("run status: {error}")))?;
    Ok(StateMachineRun {
        run_id: db_string(&row, "run_id")?,
        root_run_id: db_optional_string(&row, "root_run_id")?,
        rerun_of: db_optional_string(&row, "rerun_of")?,
        definition_id: db_string(&row, "definition_id")?,
        definition_version: db_i32(&row, "definition_version")?,
        group_id: db_string(&row, "group_id")?,
        group_version: db_i32(&row, "group_version")?,
        session_id: db_string(&row, "session_id")?,
        session_activation_count: db_optional_i32(&row, "session_activation_count")?,
        created_by: db_optional_string(&row, "created_by")?,
        status: parse_run_status(&status_raw)?,
        input: db_json(&row, "input_json")?.unwrap_or(serde_json::Value::Null),
        opening_message_override: db_opening_message_override(&row)?,
        output: db_optional_string(&row, "output_text")?,
        error: db_optional_string(&row, "error_message")?,
        created_at: db_u64(&row, "created_at_ms")?,
        updated_at: db_u64(&row, "updated_at_ms")?,
        completed_at: db_optional_u64(&row, "completed_at_ms")?,
    })
}

fn row_to_state_machine_node_run(row: DbRow) -> ServiceResult<StateMachineNodeRun> {
    let status_raw: String = db_get_column(&row, "status")
        .map_err(|error| ServiceError::InternalError(format!("node status: {error}")))?;
    Ok(StateMachineNodeRun {
        run_id: db_string(&row, "run_id")?,
        node_id: db_string(&row, "node_id")?,
        status: parse_node_status(&status_raw)?,
        attempt: db_i32(&row, "attempt")?,
        node_timeout_ms: db_optional_u64(&row, "node_timeout_ms")?,
        timeout_deadline_ms: db_optional_u64(&row, "timeout_deadline_ms")?,
        max_attempts: db_i32(&row, "max_attempts")?,
        assignee_bot_id: db_assignee_bot_id(&row)?,
        outcome: db_optional_string(&row, "outcome")?,
        responded_by: db_optional_string(&row, "responded_by")?,
        delivery_request_id: db_optional_string(&row, "delivery_request_id")?,
        bot_delivery_run_id: db_optional_string(&row, "bot_delivery_run_id")?,
        artifact_text: db_optional_string(&row, "artifact_text")?,
        error: db_optional_string(&row, "error_message")?,
        started_at: db_optional_u64(&row, "started_at_ms")?,
        completed_at: db_optional_u64(&row, "completed_at_ms")?,
    })
}

fn row_to_delivery_correlation(row: DbRow) -> ServiceResult<StateMachineDeliveryCorrelation> {
    Ok(StateMachineDeliveryCorrelation {
        state_machine_run_id: db_string(&row, "state_machine_run_id")?,
        node_id: db_string(&row, "node_id")?,
        attempt: db_i32(&row, "attempt")?,
        assignee_bot_id: db_string(&row, "assignee_bot_id")?,
        delivery_request_id: db_string(&row, "delivery_request_id")?,
        bot_delivery_run_id: db_optional_string(&row, "bot_delivery_run_id")?,
    })
}

fn row_to_collaboration_event(row: DbRow) -> ServiceResult<CollaborationEventRecord> {
    Ok(CollaborationEventRecord {
        state_machine_run_id: db_string(&row, "state_machine_run_id")?,
        node_id: db_optional_string(&row, "node_id")?,
        attempt: db_optional_i32(&row, "attempt")?,
        event_type: db_string(&row, "event_type")?,
        payload: db_json(&row, "payload_json")?.unwrap_or(serde_json::Value::Null),
        created_at: db_u64(&row, "created_at_ms")?,
    })
}

fn db_string(row: &DbRow, column: &str) -> ServiceResult<String> {
    db_get_column(row, column)
        .map_err(|error| ServiceError::InternalError(format!("{column}: {error}")))
}

fn db_assignee_bot_id(row: &DbRow) -> ServiceResult<Option<String>> {
    let value = db_string(row, "assignee_bot_id")?;
    Ok((!value.is_empty()).then_some(value))
}

fn db_optional_string(row: &DbRow, column: &str) -> ServiceResult<Option<String>> {
    db_get_column_opt(row, column)
        .map_err(|error| ServiceError::InternalError(format!("{column}: {error}")))
}

fn db_i32(row: &DbRow, column: &str) -> ServiceResult<i32> {
    db_get_column(row, column)
        .map_err(|error| ServiceError::InternalError(format!("{column}: {error}")))
}

fn db_optional_i32(row: &DbRow, column: &str) -> ServiceResult<Option<i32>> {
    db_get_column_opt(row, column)
        .map_err(|error| ServiceError::InternalError(format!("{column}: {error}")))
}

fn db_u64(row: &DbRow, column: &str) -> ServiceResult<u64> {
    db_optional_u64(row, column)?
        .ok_or_else(|| ServiceError::InternalError(format!("{column}: column is missing or NULL")))
}

fn db_optional_u64(row: &DbRow, column: &str) -> ServiceResult<Option<u64>> {
    match row.get(column) {
        None | Some(DbValue::Null) => Ok(None),
        Some(value) => value.as_u64().map(Some).ok_or_else(|| {
            ServiceError::InternalError(format!("{column}: not an unsigned integer: {value:?}"))
        }),
    }
}

fn db_json(row: &DbRow, column: &str) -> ServiceResult<Option<serde_json::Value>> {
    let raw = db_optional_string(row, column)?;
    match raw {
        None => Ok(None),
        Some(value) if value.is_empty() => Ok(None),
        Some(value) => serde_json::from_str(&value)
            .map(Some)
            .map_err(|error| ServiceError::InternalError(format!("{column}: json parse: {error}"))),
    }
}

fn db_opening_message_override(row: &DbRow) -> ServiceResult<Option<OpeningMessage>> {
    match db_optional_string(row, "opening_message_override_json")? {
        None => Ok(None),
        Some(value) if value.is_empty() => Err(ServiceError::InternalError(
            "opening_message_override_json: persisted value must not be empty".to_string(),
        )),
        Some(value) => serde_json::from_str(&value).map(Some).map_err(|error| {
            ServiceError::InternalError(format!(
                "opening_message_override_json: json parse: {error}"
            ))
        }),
    }
}

fn run_status_to_str(status: StateMachineRunStatus) -> &'static str {
    match status {
        StateMachineRunStatus::Pending => "pending",
        StateMachineRunStatus::Running => "running",
        StateMachineRunStatus::Completed => "completed",
        StateMachineRunStatus::Failed => "failed",
        StateMachineRunStatus::Aborted => "aborted",
    }
}

fn parse_run_status(value: &str) -> ServiceResult<StateMachineRunStatus> {
    match value {
        "pending" => Ok(StateMachineRunStatus::Pending),
        "running" => Ok(StateMachineRunStatus::Running),
        "completed" => Ok(StateMachineRunStatus::Completed),
        "failed" => Ok(StateMachineRunStatus::Failed),
        "aborted" => Ok(StateMachineRunStatus::Aborted),
        other => Err(ServiceError::InternalError(format!(
            "unknown state machine run status: {other}"
        ))),
    }
}

fn node_status_to_str(status: StateMachineNodeStatus) -> &'static str {
    match status {
        StateMachineNodeStatus::Pending => "pending",
        StateMachineNodeStatus::Ready => "ready",
        StateMachineNodeStatus::Running => "running",
        StateMachineNodeStatus::Completed => "completed",
        StateMachineNodeStatus::Failed => "failed",
        StateMachineNodeStatus::RetryScheduled => "retry_scheduled",
        StateMachineNodeStatus::Skipped => "skipped",
    }
}

fn parse_node_status(value: &str) -> ServiceResult<StateMachineNodeStatus> {
    match value {
        "pending" => Ok(StateMachineNodeStatus::Pending),
        "ready" => Ok(StateMachineNodeStatus::Ready),
        "running" => Ok(StateMachineNodeStatus::Running),
        "completed" => Ok(StateMachineNodeStatus::Completed),
        "failed" => Ok(StateMachineNodeStatus::Failed),
        "retry_scheduled" => Ok(StateMachineNodeStatus::RetryScheduled),
        "skipped" => Ok(StateMachineNodeStatus::Skipped),
        other => Err(ServiceError::InternalError(format!(
            "unknown state machine node status: {other}"
        ))),
    }
}

fn node_mut<'a>(
    inner: &'a mut StoreInner,
    run_id: &str,
    node_id: &str,
) -> ServiceResult<&'a mut StateMachineNodeRun> {
    inner
        .nodes
        .get_mut(&(run_id.to_string(), node_id.to_string()))
        .ok_or_else(|| {
            ServiceError::InternalError(format!("state machine node not found: {run_id}/{node_id}"))
        })
}

fn retry_is_within_limit(attempt: i32, max_attempts: i32) -> bool {
    attempt >= 0 && attempt.checked_add(1).is_some_and(|next| next < max_attempts.max(1))
}

fn failure_action_name(action: StateMachineFailureAction) -> &'static str {
    match action { StateMachineFailureAction::Retry => "retry", StateMachineFailureAction::FailRun => "fail_run" }
}

fn run_is_running(inner: &StoreInner, run_id: &str) -> ServiceResult<bool> {
    let run = inner.runs.get(run_id).ok_or_else(|| {
        ServiceError::InternalError(format!("state machine run not found: {run_id}"))
    })?;
    Ok(run.status == StateMachineRunStatus::Running)
}

fn is_terminal(status: StateMachineRunStatus) -> bool {
    matches!(
        status,
        StateMachineRunStatus::Completed
            | StateMachineRunStatus::Failed
            | StateMachineRunStatus::Aborted
    )
}

#[cfg(test)]
mod tests;
