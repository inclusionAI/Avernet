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
};
use bcs_service_api::{
    CollaborationDefinitionRecord, CollaborationEventRecord, CollaborationEventRepoPort,
    CollaborationTemplateEntry, CollaborationTemplateRepoPort, GroupRuntimeBindingRepoPort,
    CreateStateMachineRerun, CreateStateMachineRerunOutcome, MarkHumanNodeRunningCommand,
    ServiceError, ServiceResult, SessionRepoPort, StateMachineDefinitionRepoPort,
    FailStateMachineNodeAttempt, StateMachineFailureAction, StateMachineNodeAttemptFailure,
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
mod run_result;
mod terminal_im;
mod recovery_gap;
mod terminal_cleanup;
mod branch_skip;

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
    run_results: BTreeMap<String, bcs_service_api::StateMachineRunResultCheckpoint>,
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
impl StateMachineDefinitionRepoPort for MemoryCollaborationStore {
    async fn upsert(&self, definition: CollaborationDefinition) -> ServiceResult<()> {
        let mut inner = self.inner.write().await;
        let key = (definition.id.clone(), definition.version);
        let incoming_json = definition_json(&definition)?;
        let incoming_hash = sha256_hex(incoming_json.as_bytes());
        if let Some(existing) = inner.definitions.get(&key) {
            let existing_json = definition_json(existing)?;
            let existing_hash = sha256_hex(existing_json.as_bytes());
            if existing_hash != incoming_hash {
                return Err(definition_conflict_error(
                    &definition.id,
                    definition.version,
                    &existing_hash,
                    &incoming_hash,
                ));
            }
            inner
                .definition_sources
                .entry(key)
                .or_insert(DefinitionSourceRecord {
                    source_format: "json".to_string(),
                    yaml_text: None,
                    content_hash: incoming_hash,
                });
            return Ok(());
        }
        inner.definitions.insert(key.clone(), definition);
        inner.definition_sources.insert(
            key,
            DefinitionSourceRecord {
                source_format: "json".to_string(),
                yaml_text: None,
                content_hash: incoming_hash,
            },
        );
        Ok(())
    }

    async fn upsert_with_source_yaml(
        &self,
        definition: CollaborationDefinition,
        source_yaml: String,
    ) -> ServiceResult<()> {
        let mut inner = self.inner.write().await;
        let key = (definition.id.clone(), definition.version);
        let incoming_json = definition_json(&definition)?;
        let incoming_hash = sha256_hex(incoming_json.as_bytes());
        if let Some(existing) = inner.definitions.get(&key) {
            let existing_json = definition_json(existing)?;
            let existing_hash = sha256_hex(existing_json.as_bytes());
            if existing_hash != incoming_hash {
                return Err(definition_conflict_error(
                    &definition.id,
                    definition.version,
                    &existing_hash,
                    &incoming_hash,
                ));
            }
            if let Some(existing_source) = inner.definition_sources.get(&key) {
                if let Some(existing_yaml) = existing_source.yaml_text.as_deref() {
                    if existing_yaml != source_yaml {
                        return Err(ServiceError::Conflict(format!(
                            "CollaborationDefinition '{}@{}' already exists with different source YAML",
                            definition.id, definition.version
                        )));
                    }
                }
            }
            inner.definition_sources.insert(
                key,
                DefinitionSourceRecord {
                    source_format: "yaml".to_string(),
                    yaml_text: Some(source_yaml),
                    content_hash: incoming_hash,
                },
            );
            return Ok(());
        }
        inner.definitions.insert(key.clone(), definition);
        inner.definition_sources.insert(
            key,
            DefinitionSourceRecord {
                source_format: "yaml".to_string(),
                yaml_text: Some(source_yaml),
                content_hash: incoming_hash,
            },
        );
        Ok(())
    }

    async fn get(&self, id: &str, version: i32) -> ServiceResult<Option<CollaborationDefinition>> {
        let inner = self.inner.read().await;
        Ok(inner.definitions.get(&(id.to_string(), version)).cloned())
    }

    async fn get_record(
        &self,
        id: &str,
        version: i32,
    ) -> ServiceResult<Option<CollaborationDefinitionRecord>> {
        let inner = self.inner.read().await;
        let key = (id.to_string(), version);
        let Some(definition) = inner.definitions.get(&key).cloned() else {
            return Ok(None);
        };
        let source = inner.definition_sources.get(&key);
        let computed_hash = if source.is_none() {
            let normalized_json = definition_json(&definition)?;
            Some(sha256_hex(normalized_json.as_bytes()))
        } else {
            None
        };
        Ok(Some(CollaborationDefinitionRecord {
            definition,
            source_format: source.map(|source| source.source_format.clone()),
            yaml_text: source.and_then(|source| source.yaml_text.clone()),
            content_hash: source
                .map(|source| source.content_hash.clone())
                .or(computed_hash),
        }))
    }

    async fn save_run_snapshot(
        &self,
        run: &StateMachineRun,
        _group_version: i32,
        definition: &CollaborationDefinition,
        resolved_participant_bindings: Option<&BTreeMap<String, ResolvedParticipantBinding>>,
        execution_plan: Option<&StateMachineExecutionPlanSnapshot>,
    ) -> ServiceResult<()> {
        validate_snapshot_envelope(definition, execution_plan)?;
        let mut inner = self.inner.write().await;
        if inner.run_snapshots.contains_key(&run.run_id) {
            return Ok(());
        }
        inner.run_snapshots.insert(run.run_id.clone(), StateMachineRunSnapshot {
            definition: definition.clone(),
            execution_plan: execution_plan.cloned(),
            resolved_participant_bindings: resolved_participant_bindings.cloned(),
        });
        if let Some(resolved) = resolved_participant_bindings {
            inner
                .run_resolved_participant_bindings
                .entry(run.run_id.clone())
                .or_insert_with(|| resolved.clone());
        }
        Ok(())
    }

    async fn get_run_snapshot(
        &self,
        run_id: &str,
    ) -> ServiceResult<Option<StateMachineRunSnapshot>> {
        let inner = self.inner.read().await;
        Ok(inner.run_snapshots.get(run_id).cloned())
    }
}

#[async_trait]
impl GroupRuntimeBindingRepoPort for MemoryCollaborationStore {
    async fn upsert(&self, binding: GroupRuntimeBinding) -> ServiceResult<()> {
        let mut inner = self.inner.write().await;
        inner.bindings.insert(binding.group_id.clone(), binding);
        Ok(())
    }

    async fn get(&self, group_id: &str) -> ServiceResult<Option<GroupRuntimeBinding>> {
        let inner = self.inner.read().await;
        Ok(inner.bindings.get(group_id).cloned())
    }

    async fn delete(&self, group_id: &str) -> ServiceResult<bool> {
        let mut inner = self.inner.write().await;
        Ok(inner.bindings.remove(group_id).is_some())
    }

    async fn bind_default_definition(
        &self,
        group_id: &str,
        group_version: i32,
        definition: Option<CollaborationDefinitionRef>,
        participant_bindings: Option<BTreeMap<String, RuntimeParticipantBinding>>,
        auto_start_on_service_invocation: bool,
    ) -> ServiceResult<()> {
        let mut inner = self.inner.write().await;
        inner.bindings.insert(
            group_id.to_string(),
            GroupRuntimeBinding {
                group_id: group_id.to_string(),
                group_version,
                default_definition: definition,
                participant_bindings: participant_bindings.unwrap_or_default(),
                auto_start_on_service_invocation,
            },
        );
        Ok(())
    }

    async fn bind_default_definition_if_current(
        &self,
        group_id: &str,
        group_version: i32,
        expected_definition: Option<CollaborationDefinitionRef>,
        definition: Option<CollaborationDefinitionRef>,
        participant_bindings: Option<BTreeMap<String, RuntimeParticipantBinding>>,
        auto_start_on_service_invocation: bool,
    ) -> ServiceResult<bool> {
        let mut inner = self.inner.write().await;
        let current_definition = inner
            .bindings
            .get(group_id)
            .and_then(|binding| binding.default_definition.clone());
        if current_definition != expected_definition {
            return Ok(false);
        }
        inner.bindings.insert(
            group_id.to_string(),
            GroupRuntimeBinding {
                group_id: group_id.to_string(),
                group_version,
                default_definition: definition,
                participant_bindings: participant_bindings.unwrap_or_default(),
                auto_start_on_service_invocation,
            },
        );
        Ok(true)
    }
}

#[async_trait]
impl StateMachineRunRepoPort for MemoryCollaborationStore {
    async fn get_node_statuses(&self, run: &str, nodes: &[String]) -> ServiceResult<BTreeMap<String, StateMachineNodeStatus>> {
        self.branch_node_statuses(run, nodes).await
    }
    async fn skip_nodes(&self, run: &str, nodes: &[String], at: u64) -> ServiceResult<bool> {
        self.skip_branch_nodes(run, nodes, at).await
    }
    async fn accept_history_message(&self, command: AcceptStateMachineHistory) -> ServiceResult<Option<StateMachineHistoryCheckpoint>> {
        let checkpoint = history::checkpoint("memory", command.payload.clone())?;
        Ok(self.commit_eventful_transition(StateMachineEventfulTransition::AcceptHistory(command)).await?.then_some(checkpoint))
    }
    async fn get_history_message(&self, id: &StateMachineHistoryIdentity) -> ServiceResult<Option<StateMachineHistoryCheckpoint>> { self.history_get(id).await }
    async fn list_history_messages_pending(&self, after: Option<&StateMachineHistoryCursor>, limit: usize) -> ServiceResult<StateMachineHistoryPage> { self.history_page(after, limit).await }
    async fn confirm_history_message(&self, checkpoint: &StateMachineHistoryCheckpoint, at: u64) -> ServiceResult<()> { self.history_confirm(checkpoint, at).await }

    async fn list_unrepaired_history_runs(&self, runs: &[String]) -> ServiceResult<Vec<String>> { self.unrepaired_history_runs(runs).await }
    async fn confirm_terminal_history_repair(&self, run: &str, at: u64) -> ServiceResult<()> { self.confirm_history_repair(run, at).await }
    async fn list_terminal_runs_for_cleanup(&self, after: Option<&str>, limit: usize) -> ServiceResult<Vec<String>> { self.terminal_cleanup_candidates(after, limit).await }
    async fn cleanup_terminal_run_checkpoints(&self, run: &str, limit: usize) -> ServiceResult<usize> { self.cleanup_terminal_work(run, limit).await }
    async fn fail_missing_startup(&self, command: bcs_service_api::FailStateMachineStartup) -> ServiceResult<bool> { self.fail_startup_gap(command).await }
    async fn get_startup_failure(&self, run: &str) -> ServiceResult<Option<bcs_service_api::StateMachineStartupFailure>> { self.startup_failure(run).await }
    async fn fail_missing_dispatch(&self, run: &str, node: &str, attempt: i32, now: u64) -> ServiceResult<bool> { self.fail_dispatch_gap(run, node, attempt, now).await }

    async fn save_terminal_im(&self, payload: bcs_service_api::StateMachineTerminalImPayload) -> ServiceResult<bool> { self.save_terminal_notification(payload).await }
    async fn get_terminal_im(&self, run: &str) -> ServiceResult<Option<bcs_service_api::StateMachineTerminalImCheckpoint>> { self.get_terminal_notification(run).await }
    async fn list_terminal_im_pending(&self, after: Option<&str>, limit: usize) -> ServiceResult<Vec<String>> { self.list_terminal_notifications(after, limit).await }
    async fn claim_terminal_im(&self, run: &str, owner: String, now: u64, until: u64) -> ServiceResult<Option<bcs_service_api::StateMachineTerminalImClaim>> { self.claim_terminal_notification(run, owner, now, until).await }
    async fn update_terminal_im_progress(&self, claim: &bcs_service_api::StateMachineTerminalImClaim, expected: bcs_service_api::StateMachineTerminalImProgress, next: bcs_service_api::StateMachineTerminalImProgress, now: u64) -> ServiceResult<bool> { self.update_terminal_notification(claim, expected, next, now).await }
    async fn release_terminal_im(&self, claim: &bcs_service_api::StateMachineTerminalImClaim) -> ServiceResult<bool> { self.release_terminal_notification(claim).await }
    async fn supersede_terminal_im(&self, run: &str) -> ServiceResult<bool> { self.supersede_terminal_notification(run).await }

    async fn save_chat_result(&self, payload: bcs_service_api::StateMachineChatResultPayload) -> ServiceResult<bool> { self.save_publication(payload).await }
    async fn get_chat_result(&self, run: &str) -> ServiceResult<Option<bcs_service_api::StateMachineChatResultCheckpoint>> { self.get_publication(run).await }
    async fn claim_chat_result(&self, run: &str, owner: String, now: u64, until: u64) -> ServiceResult<Option<bcs_service_api::StateMachineChatResultClaim>> { self.claim_publication(run, owner, now, until).await }
    async fn begin_chat_result_send(&self, claim: &bcs_service_api::StateMachineChatResultClaim, now: u64) -> ServiceResult<bool> { self.begin_publication(claim, now).await }
    async fn finish_chat_result(&self, claim: &bcs_service_api::StateMachineChatResultClaim, outcome: bcs_service_api::StateMachineChatResultOutcome, now: u64) -> ServiceResult<bool> { self.finish_publication(claim, outcome, now).await }
    async fn expire_chat_result(&self, run: &str, now: u64) -> ServiceResult<bool> { self.expire_publication(run, now).await }
    async fn release_chat_result(&self, claim: &bcs_service_api::StateMachineChatResultClaim) -> ServiceResult<bool> { self.release_publication(claim).await }

    async fn get_run_result(&self, run: &str) -> ServiceResult<Option<bcs_service_api::StateMachineRunResultCheckpoint>> { self.run_result_get(run).await }
    async fn list_run_results_pending(&self, after: Option<&str>, limit: usize) -> ServiceResult<Vec<String>> { self.run_result_list_pending(after, limit).await }
    async fn claim_run_result(&self, run: &str, owner: String, now: u64, until: u64) -> ServiceResult<Option<bcs_service_api::StateMachineRunResultClaim>> { self.run_result_claim(run, owner, now, until).await }
    async fn finish_run_result(&self, claim: &bcs_service_api::StateMachineRunResultClaim, outcome: bcs_service_api::StateMachineRunResultOutcome, now: u64) -> ServiceResult<bool> { self.run_result_finish(claim, outcome, now).await }
    async fn release_run_result(&self, claim: &bcs_service_api::StateMachineRunResultClaim) -> ServiceResult<bool> { self.run_result_release(claim).await }

    async fn save_node_dispatch(&self, payload: StateMachineDispatchPayload) -> ServiceResult<bool> { self.save_dispatch(payload).await }
    async fn get_node_dispatch(&self, run: &str, node: &str, attempt: i32) -> ServiceResult<Option<StateMachineDispatchCheckpoint>> { self.get_dispatch(run, node, attempt).await }
    async fn claim_node_dispatch(&self, run: &str, node: &str, attempt: i32, owner: String, now: u64, until: u64) -> ServiceResult<Option<StateMachineDispatchClaim>> { self.claim_dispatch(run, node, attempt, owner, now, until).await }
    async fn begin_node_dispatch_send(&self, claim: &StateMachineDispatchClaim, now: u64) -> ServiceResult<bool> { self.begin_dispatch_send(claim, now).await }
    async fn finish_node_dispatch(&self, claim: &StateMachineDispatchClaim, result: StateMachineDispatchResult, now: u64) -> ServiceResult<bool> { self.finish_dispatch(claim, result, now).await }
    async fn expire_node_dispatch(&self, command: FailStateMachineNodeAttempt) -> ServiceResult<bool> { self.expire_dispatch(command).await }
    async fn release_node_dispatch(&self, claim: &StateMachineDispatchClaim) -> ServiceResult<bool> { self.release_dispatch(claim).await }
    async fn supersede_inactive_node_dispatches(&self, run: &str) -> ServiceResult<()> { self.supersede_dispatches(run).await }

    async fn save_run_opening(&self, payload: bcs_service_api::StateMachineOpeningPayload) -> ServiceResult<bool> {
        self.save_opening(payload).await
    }
    async fn get_run_opening(&self, run: &str) -> ServiceResult<Option<bcs_service_api::StateMachineOpeningCheckpoint>> {
        self.get_opening(run).await
    }
    async fn mark_run_opening_delivered(&self, run: &str, at: u64) -> ServiceResult<bool> {
        self.deliver_opening(run, at).await
    }

    async fn begin_node_judging(&self, run: &str, node: &str, attempt: i32, artifact: String, responder: Option<String>) -> ServiceResult<bool> {
        self.begin_judging(run, node, attempt, artifact, responder).await
    }
    async fn claim_node_judging(&self, run: &str, node: &str, attempt: i32, owner: String, now: u64, until: u64) -> ServiceResult<Option<bcs_service_api::StateMachineJudgeClaim>> {
        self.claim_judging(run, node, attempt, owner, now, until).await
    }
    async fn release_node_judging(&self, claim: &bcs_service_api::StateMachineJudgeClaim) -> ServiceResult<bool> {
        self.release_judging(claim).await
    }

    async fn commit_eventful_transition(
        &self,
        transition: StateMachineEventfulTransition,
    ) -> ServiceResult<bool> {
        let mut inner = self.inner.write().await;
        let mut candidate = inner.clone();
        if !apply_memory_state_machine_transition(&mut candidate, &transition)? {
            return Ok(false);
        }
        let events = state_machine_transition_events(&transition);
        if events.is_empty() {
            *inner = candidate;
            return Ok(true);
        }
        let event_store = self.event_store.as_ref().ok_or_else(|| ServiceError::InvalidOperation {
            message: "Eventful Memory state-machine transition requires the shared Memory Event Store".into(), request_id: None,
        })?;
        event_store
            .commit_business_mutations(&events, || {
                *inner = candidate;
                Ok(())
            })
            .await
            .map_err(|error| ServiceError::InternalError(error.to_string()))?;
        Ok(true)
    }

    async fn create_run(
        &self,
        run: StateMachineRun,
        nodes: Vec<StateMachineNodeRun>,
    ) -> ServiceResult<()> {
        let mut inner = self.inner.write().await;
        let run_id = run.run_id.clone();
        inner.runs.insert(run_id.clone(), run);
        for node in nodes {
            inner
                .nodes
                .insert((run_id.clone(), node.node_id.clone()), node);
        }
        Ok(())
    }

    async fn create_run_if_session_idle(
        &self,
        run: StateMachineRun,
        nodes: Vec<StateMachineNodeRun>,
    ) -> ServiceResult<bool> {
        let mut inner = self.inner.write().await;
        if inner.runs.values().any(|existing| {
            existing.session_id == run.session_id
                && matches!(
                    existing.status,
                    StateMachineRunStatus::Pending | StateMachineRunStatus::Running
                )
        }) {
            return Ok(false);
        }
        let run_id = run.run_id.clone();
        inner.runs.insert(run_id.clone(), run);
        for node in nodes {
            inner
                .nodes
                .insert((run_id.clone(), node.node_id.clone()), node);
        }
        Ok(true)
    }

    async fn create_rerun_if_session_idle(
        &self,
        command: CreateStateMachineRerun,
    ) -> ServiceResult<CreateStateMachineRerunOutcome> {
        let mut inner = self.inner.write().await;
        if let Some(existing) = inner
            .runs
            .values()
            .find(|run| run.rerun_of.as_deref() == Some(command.source_run_id.as_str()))
            .cloned()
        {
            return Ok(CreateStateMachineRerunOutcome::Existing(existing));
        }
        let Some(source) = inner.runs.get(&command.source_run_id) else {
            return Ok(CreateStateMachineRerunOutcome::Conflict);
        };
        let opening_message_override = source.opening_message_override.clone();
        if source.status != StateMachineRunStatus::Failed
            || source.session_id != command.run.session_id
            || inner.runs.values().any(|run| {
                run.session_id == command.run.session_id
                    && matches!(
                        run.status,
                        StateMachineRunStatus::Pending | StateMachineRunStatus::Running
                    )
            })
        {
            return Ok(CreateStateMachineRerunOutcome::Conflict);
        }
        let Some(snapshot) = inner
            .run_snapshots
            .get(&command.source_run_id)
            .cloned()
        else {
            return Err(ServiceError::InvalidOperation {
                message: "source state-machine Run has no immutable snapshot".to_string(),
                request_id: None,
            });
        };
        let resolved_bindings = inner
            .run_resolved_participant_bindings
            .get(&command.source_run_id)
            .cloned();
        if command.reactivate_service_session {
            let session_repo = self.session_repo.as_ref().ok_or_else(|| {
                ServiceError::InvalidOperation {
                    message: "Memory state-machine rerun requires a Session Repo".to_string(),
                    request_id: None,
                }
            })?;
            let Some(expected_activation_count) = command
                .run
                .session_activation_count
                .and_then(|activation_count| activation_count.checked_sub(1))
            else {
                return Ok(CreateStateMachineRerunOutcome::Conflict);
            };
            let Some(session) = session_repo
                .reactivate_if_completed_activation(
                    &command.run.session_id,
                    expected_activation_count,
                    Some(command.run.input.clone()),
                )
                .await?
            else {
                return Ok(CreateStateMachineRerunOutcome::Conflict);
            };
            debug_assert_eq!(
                Some(session.activation_count),
                command.run.session_activation_count
            );
        }
        let run_id = command.run.run_id.clone();
        let mut run = command.run;
        run.opening_message_override = opening_message_override;
        inner.run_snapshots.insert(run_id.clone(), snapshot);
        if let Some(resolved_bindings) = resolved_bindings {
            inner
                .run_resolved_participant_bindings
                .insert(run_id.clone(), resolved_bindings);
        }
        inner.runs.insert(run_id.clone(), run);
        for node in command.nodes {
            inner
                .nodes
                .insert((run_id.clone(), node.node_id.clone()), node);
        }
        Ok(CreateStateMachineRerunOutcome::Created)
    }

    async fn get_direct_rerun(
        &self,
        source_run_id: &str,
    ) -> ServiceResult<Option<StateMachineRun>> {
        let inner = self.inner.read().await;
        Ok(inner
            .runs
            .values()
            .find(|run| run.rerun_of.as_deref() == Some(source_run_id))
            .cloned())
    }

    async fn get_run(&self, run_id: &str) -> ServiceResult<Option<StateMachineRun>> {
        let inner = self.inner.read().await;
        Ok(inner.runs.get(run_id).cloned())
    }

    async fn list_running_runs(&self, after_run_id: Option<&str>, limit: usize) -> ServiceResult<Vec<StateMachineRun>> {
        let inner = self.inner.read().await;
        Ok(inner.runs.range::<str, _>((
            after_run_id.map_or(std::ops::Bound::Unbounded, std::ops::Bound::Excluded),
            std::ops::Bound::Unbounded,
        )).filter(|(_, run)| run.status == StateMachineRunStatus::Running)
            .take(limit).map(|(_, run)| run.clone()).collect())
    }

    async fn list_pending_runs(&self, after_run_id: Option<&str>, limit: usize) -> ServiceResult<Vec<StateMachineRun>> {
        let inner = self.inner.read().await;
        Ok(inner.runs.range::<str, _>((
            after_run_id.map_or(std::ops::Bound::Unbounded, std::ops::Bound::Excluded),
            std::ops::Bound::Unbounded,
        )).filter(|(_, run)| run.status == StateMachineRunStatus::Pending)
            .take(limit).map(|(_, run)| run.clone()).collect())
    }

    async fn get_run_by_session_id(
        &self,
        session_id: &str,
    ) -> ServiceResult<Option<StateMachineRun>> {
        let inner = self.inner.read().await;
        Ok(inner
            .runs
            .values()
            .filter(|run| run.session_id == session_id)
            .max_by_key(|run| run.created_at)
            .cloned())
    }

    async fn list_runs_by_session_id(
        &self,
        session_id: &str,
    ) -> ServiceResult<Vec<StateMachineRun>> {
        let inner = self.inner.read().await;
        let mut runs = inner
            .runs
            .values()
            .filter(|run| run.session_id == session_id)
            .cloned()
            .collect::<Vec<_>>();
        runs.sort_by(|left, right| {
            right
                .created_at
                .cmp(&left.created_at)
                .then_with(|| right.run_id.cmp(&left.run_id))
        });
        Ok(runs)
    }

    async fn list_node_runs(&self, run_id: &str) -> ServiceResult<Vec<StateMachineNodeRun>> {
        let inner = self.inner.read().await;
        let mut nodes = inner
            .nodes
            .iter()
            .filter_map(|((node_run_id, _), node)| {
                if node_run_id == run_id {
                    Some(node.clone())
                } else {
                    None
                }
            })
            .collect::<Vec<_>>();
        nodes.sort_by(|left, right| left.node_id.cmp(&right.node_id));
        Ok(nodes)
    }

    async fn get_node_run(
        &self,
        run_id: &str,
        node_id: &str,
    ) -> ServiceResult<Option<StateMachineNodeRun>> {
        let inner = self.inner.read().await;
        Ok(inner
            .nodes
            .get(&(run_id.to_string(), node_id.to_string()))
            .cloned())
    }

    async fn mark_node_running(
        &self,
        run_id: &str,
        node_id: &str,
        attempt: i32,
        delivery_request_id: String,
        started_at: u64,
    ) -> ServiceResult<()> {
        let mut inner = self.inner.write().await;
        let node = node_mut(&mut inner, run_id, node_id)?;
        node.status = StateMachineNodeStatus::Running;
        node.attempt = attempt;
        node.delivery_request_id = Some(delivery_request_id);
        node.outcome = None;
        node.responded_by = None;
        node.started_at = Some(started_at);
        node.artifact_text = None;
        node.error = None;
        node.completed_at = None;
        node.timeout_deadline_ms = node
            .node_timeout_ms
            .map(|timeout_ms| started_at.saturating_add(timeout_ms));
        inner.node_failure_actions.remove(&(run_id.to_string(), node_id.to_string()));
        Ok(())
    }

    async fn mark_node_running_if_run_active(
        &self,
        run_id: &str,
        node_id: &str,
        attempt: i32,
        delivery_request_id: String,
        started_at: u64,
    ) -> ServiceResult<bool> {
        let mut inner = self.inner.write().await;
        if !run_is_running(&inner, run_id)? {
            return Ok(false);
        }
        let node = node_mut(&mut inner, run_id, node_id)?;
        if !matches!(
            node.status,
            StateMachineNodeStatus::Pending
                | StateMachineNodeStatus::Ready
                | StateMachineNodeStatus::RetryScheduled
        ) || node.attempt != attempt
        {
            return Ok(false);
        }
        node.status = StateMachineNodeStatus::Running;
        node.delivery_request_id = Some(delivery_request_id);
        node.outcome = None;
        node.responded_by = None;
        node.started_at = Some(started_at);
        node.artifact_text = None;
        node.error = None;
        node.completed_at = None;
        node.timeout_deadline_ms = node
            .node_timeout_ms
            .map(|timeout_ms| started_at.saturating_add(timeout_ms));
        Ok(true)
    }

    async fn complete_node_attempt(
        &self,
        run_id: &str,
        node_id: &str,
        attempt: i32,
        outcome: String,
        artifact_text: String,
        responded_by: Option<String>,
        completed_at: u64,
    ) -> ServiceResult<bool> {
        let mut inner = self.inner.write().await;
        if !run_is_running(&inner, run_id)? {
            return Ok(false);
        }
        if judge::is_judging(&inner, run_id, node_id, attempt) { return Ok(false); }
        let node = node_mut(&mut inner, run_id, node_id)?;
        if node.status != StateMachineNodeStatus::Running || node.attempt != attempt {
            return Ok(false);
        }
        node.status = StateMachineNodeStatus::Completed;
        node.outcome = Some(outcome);
        node.responded_by = responded_by;
        node.artifact_text = Some(artifact_text);
        node.error = None;
        node.completed_at = Some(completed_at);
        node.timeout_deadline_ms = None;
        Ok(true)
    }

    async fn mark_human_node_running_if_run_active(
        &self,
        command: MarkHumanNodeRunningCommand,
    ) -> ServiceResult<bool> {
        let mut inner = self.inner.write().await;
        if !run_is_running(&inner, &command.run_id)? {
            return Ok(false);
        }
        let node = node_mut(&mut inner, &command.run_id, &command.node_id)?;
        if !matches!(
            node.status,
            StateMachineNodeStatus::Pending | StateMachineNodeStatus::Ready
        ) || node.attempt != command.attempt
        {
            return Ok(false);
        }
        node.status = StateMachineNodeStatus::Running;
        node.assignee_bot_id = None;
        node.delivery_request_id = None;
        node.bot_delivery_run_id = None;
        node.outcome = None;
        node.responded_by = None;
        node.artifact_text = None;
        node.error = None;
        node.started_at = Some(command.started_at_ms);
        node.completed_at = None;
        node.timeout_deadline_ms = Some(command.timeout_deadline_ms);
        Ok(true)
    }

    async fn record_node_artifact_if_running(
        &self,
        run_id: &str,
        node_id: &str,
        attempt: i32,
        artifact_text: String,
    ) -> ServiceResult<bool> {
        let mut inner = self.inner.write().await;
        if !run_is_running(&inner, run_id)? {
            return Ok(false);
        }
        if judge::is_judging(&inner, run_id, node_id, attempt) { return Ok(false); }
        let node = node_mut(&mut inner, run_id, node_id)?;
        if node.status != StateMachineNodeStatus::Running || node.attempt != attempt {
            return Ok(false);
        }
        node.artifact_text = Some(artifact_text);
        node.error = None;
        Ok(true)
    }

    async fn record_human_response_if_running(
        &self,
        run_id: &str,
        node_id: &str,
        attempt: i32,
        artifact_text: String,
        responded_by: String,
    ) -> ServiceResult<bool> {
        let mut inner = self.inner.write().await;
        if !run_is_running(&inner, run_id)? {
            return Ok(false);
        }
        if judge::is_judging(&inner, run_id, node_id, attempt) { return Ok(false); }
        let node = node_mut(&mut inner, run_id, node_id)?;
        if node.status != StateMachineNodeStatus::Running || node.attempt != attempt {
            return Ok(false);
        }
        if node.artifact_text.is_some() {
            return Ok(
                node.artifact_text.as_deref() == Some(artifact_text.as_str())
                    && node.responded_by.as_deref() == Some(responded_by.as_str()),
            );
        }
        node.artifact_text = Some(artifact_text);
        node.responded_by = Some(responded_by);
        node.error = None;
        Ok(true)
    }

    async fn fail_node_attempt(
        &self,
        run_id: &str,
        node_id: &str,
        attempt: i32,
        error: String,
        completed_at: u64,
    ) -> ServiceResult<bool> {
        let mut inner = self.inner.write().await;
        if !run_is_running(&inner, run_id)? {
            return Ok(false);
        }
        let node = node_mut(&mut inner, run_id, node_id)?;
        if node.status != StateMachineNodeStatus::Running || node.attempt != attempt {
            return Ok(false);
        }
        node.status = StateMachineNodeStatus::Failed;
        node.error = Some(error);
        node.completed_at = Some(completed_at);
        node.timeout_deadline_ms = None;
        inner.node_failure_actions.remove(&(run_id.to_string(), node_id.to_string()));
        Ok(true)
    }

    async fn fail_node_attempt_with_action(&self, command: FailStateMachineNodeAttempt) -> ServiceResult<bool> {
        let mut inner = self.inner.write().await;
        if !run_is_running(&inner, &command.run_id)? { return Ok(false); }
        let node = node_mut(&mut inner, &command.run_id, &command.node_id)?;
        if node.status != StateMachineNodeStatus::Running || node.attempt != command.attempt { return Ok(false); }
        if command.action == StateMachineFailureAction::Retry
            && !retry_is_within_limit(node.attempt, node.max_attempts)
        {
            return Ok(false);
        }
        node.status = StateMachineNodeStatus::Failed;
        node.error = Some(command.error);
        node.completed_at = Some(command.completed_at_ms);
        node.timeout_deadline_ms = None;
        inner.node_failure_actions.insert((command.run_id, command.node_id), command.action);
        Ok(true)
    }

    async fn get_node_attempt_failure(&self, run_id: &str, node_id: &str, attempt: i32) -> ServiceResult<Option<StateMachineNodeAttemptFailure>> {
        let inner = self.inner.read().await;
        let key = (run_id.to_string(), node_id.to_string());
        Ok(inner.nodes.get(&key).filter(|node| node.status == StateMachineNodeStatus::Failed && node.attempt == attempt)
            .map(|node| StateMachineNodeAttemptFailure { node: node.clone(), action: inner.node_failure_actions.get(&key).copied() }))
    }

    async fn schedule_node_retry(
        &self,
        run_id: &str,
        node_id: &str,
        failed_attempt: i32,
        next_attempt: i32,
    ) -> ServiceResult<bool> {
        let mut inner = self.inner.write().await;
        if !run_is_running(&inner, run_id)? {
            return Ok(false);
        }
        let key = (run_id.to_string(), node_id.to_string());
        if inner.node_failure_actions.get(&key) == Some(&StateMachineFailureAction::FailRun) { return Ok(false); }
        let node = node_mut(&mut inner, run_id, node_id)?;
        if node.status != StateMachineNodeStatus::Failed || node.attempt != failed_attempt {
            return Ok(false);
        }
        node.status = StateMachineNodeStatus::RetryScheduled;
        node.attempt = next_attempt;
        node.delivery_request_id = None;
        node.bot_delivery_run_id = None;
        node.outcome = None;
        node.responded_by = None;
        node.artifact_text = None;
        node.error = None;
        node.started_at = None;
        node.completed_at = None;
        node.timeout_deadline_ms = None;
        inner.node_failure_actions.remove(&key);
        Ok(true)
    }

    async fn skip_node(&self, run_id: &str, node_id: &str, skipped_at: u64) -> ServiceResult<bool> {
        let mut inner = self.inner.write().await;
        if !run_is_running(&inner, run_id)? {
            return Ok(false);
        }
        let node = node_mut(&mut inner, run_id, node_id)?;
        if !matches!(node.status, StateMachineNodeStatus::Pending | StateMachineNodeStatus::Ready | StateMachineNodeStatus::RetryScheduled) {
            return Ok(false);
        }
        node.status = StateMachineNodeStatus::Skipped;
        node.completed_at = Some(skipped_at);
        node.timeout_deadline_ms = None;
        Ok(true)
    }

    async fn update_run_status(
        &self,
        run_id: &str,
        status: StateMachineRunStatus,
        output: Option<String>,
        error: Option<String>,
        updated_at: u64,
        completed_at: Option<u64>,
    ) -> ServiceResult<bool> {
        let mut inner = self.inner.write().await;
        let run = inner.runs.get_mut(run_id).ok_or_else(|| {
            ServiceError::InternalError(format!("state machine run not found: {run_id}"))
        })?;
        if is_terminal(run.status) {
            return Ok(false);
        }
        run.status = status;
        run.output = output;
        run.error = error;
        run.updated_at = updated_at;
        run.completed_at = completed_at;
        Ok(true)
    }

    async fn upsert_delivery_correlation(
        &self,
        correlation: StateMachineDeliveryCorrelation,
    ) -> ServiceResult<()> {
        let mut inner = self.inner.write().await;
        inner
            .correlations
            .insert(correlation.delivery_request_id.clone(), correlation);
        Ok(())
    }

    async fn register_delivery_alias(
        &self,
        delivery_request_id: &str,
        bot_delivery_run_id: String,
    ) -> ServiceResult<()> {
        let mut inner = self.inner.write().await;
        let mut correlation = inner
            .correlations
            .get(delivery_request_id)
            .cloned()
            .ok_or_else(|| {
                ServiceError::InternalError(format!(
                    "delivery correlation not found: {delivery_request_id}"
                ))
            })?;
        correlation.bot_delivery_run_id = Some(bot_delivery_run_id.clone());
        inner
            .correlations
            .insert(delivery_request_id.to_string(), correlation.clone());
        inner
            .correlation_aliases
            .insert(bot_delivery_run_id, delivery_request_id.to_string());
        Ok(())
    }

    async fn lookup_delivery_correlation(
        &self,
        run_id: &str,
    ) -> ServiceResult<Option<StateMachineDeliveryCorrelation>> {
        let inner = self.inner.read().await;
        if let Some(correlation) = inner.correlations.get(run_id).cloned() {
            return Ok(Some(correlation));
        }
        let Some(primary_key) = inner.correlation_aliases.get(run_id) else {
            return Ok(None);
        };
        Ok(inner.correlations.get(primary_key).cloned())
    }

    async fn list_expired_running_node_runs(
        &self,
        now_ms: u64,
        timeout_grace_ms: u64,
        limit: usize,
    ) -> ServiceResult<Vec<StateMachineNodeRun>> {
        let inner = self.inner.read().await;
        let mut nodes = inner
            .nodes
            .values()
            .filter(|node| {
                node.status == StateMachineNodeStatus::Running
                    && node
                        .timeout_deadline_ms
                        .is_some_and(|deadline| deadline.saturating_add(timeout_grace_ms) <= now_ms)
                    && inner
                        .runs
                        .get(&node.run_id)
                        .is_some_and(|run| run.status == StateMachineRunStatus::Running)
            })
            .cloned()
            .collect::<Vec<_>>();
        nodes.sort_by(|left, right| {
            left.timeout_deadline_ms
                .cmp(&right.timeout_deadline_ms)
                .then_with(|| left.run_id.cmp(&right.run_id))
                .then_with(|| left.node_id.cmp(&right.node_id))
        });
        nodes.truncate(limit);
        Ok(nodes)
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
        StateMachineEventfulTransition::AcceptHistory(command) => command.event.iter().cloned().collect(),
        StateMachineEventfulTransition::FinishJudge(command) => command.event.iter().cloned().collect(),
        StateMachineEventfulTransition::StartRun { events, .. } => events.clone(),
        StateMachineEventfulTransition::StartBotNode { event, .. }
        | StateMachineEventfulTransition::StartHumanNode { event, .. }
        | StateMachineEventfulTransition::CompleteNode { event, .. }
        | StateMachineEventfulTransition::ScheduleNodeRetry { event, .. }
        | StateMachineEventfulTransition::CompleteRun { event, .. } => vec![event.clone()],
        StateMachineEventfulTransition::FailRun { event, .. } => event.iter().cloned().collect(),
    }
}

fn apply_memory_state_machine_transition(
    inner: &mut StoreInner,
    transition: &StateMachineEventfulTransition,
) -> ServiceResult<bool> {
    match transition {
        StateMachineEventfulTransition::AcceptHistory(command) => history::accept_memory(inner, command),
        StateMachineEventfulTransition::FinishJudge(command) => judge::finish_memory(inner, command),
        StateMachineEventfulTransition::StartRun {
            run_id,
            started_at_ms,
            ..
        } => {
            let run = inner.runs.get_mut(run_id).ok_or_else(|| {
                ServiceError::InternalError(format!("state machine run not found: {run_id}"))
            })?;
            if run.status != StateMachineRunStatus::Pending {
                return Ok(false);
            }
            run.status = StateMachineRunStatus::Running;
            run.updated_at = *started_at_ms;
            Ok(true)
        }
        StateMachineEventfulTransition::StartBotNode {
            run_id,
            node_id,
            attempt,
            delivery_request_id,
            started_at_ms,
            ..
        } => {
            if !run_is_running(inner, run_id)? {
                return Ok(false);
            }
            let node = node_mut(inner, run_id, node_id)?;
            if !matches!(
                node.status,
                StateMachineNodeStatus::Pending
                    | StateMachineNodeStatus::Ready
                    | StateMachineNodeStatus::RetryScheduled
            ) || node.attempt != *attempt
            {
                return Ok(false);
            }
            node.status = StateMachineNodeStatus::Running;
            node.delivery_request_id = Some(delivery_request_id.clone());
            node.bot_delivery_run_id = None;
            node.outcome = None;
            node.responded_by = None;
            node.artifact_text = None;
            node.error = None;
            node.started_at = Some(*started_at_ms);
            node.completed_at = None;
            node.timeout_deadline_ms = node
                .node_timeout_ms
                .map(|timeout_ms| started_at_ms.saturating_add(timeout_ms));
            Ok(true)
        }
        StateMachineEventfulTransition::StartHumanNode { command, .. } => {
            if !run_is_running(inner, &command.run_id)? {
                return Ok(false);
            }
            let node = node_mut(inner, &command.run_id, &command.node_id)?;
            if !matches!(
                node.status,
                StateMachineNodeStatus::Pending | StateMachineNodeStatus::Ready
            ) || node.attempt != command.attempt
            {
                return Ok(false);
            }
            node.status = StateMachineNodeStatus::Running;
            node.assignee_bot_id = None;
            node.delivery_request_id = None;
            node.bot_delivery_run_id = None;
            node.outcome = None;
            node.responded_by = None;
            node.artifact_text = None;
            node.error = None;
            node.started_at = Some(command.started_at_ms);
            node.completed_at = None;
            node.timeout_deadline_ms = Some(command.timeout_deadline_ms);
            Ok(true)
        }
        StateMachineEventfulTransition::CompleteNode {
            run_id,
            node_id,
            attempt,
            outcome,
            artifact_text,
            responded_by,
            completed_at_ms,
            ..
        } => {
            if !run_is_running(inner, run_id)? {
                return Ok(false);
            }
            if judge::is_judging(inner, run_id, node_id, *attempt) { return Ok(false); }
            let node = node_mut(inner, run_id, node_id)?;
            if node.status != StateMachineNodeStatus::Running || node.attempt != *attempt {
                return Ok(false);
            }
            node.status = StateMachineNodeStatus::Completed;
            node.outcome = Some(outcome.clone());
            node.responded_by = responded_by.clone();
            node.artifact_text = Some(artifact_text.clone());
            node.error = None;
            node.completed_at = Some(*completed_at_ms);
            node.timeout_deadline_ms = None;
            Ok(true)
        }
        StateMachineEventfulTransition::ScheduleNodeRetry {
            run_id,
            node_id,
            failed_attempt,
            next_attempt,
            ..
        } => {
            if !run_is_running(inner, run_id)? {
                return Ok(false);
            }
            let key = (run_id.clone(), node_id.clone());
            if inner.node_failure_actions.get(&key) == Some(&StateMachineFailureAction::FailRun) { return Ok(false); }
            let node = node_mut(inner, run_id, node_id)?;
            if node.status != StateMachineNodeStatus::Failed || node.attempt != *failed_attempt {
                return Ok(false);
            }
            node.status = StateMachineNodeStatus::RetryScheduled;
            node.attempt = *next_attempt;
            node.delivery_request_id = None;
            node.bot_delivery_run_id = None;
            node.artifact_text = None;
            node.error = None;
            node.started_at = None;
            node.completed_at = None;
            node.timeout_deadline_ms = None;
            inner.node_failure_actions.remove(&key);
            Ok(true)
        }
        StateMachineEventfulTransition::CompleteRun {
            run_id,
            output,
            completed_at_ms,
            ..
        } => {
            let run = inner.runs.get_mut(run_id).ok_or_else(|| {
                ServiceError::InternalError(format!("state machine run not found: {run_id}"))
            })?;
            if run.status != StateMachineRunStatus::Running {
                return Ok(false);
            }
            run.status = StateMachineRunStatus::Completed;
            run.output = output.clone();
            run.error = None;
            run.updated_at = *completed_at_ms;
            run.completed_at = Some(*completed_at_ms);
            Ok(true)
        }
        StateMachineEventfulTransition::FailRun {
            run_id,
            status,
            error,
            completed_at_ms,
            result,
            startup_failure,
            startup_grace_required,
            ..
        } => {
            if !matches!(
                status,
                StateMachineRunStatus::Failed | StateMachineRunStatus::Aborted
            ) {
                return Err(ServiceError::InvalidOperation {
                    message: "FailRun requires a Failed or Aborted status".to_string(),
                    request_id: None,
                });
            }
            let Some(run) = inner.runs.get(run_id) else {
                return Err(ServiceError::InternalError(format!(
                    "state machine run not found: {run_id}"
                )));
            };
            if !matches!(
                run.status,
                StateMachineRunStatus::Pending | StateMachineRunStatus::Running
            ) {
                return Ok(false);
            }
            if let Some(failure) = startup_failure {
                if failure.run_id != *run_id
                    || failure.group_id != run.group_id
                    || failure.session_id != run.session_id
                    || failure.session_activation_count != run.session_activation_count
                    || failure.run_created_at_ms != run.created_at
                    || failure.failed_at_ms != *completed_at_ms
                    || (*startup_grace_required
                        && failure.failed_at_ms < run.created_at.saturating_add(
                            bcs_service_api::STATE_MACHINE_PREPARATION_GRACE_MS,
                        ))
                {
                    return Ok(false);
                }
                let missing_absent = match failure.missing {
                    bcs_service_api::StateMachineMissingStartupFact::Snapshot => {
                        !inner.run_snapshots.contains_key(run_id)
                    }
                    bcs_service_api::StateMachineMissingStartupFact::Opening => {
                        !inner.openings.contains_key(run_id)
                    }
                };
                if !missing_absent {
                    return Ok(false);
                }
            }
            if let Some(payload) = result {
                run_result::validate_run_result_payload(payload)?;
                if payload.run_id != *run_id
                    || payload.group_id != run.group_id
                    || payload.session_id != run.session_id
                    || payload.created_at_ms != *completed_at_ms
                {
                    return Err(ServiceError::InvalidOperation {
                        message: "Run result payload does not match its terminal transition".to_string(),
                        request_id: None,
                    });
                }
                if inner.run_results.contains_key(run_id) {
                    return Ok(false);
                }
            }
            let run = inner.runs.get_mut(run_id).expect("checked run");
            run.status = *status;
            run.output = None;
            run.error = error.clone();
            run.updated_at = *completed_at_ms;
            run.completed_at = Some(*completed_at_ms);
            if let Some(failure) = startup_failure {
                inner.startup_failures.insert(run_id.clone(), failure.clone());
            }
            if let Some(payload) = result {
                inner.run_results.insert(
                    run_id.clone(),
                    bcs_service_api::StateMachineRunResultCheckpoint {
                        payload: payload.clone(),
                        status: bcs_service_api::StateMachineRunResultCheckpointStatus::Pending,
                        lease_owner: None,
                        lease_token: 0,
                        lease_until_ms: None,
                        error: None,
                        delivered_at_ms: None,
                    },
                );
            }
            Ok(true)
        }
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

    async fn upsert_definition_internal(
        &self,
        definition: CollaborationDefinition,
        source_yaml: Option<String>,
    ) -> ServiceResult<()> {
        let normalized_json = definition_json(&definition)?;
        let metadata_json = serde_json::to_string(&definition.metadata).map_err(|error| {
            ServiceError::InternalError(format!("definition metadata serialize: {error}"))
        })?;
        let content_hash = sha256_hex(normalized_json.as_bytes());
        let definition_ref = CollaborationDefinitionRef {
            id: definition.id.clone(),
            version: definition.version,
        };
        if let Some((existing_hash, _, existing_yaml)) = self
            .find_definition_record_metadata(&definition_ref)
            .await?
        {
            if existing_hash != content_hash {
                return Err(definition_conflict_error(
                    &definition.id,
                    definition.version,
                    &existing_hash,
                    &content_hash,
                ));
            }
            if let Some(source_yaml) = source_yaml.as_deref() {
                if let Some(existing_yaml) =
                    existing_yaml.as_deref().filter(|value| !value.is_empty())
                {
                    if existing_yaml != source_yaml {
                        return Err(ServiceError::Conflict(format!(
                            "CollaborationDefinition '{}@{}' already exists with different source YAML",
                            definition.id, definition.version
                        )));
                    }
                } else {
                    let sql = format!(
                        "UPDATE bcs_collaboration_definitions \
                         SET source_format = 'yaml', yaml_text = ?, {} \
                         WHERE env = ? AND definition_id = ? AND version = ? \
                           AND record_status = 'active'",
                        self.flavor.set_modified_now()
                    );
                    self.db
                        .execute(DbStatement::with_params(
                            sql,
                            vec![
                                DbValue::from(source_yaml),
                                DbValue::from(self.env.as_str()),
                                DbValue::from(definition.id.as_str()),
                                DbValue::from(definition.version),
                            ],
                        ))
                        .await
                        .map_err(|error| {
                            ServiceError::InternalError(format!(
                                "collaboration definition source backfill: {error}"
                            ))
                        })?;
                }
            }
            return Ok(());
        }
        let blob_id = format!(
            "collab-def:{}:{}:{}",
            definition.id,
            definition.version,
            &content_hash[..16]
        );
        let description = definition.metadata.description.as_deref();
        let source_format = if source_yaml.is_some() {
            "yaml"
        } else {
            "json"
        };
        let blob_upsert = self.flavor.on_conflict_update(
            &["env", "blob_id"],
            &[
                "content_hash",
                "content_encoding",
                "content_size",
                "content",
                "external_uri",
            ],
            &[("gmt_modified", self.flavor.now())],
        );
        let blob_sql = format!(
            "INSERT INTO bcs_collaboration_definition_blobs \
             (env, blob_id, content_hash, content_encoding, content_size, \
              content, external_uri, created_by) \
             VALUES (?, ?, ?, 'identity', ?, ?, NULL, NULL) \
             {blob_upsert}"
        );
        let insert_ignore = self.flavor.insert_or_ignore();
        let sql = format!(
            "{insert_ignore} INTO bcs_collaboration_definitions \
             (env, definition_id, version, name, description, source_format, \
              content_hash, blob_id, yaml_text, normalized_json, metadata_json, \
              record_status, created_by) \
             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', NULL)"
        );
        self.db
            .transaction(vec![
                DbTransactionStep::Execute(DbStatement::with_params(
                    blob_sql,
                    vec![
                        DbValue::from(self.env.as_str()),
                        DbValue::from(blob_id.as_str()),
                        DbValue::from(content_hash.as_str()),
                        DbValue::from(normalized_json.len() as u64),
                        DbValue::from(normalized_json.as_bytes().to_vec()),
                    ],
                )),
                DbTransactionStep::Execute(DbStatement::with_params(
                    sql,
                    vec![
                        DbValue::from(self.env.as_str()),
                        DbValue::from(definition.id.as_str()),
                        DbValue::from(definition.version),
                        DbValue::from(definition.name.as_str()),
                        DbValue::from(description),
                        DbValue::from(source_format),
                        DbValue::from(content_hash.as_str()),
                        DbValue::from(blob_id.as_str()),
                        DbValue::from(source_yaml.as_deref()),
                        DbValue::from(normalized_json.as_str()),
                        DbValue::from(metadata_json.as_str()),
                    ],
                )),
            ])
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("collaboration definition upsert: {error}"))
            })?;
        let Some((stored_hash, _, _)) = self
            .find_definition_record_metadata(&definition_ref)
            .await?
        else {
            return Err(ServiceError::InternalError(format!(
                "collaboration definition insert did not create row: {}@{}",
                definition.id, definition.version
            )));
        };
        if stored_hash != content_hash {
            return Err(definition_conflict_error(
                &definition.id,
                definition.version,
                &stored_hash,
                &content_hash,
            ));
        }
        Ok(())
    }

    async fn find_definition_metadata(
        &self,
        definition: &CollaborationDefinitionRef,
    ) -> ServiceResult<Option<(String, Option<String>)>> {
        Ok(self
            .find_definition_record_metadata(definition)
            .await?
            .map(|(content_hash, blob_id, _)| (content_hash, blob_id)))
    }

    async fn find_definition_record_metadata(
        &self,
        definition: &CollaborationDefinitionRef,
    ) -> ServiceResult<Option<(String, Option<String>, Option<String>)>> {
        let sql = "SELECT content_hash, blob_id, yaml_text \
                   FROM bcs_collaboration_definitions \
                   WHERE env = ? AND definition_id = ? AND version = ? \
                     AND record_status = 'active' \
                   LIMIT 1";
        let rows = self
            .db
            .query(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(self.env.as_str()),
                    DbValue::from(definition.id.as_str()),
                    DbValue::from(definition.version),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("collaboration definition lookup: {error}"))
            })?;
        let Some(row) = rows.into_iter().next() else {
            return Ok(None);
        };
        let content_hash: String = db_get_column(&row, "content_hash")
            .map_err(|error| ServiceError::InternalError(format!("content_hash: {error}")))?;
        let blob_id: Option<String> = db_get_column_opt(&row, "blob_id")
            .map_err(|error| ServiceError::InternalError(format!("blob_id: {error}")))?;
        let yaml_text: Option<String> = db_get_column_opt(&row, "yaml_text")
            .map_err(|error| ServiceError::InternalError(format!("yaml_text: {error}")))?;
        Ok(Some((content_hash, blob_id, yaml_text)))
    }

    async fn definition_metadata(
        &self,
        definition: &CollaborationDefinitionRef,
    ) -> ServiceResult<(String, Option<String>)> {
        self.find_definition_metadata(definition)
            .await?
            .ok_or_else(|| {
                ServiceError::InternalError(format!(
                    "collaboration definition not found for binding: {}@{}",
                    definition.id, definition.version
                ))
            })
    }
}

#[async_trait]
impl StateMachineDefinitionRepoPort for MySqlCollaborationStore {
    async fn upsert(&self, definition: CollaborationDefinition) -> ServiceResult<()> {
        self.upsert_definition_internal(definition, None).await
    }

    async fn upsert_with_source_yaml(
        &self,
        definition: CollaborationDefinition,
        source_yaml: String,
    ) -> ServiceResult<()> {
        self.upsert_definition_internal(definition, Some(source_yaml))
            .await
    }

    async fn get(&self, id: &str, version: i32) -> ServiceResult<Option<CollaborationDefinition>> {
        Ok(self
            .get_record(id, version)
            .await?
            .map(|record| record.definition))
    }

    async fn get_record(
        &self,
        id: &str,
        version: i32,
    ) -> ServiceResult<Option<CollaborationDefinitionRecord>> {
        let sql = "SELECT normalized_json, yaml_text, source_format, content_hash \
                   FROM bcs_collaboration_definitions \
                   WHERE env = ? AND definition_id = ? AND version = ? \
                     AND record_status = 'active' \
                   LIMIT 1";
        let rows = self
            .db
            .query(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(self.env.as_str()),
                    DbValue::from(id),
                    DbValue::from(version),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("collaboration definition get: {error}"))
            })?;
        let Some(row) = rows.into_iter().next() else {
            return Ok(None);
        };
        let source_format: Option<String> = db_get_column_opt(&row, "source_format")
            .map_err(|error| ServiceError::InternalError(format!("source_format: {error}")))?;
        let content_hash: Option<String> = db_get_column_opt(&row, "content_hash")
            .map_err(|error| ServiceError::InternalError(format!("content_hash: {error}")))?;
        let yaml_text: Option<String> = db_get_column_opt(&row, "yaml_text")
            .map_err(|error| ServiceError::InternalError(format!("yaml_text: {error}")))?;
        let normalized_json: Option<String> = db_get_column_opt(&row, "normalized_json")
            .map_err(|error| ServiceError::InternalError(format!("normalized_json: {error}")))?;
        let definition = if let Some(raw) = normalized_json.filter(|raw| !raw.is_empty()) {
            serde_json::from_str(&raw).map_err(|error| {
                ServiceError::InternalError(format!("definition json parse: {error}"))
            })?
        } else if let Some(raw) = yaml_text.as_deref().filter(|raw| !raw.is_empty()) {
            serde_yaml::from_str(raw).map_err(|error| {
                ServiceError::InternalError(format!("definition yaml parse: {error}"))
            })?
        } else {
            return Ok(None);
        };
        Ok(Some(CollaborationDefinitionRecord {
            definition,
            source_format,
            yaml_text,
            content_hash,
        }))
    }

    async fn save_run_snapshot(
        &self,
        run: &StateMachineRun,
        group_version: i32,
        definition: &CollaborationDefinition,
        resolved_participant_bindings: Option<&BTreeMap<String, ResolvedParticipantBinding>>,
        execution_plan: Option<&StateMachineExecutionPlanSnapshot>,
    ) -> ServiceResult<()> {
        validate_snapshot_envelope(definition, execution_plan)?;
        let execution_plan_json = execution_plan
            .map(|snapshot| serde_json::to_string(&snapshot.plan))
            .transpose()
            .map_err(|error| ServiceError::InternalError(format!("execution plan json: {error}")))?;
        let snapshot_json = definition_json(definition)?;
        let content_hash = sha256_hex(snapshot_json.as_bytes());
        let resolved_participant_bindings_json = match resolved_participant_bindings {
            Some(bindings) if !bindings.is_empty() => {
                Some(serde_json::to_string(bindings).map_err(|error| {
                    ServiceError::InternalError(format!(
                        "resolved participant bindings json: {error}"
                    ))
                })?)
            }
            _ => None,
        };
        let snapshot_upsert = self.flavor.on_conflict_nothing(&["env", "run_id"]);
        let sql = format!(
            "INSERT INTO bcs_state_machine_definition_snapshots \
             (env, run_id, group_id, session_id, group_version, \
              definition_id, definition_version, definition_content_hash, \
              snapshot_blob_id, snapshot_json, resolved_participant_bindings_json, source_format, \
              execution_plan_json, execution_plan_content_hash, execution_plan_compiler_version) \
             VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, 'json', ?, ?, ?) \
             {snapshot_upsert}"
        );
        self.db
            .execute(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(self.env.as_str()),
                    DbValue::from(run.run_id.as_str()),
                    DbValue::from(run.group_id.as_str()),
                    DbValue::from(run.session_id.as_str()),
                    DbValue::from(group_version),
                    DbValue::from(definition.id.as_str()),
                    DbValue::from(definition.version),
                    DbValue::from(content_hash.as_str()),
                    DbValue::from(snapshot_json.as_str()),
                    DbValue::from(resolved_participant_bindings_json.as_deref()),
                    DbValue::from(execution_plan_json.as_deref()),
                    DbValue::from(execution_plan.map(|snapshot| snapshot.content_hash.as_str())),
                    DbValue::from(execution_plan.map(|snapshot| snapshot.compiler_version.as_str())),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("definition snapshot upsert: {error}"))
            })?;
        Ok(())
    }

    async fn get_run_snapshot(
        &self,
        run_id: &str,
    ) -> ServiceResult<Option<StateMachineRunSnapshot>> {
        let sql = "SELECT snapshot_json, resolved_participant_bindings_json, execution_plan_json, \
                          execution_plan_content_hash, execution_plan_compiler_version \
                   FROM bcs_state_machine_definition_snapshots \
                   WHERE env = ? AND run_id = ? \
                   LIMIT 1";
        let rows = self
            .db
            .query(DbStatement::with_params(
                sql,
                vec![DbValue::from(self.env.as_str()), DbValue::from(run_id)],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("definition snapshot get: {error}"))
            })?;
        let Some(row) = rows.into_iter().next() else {
            return Ok(None);
        };
        let snapshot_json: Option<String> = db_get_column_opt(&row, "snapshot_json")
            .map_err(|error| ServiceError::InternalError(format!("snapshot_json: {error}")))?;
        let raw_plan: Option<String> = snapshot_column(&row, "execution_plan_json")?;
        let content_hash: Option<String> = snapshot_column(&row, "execution_plan_content_hash")?;
        let compiler_version: Option<String> = snapshot_column(&row, "execution_plan_compiler_version")?;
        let definition: CollaborationDefinition = match snapshot_json {
            Some(raw) if !raw.is_empty() => serde_json::from_str(&raw).map_err(|error| {
                ServiceError::InternalError(format!("definition snapshot parse: {error}"))
            })?,
            _ if raw_plan.is_none() && content_hash.is_none() && compiler_version.is_none() => return Ok(None),
            _ => return Err(ServiceError::InternalError("definition snapshot JSON is missing".into())),
        };
        let execution_plan = match (raw_plan, content_hash, compiler_version) {
            (None, None, None) => None,
            (Some(raw), Some(content_hash), Some(compiler_version)) => {
                let plan = serde_json::from_str(&raw).map_err(|error| {
                    ServiceError::InternalError(format!("execution plan snapshot parse: {error}"))
                })?;
                Some(StateMachineExecutionPlanSnapshot { plan, content_hash, compiler_version })
            }
            _ => return Err(ServiceError::InternalError("incomplete execution plan snapshot".into())),
        };
        validate_snapshot_envelope(&definition, execution_plan.as_ref())?;
        let bindings_json: Option<String> = snapshot_column(&row, "resolved_participant_bindings_json")?;
        let resolved_participant_bindings = bindings_json
            .map(|raw| serde_json::from_str(&raw))
            .transpose()
            .map_err(|error| ServiceError::InternalError(format!("snapshot participant bindings: {error}")))?;
        Ok(Some(StateMachineRunSnapshot { definition, execution_plan, resolved_participant_bindings }))
    }
}

#[async_trait]
impl GroupRuntimeBindingRepoPort for MySqlCollaborationStore {
    async fn upsert(&self, binding: GroupRuntimeBinding) -> ServiceResult<()> {
        self.bind_default_definition(
            &binding.group_id,
            binding.group_version,
            binding.default_definition,
            Some(binding.participant_bindings),
            binding.auto_start_on_service_invocation,
        )
        .await
    }

    async fn get(&self, group_id: &str) -> ServiceResult<Option<GroupRuntimeBinding>> {
        let sql = "SELECT group_version, default_definition_id, default_definition_version, \
                          auto_start_on_service_invocation, participant_bindings_json \
                   FROM bcs_group_runtime_bindings \
                   WHERE env = ? AND group_id = ? AND record_status = 'active' \
                     AND next_group_version = ? \
                   ORDER BY group_version DESC \
                   LIMIT 1";
        let rows = self
            .db
            .query(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(self.env.as_str()),
                    DbValue::from(group_id),
                    DbValue::from(CURRENT_GROUP_VERSION_SENTINEL),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("group runtime binding get: {error}"))
            })?;
        let Some(row) = rows.into_iter().next() else {
            return Ok(None);
        };
        let group_version: i32 = db_get_column(&row, "group_version")
            .map_err(|error| ServiceError::InternalError(format!("group_version: {error}")))?;
        let definition_id: Option<String> = db_get_column_opt(&row, "default_definition_id")
            .map_err(|error| {
                ServiceError::InternalError(format!("default_definition_id: {error}"))
            })?;
        let definition_version: Option<i32> = db_get_column_opt(&row, "default_definition_version")
            .map_err(|error| {
                ServiceError::InternalError(format!("default_definition_version: {error}"))
            })?;
        let auto_start_on_service_invocation =
            db_get_column_opt::<i32>(&row, "auto_start_on_service_invocation")
                .map_err(|error| {
                    ServiceError::InternalError(format!(
                        "auto_start_on_service_invocation: {error}"
                    ))
                })?
                .map_or(false, |value| value != 0);
        let participant_bindings_json: Option<String> =
            db_get_column_opt(&row, "participant_bindings_json").map_err(|error| {
                ServiceError::InternalError(format!("participant_bindings_json: {error}"))
            })?;
        let participant_bindings = match participant_bindings_json {
            Some(raw) if !raw.is_empty() => serde_json::from_str(&raw).map_err(|error| {
                ServiceError::InternalError(format!("participant bindings parse: {error}"))
            })?,
            _ => BTreeMap::new(),
        };
        let default_definition = match (definition_id, definition_version) {
            (Some(id), Some(version)) => Some(CollaborationDefinitionRef { id, version }),
            _ => None,
        };
        Ok(Some(GroupRuntimeBinding {
            group_id: group_id.to_string(),
            group_version,
            default_definition,
            participant_bindings,
            auto_start_on_service_invocation,
        }))
    }

    async fn delete(&self, group_id: &str) -> ServiceResult<bool> {
        let result = self
            .db
            .execute(DbStatement::with_params(
                "DELETE FROM bcs_group_runtime_bindings WHERE env = ? AND group_id = ?",
                vec![DbValue::from(self.env.as_str()), DbValue::from(group_id)],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("group runtime binding delete: {error}"))
            })?;
        Ok(result.affected_rows > 0)
    }

    async fn bind_default_definition(
        &self,
        group_id: &str,
        group_version: i32,
        definition: Option<CollaborationDefinitionRef>,
        participant_bindings: Option<BTreeMap<String, RuntimeParticipantBinding>>,
        auto_start_on_service_invocation: bool,
    ) -> ServiceResult<()> {
        let (definition_id, definition_version, content_hash, blob_id) = match definition.as_ref() {
            Some(definition) => {
                let (content_hash, blob_id) = self.definition_metadata(definition).await?;
                (
                    Some(definition.id.clone()),
                    Some(definition.version),
                    Some(content_hash),
                    blob_id,
                )
            }
            None => (None, None, None, None),
        };
        let participant_bindings_json = match participant_bindings {
            Some(bindings) if !bindings.is_empty() => {
                Some(serde_json::to_string(&bindings).map_err(|error| {
                    ServiceError::InternalError(format!("participant bindings json: {error}"))
                })?)
            }
            _ => None,
        };
        let close_previous = format!(
            "UPDATE bcs_group_runtime_bindings \
             SET next_group_version = ?, {} \
             WHERE env = ? AND group_id = ? AND record_status = 'active' \
               AND next_group_version = ? AND group_version < ?",
            self.flavor.set_modified_now()
        );
        let binding_upsert = self.flavor.on_conflict_update(
            &["env", "group_id", "group_version"],
            &[
                "next_group_version",
                "default_definition_id",
                "default_definition_version",
                "definition_content_hash",
                "definition_blob_id",
                "auto_start_on_service_invocation",
                "participant_bindings_json",
                "updated_by",
            ],
            &[
                ("record_status", "'active'"),
                ("gmt_modified", self.flavor.now()),
            ],
        );
        let upsert_current = format!(
            "INSERT INTO bcs_group_runtime_bindings \
             (env, group_id, group_version, next_group_version, \
              default_definition_id, default_definition_version, \
              definition_content_hash, definition_blob_id, \
              auto_start_on_service_invocation, participant_bindings_json, \
              record_status, updated_by) \
             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', NULL) \
             {binding_upsert}"
        );
        self.db
            .transaction(vec![
                DbTransactionStep::Execute(DbStatement::with_params(
                    close_previous,
                    vec![
                        DbValue::from(group_version),
                        DbValue::from(self.env.as_str()),
                        DbValue::from(group_id),
                        DbValue::from(CURRENT_GROUP_VERSION_SENTINEL),
                        DbValue::from(group_version),
                    ],
                )),
                DbTransactionStep::Execute(DbStatement::with_params(
                    upsert_current,
                    vec![
                        DbValue::from(self.env.as_str()),
                        DbValue::from(group_id),
                        DbValue::from(group_version),
                        DbValue::from(CURRENT_GROUP_VERSION_SENTINEL),
                        DbValue::from(definition_id.as_deref()),
                        definition_version
                            .map(DbValue::from)
                            .unwrap_or(DbValue::Null),
                        DbValue::from(content_hash.as_deref()),
                        DbValue::from(blob_id.as_deref()),
                        DbValue::from(auto_start_on_service_invocation),
                        DbValue::from(participant_bindings_json.as_deref()),
                    ],
                )),
            ])
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("group runtime binding upsert: {error}"))
            })?;
        Ok(())
    }

    async fn bind_default_definition_if_current(
        &self,
        group_id: &str,
        _group_version: i32,
        expected_definition: Option<CollaborationDefinitionRef>,
        definition: Option<CollaborationDefinitionRef>,
        participant_bindings: Option<BTreeMap<String, RuntimeParticipantBinding>>,
        auto_start_on_service_invocation: bool,
    ) -> ServiceResult<bool> {
        let (definition_id, definition_version, content_hash, blob_id) = match definition.as_ref() {
            Some(definition) => {
                let (content_hash, blob_id) = self.definition_metadata(definition).await?;
                (
                    Some(definition.id.clone()),
                    Some(definition.version),
                    Some(content_hash),
                    blob_id,
                )
            }
            None => (None, None, None, None),
        };
        let participant_bindings_json = match participant_bindings {
            Some(bindings) if !bindings.is_empty() => {
                Some(serde_json::to_string(&bindings).map_err(|error| {
                    ServiceError::InternalError(format!("participant bindings json: {error}"))
                })?)
            }
            _ => None,
        };
        let expected_definition_id = expected_definition
            .as_ref()
            .map(|definition| definition.id.as_str());
        let expected_definition_version = expected_definition
            .as_ref()
            .map(|definition| definition.version);
        let sql = format!(
            "UPDATE bcs_group_runtime_bindings \
                   SET default_definition_id = ?, default_definition_version = ?, \
                       definition_content_hash = ?, definition_blob_id = ?, \
                       auto_start_on_service_invocation = ?, participant_bindings_json = ?, \
                       {} \
                   WHERE env = ? AND group_id = ? AND record_status = 'active' \
                     AND next_group_version = ? \
                     AND ( \
                       (? IS NULL AND default_definition_id IS NULL AND default_definition_version IS NULL) \
                       OR (default_definition_id = ? AND default_definition_version = ?) \
                     )",
            self.flavor.set_modified_now()
        );
        let result = self
            .db
            .execute(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(definition_id.as_deref()),
                    definition_version
                        .map(DbValue::from)
                        .unwrap_or(DbValue::Null),
                    DbValue::from(content_hash.as_deref()),
                    DbValue::from(blob_id.as_deref()),
                    DbValue::from(auto_start_on_service_invocation),
                    DbValue::from(participant_bindings_json.as_deref()),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(group_id),
                    DbValue::from(CURRENT_GROUP_VERSION_SENTINEL),
                    DbValue::from(expected_definition_id),
                    DbValue::from(expected_definition_id),
                    expected_definition_version
                        .map(DbValue::from)
                        .unwrap_or(DbValue::Null),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("group runtime binding CAS update: {error}"))
            })?;
        Ok(result.affected_rows > 0)
    }
}

#[async_trait]
impl StateMachineRunRepoPort for MySqlCollaborationStore {
    async fn get_node_statuses(&self, run: &str, nodes: &[String]) -> ServiceResult<BTreeMap<String, StateMachineNodeStatus>> {
        self.branch_node_statuses(run, nodes).await
    }
    async fn skip_nodes(&self, run: &str, nodes: &[String], at: u64) -> ServiceResult<bool> {
        self.skip_branch_nodes(run, nodes, at).await
    }
    async fn accept_history_message(&self, command: AcceptStateMachineHistory) -> ServiceResult<Option<StateMachineHistoryCheckpoint>> {
        let checkpoint = history::checkpoint(&self.env, command.payload.clone())?;
        Ok(self.commit_eventful_transition(StateMachineEventfulTransition::AcceptHistory(command)).await?.then_some(checkpoint))
    }
    async fn get_history_message(&self, id: &StateMachineHistoryIdentity) -> ServiceResult<Option<StateMachineHistoryCheckpoint>> { self.history_get(id).await }
    async fn list_history_messages_pending(&self, after: Option<&StateMachineHistoryCursor>, limit: usize) -> ServiceResult<StateMachineHistoryPage> { self.history_page(after, limit).await }
    async fn confirm_history_message(&self, checkpoint: &StateMachineHistoryCheckpoint, at: u64) -> ServiceResult<()> { self.history_confirm(checkpoint, at).await }

    async fn list_unrepaired_history_runs(&self, runs: &[String]) -> ServiceResult<Vec<String>> { self.unrepaired_history_runs(runs).await }
    async fn confirm_terminal_history_repair(&self, run: &str, at: u64) -> ServiceResult<()> { self.confirm_history_repair(run, at).await }
    async fn list_terminal_runs_for_cleanup(&self, after: Option<&str>, limit: usize) -> ServiceResult<Vec<String>> { self.terminal_cleanup_candidates(after, limit).await }
    async fn cleanup_terminal_run_checkpoints(&self, run: &str, limit: usize) -> ServiceResult<usize> { self.cleanup_terminal_work(run, limit).await }
    async fn fail_missing_startup(&self, command: bcs_service_api::FailStateMachineStartup) -> ServiceResult<bool> { self.fail_startup_gap(command).await }
    async fn get_startup_failure(&self, run: &str) -> ServiceResult<Option<bcs_service_api::StateMachineStartupFailure>> { self.startup_failure(run).await }
    async fn fail_missing_dispatch(&self, run: &str, node: &str, attempt: i32, now: u64) -> ServiceResult<bool> { self.fail_dispatch_gap(run, node, attempt, now).await }

    async fn save_terminal_im(&self, payload: bcs_service_api::StateMachineTerminalImPayload) -> ServiceResult<bool> { self.save_terminal_notification(payload).await }
    async fn get_terminal_im(&self, run: &str) -> ServiceResult<Option<bcs_service_api::StateMachineTerminalImCheckpoint>> { self.get_terminal_notification(run).await }
    async fn list_terminal_im_pending(&self, after: Option<&str>, limit: usize) -> ServiceResult<Vec<String>> { self.list_terminal_notifications(after, limit).await }
    async fn claim_terminal_im(&self, run: &str, owner: String, now: u64, until: u64) -> ServiceResult<Option<bcs_service_api::StateMachineTerminalImClaim>> { self.claim_terminal_notification(run, owner, now, until).await }
    async fn update_terminal_im_progress(&self, claim: &bcs_service_api::StateMachineTerminalImClaim, expected: bcs_service_api::StateMachineTerminalImProgress, next: bcs_service_api::StateMachineTerminalImProgress, now: u64) -> ServiceResult<bool> { self.update_terminal_notification(claim, expected, next, now).await }
    async fn release_terminal_im(&self, claim: &bcs_service_api::StateMachineTerminalImClaim) -> ServiceResult<bool> { self.release_terminal_notification(claim).await }
    async fn supersede_terminal_im(&self, run: &str) -> ServiceResult<bool> { self.supersede_terminal_notification(run).await }

    async fn save_chat_result(&self, payload: bcs_service_api::StateMachineChatResultPayload) -> ServiceResult<bool> { self.save_publication(payload).await }
    async fn get_chat_result(&self, run: &str) -> ServiceResult<Option<bcs_service_api::StateMachineChatResultCheckpoint>> { self.get_publication(run).await }
    async fn claim_chat_result(&self, run: &str, owner: String, now: u64, until: u64) -> ServiceResult<Option<bcs_service_api::StateMachineChatResultClaim>> { self.claim_publication(run, owner, now, until).await }
    async fn begin_chat_result_send(&self, claim: &bcs_service_api::StateMachineChatResultClaim, now: u64) -> ServiceResult<bool> { self.begin_publication(claim, now).await }
    async fn finish_chat_result(&self, claim: &bcs_service_api::StateMachineChatResultClaim, outcome: bcs_service_api::StateMachineChatResultOutcome, now: u64) -> ServiceResult<bool> { self.finish_publication(claim, outcome, now).await }
    async fn expire_chat_result(&self, run: &str, now: u64) -> ServiceResult<bool> { self.expire_publication(run, now).await }
    async fn release_chat_result(&self, claim: &bcs_service_api::StateMachineChatResultClaim) -> ServiceResult<bool> { self.release_publication(claim).await }

    async fn get_run_result(&self, run: &str) -> ServiceResult<Option<bcs_service_api::StateMachineRunResultCheckpoint>> { self.run_result_get(run).await }
    async fn list_run_results_pending(&self, after: Option<&str>, limit: usize) -> ServiceResult<Vec<String>> { self.run_result_list_pending(after, limit).await }
    async fn claim_run_result(&self, run: &str, owner: String, now: u64, until: u64) -> ServiceResult<Option<bcs_service_api::StateMachineRunResultClaim>> { self.run_result_claim(run, owner, now, until).await }
    async fn finish_run_result(&self, claim: &bcs_service_api::StateMachineRunResultClaim, outcome: bcs_service_api::StateMachineRunResultOutcome, now: u64) -> ServiceResult<bool> { self.run_result_finish(claim, outcome, now).await }
    async fn release_run_result(&self, claim: &bcs_service_api::StateMachineRunResultClaim) -> ServiceResult<bool> { self.run_result_release(claim).await }

    async fn save_node_dispatch(&self, payload: StateMachineDispatchPayload) -> ServiceResult<bool> { self.save_dispatch(payload).await }
    async fn get_node_dispatch(&self, run: &str, node: &str, attempt: i32) -> ServiceResult<Option<StateMachineDispatchCheckpoint>> { self.get_dispatch(run, node, attempt).await }
    async fn claim_node_dispatch(&self, run: &str, node: &str, attempt: i32, owner: String, now: u64, until: u64) -> ServiceResult<Option<StateMachineDispatchClaim>> { self.claim_dispatch(run, node, attempt, owner, now, until).await }
    async fn begin_node_dispatch_send(&self, claim: &StateMachineDispatchClaim, now: u64) -> ServiceResult<bool> { self.begin_dispatch_send(claim, now).await }
    async fn finish_node_dispatch(&self, claim: &StateMachineDispatchClaim, result: StateMachineDispatchResult, now: u64) -> ServiceResult<bool> { self.finish_dispatch(claim, result, now).await }
    async fn expire_node_dispatch(&self, command: FailStateMachineNodeAttempt) -> ServiceResult<bool> { self.expire_dispatch(command).await }
    async fn release_node_dispatch(&self, claim: &StateMachineDispatchClaim) -> ServiceResult<bool> { self.release_dispatch(claim).await }
    async fn supersede_inactive_node_dispatches(&self, run: &str) -> ServiceResult<()> { self.supersede_dispatches(run).await }

    async fn save_run_opening(&self, payload: bcs_service_api::StateMachineOpeningPayload) -> ServiceResult<bool> {
        self.save_opening(payload).await
    }
    async fn get_run_opening(&self, run: &str) -> ServiceResult<Option<bcs_service_api::StateMachineOpeningCheckpoint>> {
        self.get_opening(run).await
    }
    async fn mark_run_opening_delivered(&self, run: &str, at: u64) -> ServiceResult<bool> {
        self.deliver_opening(run, at).await
    }

    async fn begin_node_judging(&self, run: &str, node: &str, attempt: i32, artifact: String, responder: Option<String>) -> ServiceResult<bool> {
        self.begin_judging(run, node, attempt, artifact, responder).await
    }
    async fn claim_node_judging(&self, run: &str, node: &str, attempt: i32, owner: String, now: u64, until: u64) -> ServiceResult<Option<bcs_service_api::StateMachineJudgeClaim>> {
        self.claim_judging(run, node, attempt, owner, now, until).await
    }
    async fn release_node_judging(&self, claim: &bcs_service_api::StateMachineJudgeClaim) -> ServiceResult<bool> {
        self.release_judging(claim).await
    }

    async fn commit_eventful_transition(
        &self,
        transition: StateMachineEventfulTransition,
    ) -> ServiceResult<bool> {
        let lock_suffix = match self.flavor {
            DbSqlFlavor::Mysql => " FOR UPDATE",
            DbSqlFlavor::Sqlite => "",
        };
        let mut steps = Vec::new();
        let events = state_machine_transition_events(&transition);
        match &transition {
            StateMachineEventfulTransition::AcceptHistory(command) => { steps.extend(history::accept_sql(self, command)?); }
            StateMachineEventfulTransition::FinishJudge(command) => {
                steps.extend(judge::finish_sql(self, command)?);
            }
            StateMachineEventfulTransition::StartRun {
                run_id,
                started_at_ms,
                ..
            } => {
                steps.push(DbTransactionStep::Query(DbStatement::with_params(
                    format!(
                        "SELECT run_id FROM bcs_state_machine_runs \
                         WHERE env = ? AND run_id = ? AND status = 'pending' \
                           AND record_status = 'active'{lock_suffix}"
                    ),
                    vec![
                        DbValue::from(self.env.as_str()),
                        DbValue::from(run_id.as_str()),
                    ],
                )));
                steps.push(DbTransactionStep::Execute(
                    DbStatement::with_transaction_params(
                        format!(
                            "UPDATE bcs_state_machine_runs SET status = 'running', \
                             updated_at_ms = ?, {} WHERE env = ? AND run_id = ? \
                             AND status = 'pending' AND record_status = 'active'",
                            self.flavor.set_modified_now()
                        ),
                        vec![
                            DbTransactionParam::value(*started_at_ms),
                            DbTransactionParam::value(self.env.as_str()),
                            DbTransactionParam::query_result(0, 0, "run_id"),
                        ],
                    ),
                ));
            }
            StateMachineEventfulTransition::StartBotNode {
                run_id,
                node_id,
                attempt,
                delivery_request_id,
                started_at_ms,
                ..
            } => {
                steps.push(DbTransactionStep::Query(DbStatement::with_params(
                    format!(
                        "SELECT n.run_id, n.node_id FROM bcs_state_machine_node_runs n \
                         WHERE n.env = ? AND n.run_id = ? AND n.node_id = ? AND n.attempt = ? \
                           AND n.status IN ('pending', 'ready', 'retry_scheduled') \
                           AND n.record_status = 'active' AND EXISTS ( \
                             SELECT 1 FROM bcs_state_machine_runs r \
                             WHERE r.env = n.env AND r.run_id = n.run_id \
                               AND r.status = 'running' AND r.record_status = 'active' \
                           ){lock_suffix}"
                    ),
                    vec![
                        DbValue::from(self.env.as_str()),
                        DbValue::from(run_id.as_str()),
                        DbValue::from(node_id.as_str()),
                        DbValue::from(*attempt),
                    ],
                )));
                steps.push(DbTransactionStep::Execute(
                    DbStatement::with_transaction_params(
                        format!(
                            "UPDATE bcs_state_machine_node_runs SET status = 'running', runtime_phase = 'dispatch_pending', \
                             delivery_request_id = ?, bot_delivery_run_id = NULL, outcome = NULL, \
                             responded_by = NULL, artifact_text = NULL, error_message = NULL, \
                             started_at_ms = ?, completed_at_ms = NULL, \
                             timeout_deadline_ms = CASE WHEN node_timeout_ms IS NULL THEN NULL \
                               ELSE ? + node_timeout_ms END, {} \
                             WHERE env = ? AND run_id = ? AND node_id = ? AND attempt = ? \
                               AND status IN ('pending', 'ready', 'retry_scheduled') \
                               AND record_status = 'active'",
                            self.flavor.set_modified_now()
                        ),
                        vec![
                            DbTransactionParam::value(delivery_request_id.as_str()),
                            DbTransactionParam::value(*started_at_ms),
                            DbTransactionParam::value(*started_at_ms),
                            DbTransactionParam::value(self.env.as_str()),
                            DbTransactionParam::query_result(0, 0, "run_id"),
                            DbTransactionParam::query_result(0, 0, "node_id"),
                            DbTransactionParam::value(*attempt),
                        ],
                    ),
                ));
            }
            StateMachineEventfulTransition::StartHumanNode { command, .. } => {
                steps.push(DbTransactionStep::Query(DbStatement::with_params(
                    format!(
                        "SELECT n.run_id, n.node_id FROM bcs_state_machine_node_runs n \
                         WHERE n.env = ? AND n.run_id = ? AND n.node_id = ? AND n.attempt = ? \
                           AND n.status IN ('pending', 'ready') AND n.assignee_bot_id = '' \
                           AND n.record_status = 'active' AND EXISTS ( \
                             SELECT 1 FROM bcs_state_machine_runs r \
                             WHERE r.env = n.env AND r.run_id = n.run_id \
                               AND r.status = 'running' AND r.record_status = 'active' \
                           ){lock_suffix}"
                    ),
                    vec![
                        DbValue::from(self.env.as_str()),
                        DbValue::from(command.run_id.as_str()),
                        DbValue::from(command.node_id.as_str()),
                        DbValue::from(command.attempt),
                    ],
                )));
                steps.push(DbTransactionStep::Execute(
                    DbStatement::with_transaction_params(
                        format!(
                            "UPDATE bcs_state_machine_node_runs SET status = 'running', \
                             delivery_request_id = NULL, bot_delivery_run_id = NULL, outcome = NULL, \
                             responded_by = NULL, artifact_text = NULL, error_message = NULL, \
                             started_at_ms = ?, completed_at_ms = NULL, timeout_deadline_ms = ?, {} \
                             WHERE env = ? AND run_id = ? AND node_id = ? AND attempt = ? \
                               AND status IN ('pending', 'ready') AND record_status = 'active'",
                            self.flavor.set_modified_now()
                        ),
                        vec![
                            DbTransactionParam::value(command.started_at_ms),
                            DbTransactionParam::value(command.timeout_deadline_ms),
                            DbTransactionParam::value(self.env.as_str()),
                            DbTransactionParam::query_result(0, 0, "run_id"),
                            DbTransactionParam::query_result(0, 0, "node_id"),
                            DbTransactionParam::value(command.attempt),
                        ],
                    ),
                ));
            }
            StateMachineEventfulTransition::CompleteNode {
                run_id,
                node_id,
                attempt,
                outcome,
                artifact_text,
                responded_by,
                completed_at_ms,
                ..
            } => {
                steps.push(DbTransactionStep::Query(DbStatement::with_params(
                    format!(
                        "SELECT n.run_id, n.node_id FROM bcs_state_machine_node_runs n \
                         WHERE n.env = ? AND n.run_id = ? AND n.node_id = ? AND n.attempt = ? \
                           AND n.status = 'running' AND (n.runtime_phase IS NULL OR n.runtime_phase IN ('dispatch_pending', 'waiting_provider')) AND n.record_status = 'active' AND EXISTS ( \
                             SELECT 1 FROM bcs_state_machine_runs r \
                             WHERE r.env = n.env AND r.run_id = n.run_id \
                               AND r.status = 'running' AND r.record_status = 'active' \
                           ){lock_suffix}"
                    ),
                    vec![
                        DbValue::from(self.env.as_str()),
                        DbValue::from(run_id.as_str()),
                        DbValue::from(node_id.as_str()),
                        DbValue::from(*attempt),
                    ],
                )));
                steps.push(DbTransactionStep::Execute(
                    DbStatement::with_transaction_params(
                        format!(
                            "UPDATE bcs_state_machine_node_runs SET status = 'completed', runtime_phase = NULL, \
                             outcome = ?, responded_by = ?, artifact_text = ?, error_message = NULL, \
                             completed_at_ms = ?, timeout_deadline_ms = NULL, {} \
                             WHERE env = ? AND run_id = ? AND node_id = ? AND attempt = ? \
                               AND status = 'running' AND record_status = 'active'",
                            self.flavor.set_modified_now()
                        ),
                        vec![
                            DbTransactionParam::value(outcome.as_str()),
                            DbTransactionParam::value(DbValue::from(responded_by.as_deref())),
                            DbTransactionParam::value(artifact_text.as_str()),
                            DbTransactionParam::value(*completed_at_ms),
                            DbTransactionParam::value(self.env.as_str()),
                            DbTransactionParam::query_result(0, 0, "run_id"),
                            DbTransactionParam::query_result(0, 0, "node_id"),
                            DbTransactionParam::value(*attempt),
                        ],
                    ),
                ));
            }
            StateMachineEventfulTransition::ScheduleNodeRetry {
                run_id,
                node_id,
                failed_attempt,
                next_attempt,
                ..
            } => {
                steps.push(DbTransactionStep::Query(DbStatement::with_params(
                    format!(
                        "SELECT n.run_id, n.node_id FROM bcs_state_machine_node_runs n \
                         WHERE n.env = ? AND n.run_id = ? AND n.node_id = ? AND n.attempt = ? \
                           AND n.status = 'failed' AND (n.failure_action IS NULL OR n.failure_action = 'retry') AND n.record_status = 'active' AND EXISTS ( \
                             SELECT 1 FROM bcs_state_machine_runs r \
                             WHERE r.env = n.env AND r.run_id = n.run_id \
                               AND r.status = 'running' AND r.record_status = 'active' \
                           ){lock_suffix}"
                    ),
                    vec![
                        DbValue::from(self.env.as_str()),
                        DbValue::from(run_id.as_str()),
                        DbValue::from(node_id.as_str()),
                        DbValue::from(*failed_attempt),
                    ],
                )));
                steps.push(DbTransactionStep::Execute(
                    DbStatement::with_transaction_params(
                        format!(
                            "UPDATE bcs_state_machine_node_runs SET status = 'retry_scheduled', \
                             attempt = ?, delivery_request_id = NULL, bot_delivery_run_id = NULL, \
                             artifact_text = NULL, error_message = NULL, failure_action = NULL, runtime_phase = NULL, recovery_lease_owner = NULL, recovery_lease_until_ms = NULL, started_at_ms = NULL, \
                             completed_at_ms = NULL, timeout_deadline_ms = NULL, {} \
                             WHERE env = ? AND run_id = ? AND node_id = ? AND attempt = ? \
                               AND status = 'failed' AND (failure_action IS NULL OR failure_action = 'retry') AND record_status = 'active'",
                            self.flavor.set_modified_now()
                        ),
                        vec![
                            DbTransactionParam::value(*next_attempt),
                            DbTransactionParam::value(self.env.as_str()),
                            DbTransactionParam::query_result(0, 0, "run_id"),
                            DbTransactionParam::query_result(0, 0, "node_id"),
                            DbTransactionParam::value(*failed_attempt),
                        ],
                    ),
                ));
            }
            StateMachineEventfulTransition::FailRun {
                run_id,
                status,
                error,
                completed_at_ms,
                result,
                startup_failure,
                startup_grace_required,
                ..
            } => {
                let status_name = match status {
                    StateMachineRunStatus::Failed => "failed",
                    StateMachineRunStatus::Aborted => "aborted",
                    _ => {
                        return Err(ServiceError::InvalidOperation {
                            message: "FailRun requires a Failed or Aborted status".to_string(),
                            request_id: None,
                        });
                    }
                };
                let condition = match startup_failure {
                    Some(failure) => {
                        let mut condition = String::new();
                        if *startup_grace_required {
                            condition.push_str(" AND created_at_ms = ? AND created_at_ms + ? <= ?");
                        }
                        match failure.missing {
                            bcs_service_api::StateMachineMissingStartupFact::Snapshot => {
                                condition.push_str(
                                    " AND NOT EXISTS (SELECT 1 FROM bcs_state_machine_definition_snapshots s \
                                     WHERE s.env = bcs_state_machine_runs.env AND s.run_id = bcs_state_machine_runs.run_id)",
                                );
                            }
                            bcs_service_api::StateMachineMissingStartupFact::Opening => {
                                condition.push_str(
                                    " AND NOT EXISTS (SELECT 1 FROM bcs_collaboration_delivery_checkpoints c \
                                     WHERE c.env = bcs_state_machine_runs.env AND c.operation_key = ?)",
                                );
                            }
                        }
                        condition
                    }
                    None => String::new(),
                };
                let mut update_params = vec![
                    DbValue::from(status_name),
                    DbValue::from(error.as_deref()),
                    DbValue::from(*completed_at_ms),
                    DbValue::from(*completed_at_ms),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(run_id.as_str()),
                ];
                if let Some(failure) = startup_failure {
                    if *startup_grace_required {
                        update_params.push(DbValue::from(failure.run_created_at_ms));
                        update_params.push(DbValue::from(
                            bcs_service_api::STATE_MACHINE_PREPARATION_GRACE_MS,
                        ));
                        update_params.push(DbValue::from(failure.failed_at_ms));
                    }
                    if failure.missing == bcs_service_api::StateMachineMissingStartupFact::Opening {
                        update_params.push(DbValue::from(format!("smrun:{}:opening", run_id)));
                    }
                }
                steps.push(DbTransactionStep::Execute(
                    DbStatement::with_params(
                        format!(
                            "UPDATE bcs_state_machine_runs SET status = ?, output_text = NULL, \
                             error_message = ?, updated_at_ms = ?, completed_at_ms = ?, {} \
                             WHERE env = ? AND run_id = ? AND status IN ('pending', 'running') \
                               AND record_status = 'active'{condition}",
                            self.flavor.set_modified_now()
                        ),
                        update_params,
                    )
                    .with_transaction_stop_on_no_rows(),
                ));
                let suffix = match self.flavor {
                    DbSqlFlavor::Mysql => "ON DUPLICATE KEY UPDATE operation_key = operation_key",
                    DbSqlFlavor::Sqlite => "ON CONFLICT(env, operation_key) DO NOTHING",
                };
                if let Some(payload) = result {
                    run_result::validate_run_result_payload(payload)?;
                    if payload.run_id != *run_id || payload.created_at_ms != *completed_at_ms {
                        return Err(ServiceError::InvalidOperation {
                            message: "Run result payload does not match its terminal transition".to_string(),
                            request_id: None,
                        });
                    }
                    steps.push(DbTransactionStep::Execute(DbStatement::with_params(
                        format!(
                            "INSERT INTO bcs_collaboration_delivery_checkpoints \
                             (env, operation_key, aggregate_kind, aggregate_id, operation_kind, \
                              payload_json, status, created_at_ms, deadline_ms) \
                             SELECT r.env, ?, 'state_machine_run', r.run_id, 'run_result', ?, 'pending', ?, ? \
                             FROM bcs_state_machine_runs r WHERE r.env = ? AND r.run_id = ? \
                               AND r.status = ? AND r.completed_at_ms = ? AND r.record_status = 'active' {suffix}"
                        ),
                        vec![
                            DbValue::from(format!("run-result:{}", run_id)),
                            DbValue::from(serde_json::to_string(payload).map_err(|error| {
                                ServiceError::InvalidOperation {
                                    message: format!("Run result payload serialization failed: {error}"),
                                    request_id: None,
                                }
                            })?),
                            DbValue::from(payload.created_at_ms),
                            DbValue::from(payload.deadline_ms),
                            DbValue::from(self.env.as_str()),
                            DbValue::from(run_id.as_str()),
                            DbValue::from(status_name),
                            DbValue::from(*completed_at_ms),
                        ],
                    )));
                }
                if let Some(failure) = startup_failure {
                    steps.push(DbTransactionStep::Execute(DbStatement::with_params(
                        format!(
                            "INSERT INTO bcs_collaboration_delivery_checkpoints \
                             (env, operation_key, aggregate_kind, aggregate_id, operation_kind, \
                              payload_json, status, created_at_ms) \
                             VALUES (?, ?, 'state_machine_run', ?, 'startup_failure', ?, 'failed', ?) {suffix}"
                        ),
                        vec![
                            DbValue::from(self.env.as_str()),
                            DbValue::from(format!("smrun:{}:startup-failure", run_id)),
                            DbValue::from(run_id.as_str()),
                            DbValue::from(serde_json::to_string(failure).map_err(|error| {
                                ServiceError::InvalidOperation {
                                    message: format!("startup failure serialization failed: {error}"),
                                    request_id: None,
                                }
                            })?),
                            DbValue::from(failure.failed_at_ms),
                        ],
                    )));
                }
            }
            StateMachineEventfulTransition::CompleteRun {
                run_id,
                output,
                completed_at_ms,
                ..
            } => {
                steps.push(DbTransactionStep::Query(DbStatement::with_params(
                    format!(
                        "SELECT run_id FROM bcs_state_machine_runs \
                         WHERE env = ? AND run_id = ? AND status = 'running' \
                           AND record_status = 'active'{lock_suffix}"
                    ),
                    vec![
                        DbValue::from(self.env.as_str()),
                        DbValue::from(run_id.as_str()),
                    ],
                )));
                steps.push(DbTransactionStep::Execute(
                    DbStatement::with_transaction_params(
                        format!(
                            "UPDATE bcs_state_machine_runs SET status = 'completed', output_text = ?, \
                             error_message = NULL, updated_at_ms = ?, completed_at_ms = ?, {} \
                             WHERE env = ? AND run_id = ? AND status = 'running' \
                               AND record_status = 'active'",
                            self.flavor.set_modified_now()
                        ),
                        vec![
                            DbTransactionParam::value(DbValue::from(output.as_deref())),
                            DbTransactionParam::value(*completed_at_ms),
                            DbTransactionParam::value(*completed_at_ms),
                            DbTransactionParam::value(self.env.as_str()),
                            DbTransactionParam::query_result(0, 0, "run_id"),
                        ],
                    ),
                ));
            }
        }
        for event in &events {
            let event_plan = EventAppendTransactionPlan::build(event, self.flavor, steps.len())
                .map_err(|error| {
                    ServiceError::InternalError(format!(
                        "prepare state-machine transition Event: {error}"
                    ))
                })?;
            steps.extend(event_plan.steps);
        }
        let fail_run = matches!(&transition, StateMachineEventfulTransition::FailRun { .. });
        let results = self.db.transaction(steps).await.map_err(|error| {
            ServiceError::Conflict(format!(
                "state-machine transition changed concurrently: {error}"
            ))
        })?;
        if fail_run {
            return Ok(matches!(
                results.first(),
                Some(DbTransactionStepResult::Executed(result)) if result.affected_rows > 0
            ));
        }
        Ok(true)
    }

    async fn create_run(
        &self,
        run: StateMachineRun,
        nodes: Vec<StateMachineNodeRun>,
    ) -> ServiceResult<()> {
        let run_sql = "INSERT INTO bcs_state_machine_runs \
                       (env, run_id, root_run_id, rerun_of, definition_id, definition_version, group_id, \
                        group_version, session_id, session_activation_count, created_by, status, input_json, \
                        opening_message_override_json, output_text, error_message, created_at_ms, updated_at_ms, \
                        completed_at_ms, record_status) \
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active')";
        let mut steps = vec![DbTransactionStep::Execute(DbStatement::with_params(
            run_sql,
            run_insert_params(&self.env, &run)?,
        ))];
        if let Some((node_sql, node_params)) =
            build_node_runs_insert(&self.env, &run.run_id, &nodes)
        {
            steps.push(DbTransactionStep::Execute(DbStatement::with_params(
                node_sql,
                node_params,
            )));
        }
        self.db.transaction(steps).await.map_err(|error| {
            ServiceError::InternalError(format!("state machine run create: {error}"))
        })?;
        Ok(())
    }

    async fn create_run_if_session_idle(
        &self,
        run: StateMachineRun,
        nodes: Vec<StateMachineNodeRun>,
    ) -> ServiceResult<bool> {
        let lock_suffix = match self.flavor {
            DbSqlFlavor::Mysql => " FOR UPDATE",
            DbSqlFlavor::Sqlite => "",
        };
        let lock_sql = format!(
            "SELECT session_id FROM bcs_group_sessions \
             WHERE env = ? AND session_id = ?{lock_suffix}"
        );
        let run_sql = "INSERT INTO bcs_state_machine_runs \
                       (env, run_id, root_run_id, rerun_of, definition_id, definition_version, group_id, \
                        group_version, session_id, session_activation_count, created_by, status, input_json, \
                        opening_message_override_json, output_text, error_message, created_at_ms, updated_at_ms, \
                        completed_at_ms, record_status) \
                       SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active' \
                       FROM bcs_group_sessions session_lock \
                       WHERE session_lock.env = ? AND session_lock.session_id = ? \
                         AND NOT EXISTS ( \
                           SELECT 1 FROM bcs_state_machine_runs active_run \
                           WHERE active_run.env = ? \
                             AND active_run.session_id = ? \
                             AND active_run.status IN ('pending', 'running') \
                             AND active_run.record_status = 'active' \
                         ) \
                       LIMIT 1";
        let mut run_params = run_insert_params(&self.env, &run)?;
        run_params.extend([
            DbValue::from(self.env.as_str()),
            DbValue::from(run.session_id.as_str()),
            DbValue::from(self.env.as_str()),
            DbValue::from(run.session_id.as_str()),
        ]);
        let mut steps = vec![
            DbTransactionStep::Query(DbStatement::with_params(
                lock_sql,
                vec![
                    DbValue::from(self.env.as_str()),
                    DbValue::from(run.session_id.as_str()),
                ],
            )),
            DbTransactionStep::Execute(DbStatement::with_params(run_sql, run_params)),
        ];
        steps.extend(build_guarded_node_runs_inserts(
            &self.env,
            &run.run_id,
            &nodes,
        ));
        let results = self.db.transaction(steps).await.map_err(|error| {
            ServiceError::InternalError(format!("state machine session run create: {error}"))
        })?;
        let created = matches!(
            results.get(1),
            Some(DbTransactionStepResult::Executed(result)) if result.affected_rows > 0
        );
        Ok(created)
    }

    async fn create_rerun_if_session_idle(
        &self,
        command: CreateStateMachineRerun,
    ) -> ServiceResult<CreateStateMachineRerunOutcome> {
        if let Some(existing) = self.get_direct_rerun(&command.source_run_id).await? {
            return Ok(CreateStateMachineRerunOutcome::Existing(existing));
        }
        let service_activation = i32::from(command.reactivate_service_session);
        let expected_activation = match command.run.session_activation_count {
            Some(activation) if command.reactivate_service_session && activation > 1 => {
                activation - 1
            }
            Some(_) if command.reactivate_service_session => {
                return Ok(CreateStateMachineRerunOutcome::Conflict);
            }
            _ => 0,
        };
        let lock_suffix = match self.flavor {
            DbSqlFlavor::Mysql => " FOR UPDATE",
            DbSqlFlavor::Sqlite => "",
        };
        let lock_sql = format!(
            "SELECT session_id FROM bcs_group_sessions \
             WHERE env = ? AND session_id = ?{lock_suffix}"
        );
        let run_sql = "INSERT INTO bcs_state_machine_runs \
                       (env, run_id, root_run_id, rerun_of, definition_id, definition_version, \
                        group_id, group_version, session_id, session_activation_count, created_by, \
                        status, input_json, opening_message_override_json, output_text, error_message, created_at_ms, updated_at_ms, \
                        completed_at_ms, record_status) \
                       SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, \
                              source_run.opening_message_override_json, ?, ?, ?, ?, ?, 'active' \
                       FROM bcs_state_machine_runs source_run \
                       INNER JOIN bcs_group_sessions session_state \
                         ON session_state.env = source_run.env \
                        AND session_state.session_id = source_run.session_id \
                       WHERE source_run.env = ? AND source_run.run_id = ? \
                         AND source_run.session_id = ? \
                         AND source_run.status = 'failed' \
                         AND source_run.record_status = 'active' \
                         AND session_state.group_id = source_run.group_id \
                         AND ( \
                           (? = 0 AND session_state.session_kind = 'chat' \
                            AND session_state.status = 'running') \
                           OR \
                           (? = 1 AND session_state.session_kind = 'service_invocation' \
                            AND session_state.status = 'completed' \
                            AND session_state.activation_count = ?) \
                         ) \
                         AND NOT EXISTS ( \
                           SELECT 1 FROM bcs_state_machine_runs direct_child \
                           WHERE direct_child.env = source_run.env \
                             AND direct_child.rerun_of = source_run.run_id \
                             AND direct_child.record_status = 'active') \
                         AND NOT EXISTS ( \
                           SELECT 1 FROM bcs_state_machine_runs active_run \
                           WHERE active_run.env = source_run.env \
                             AND active_run.session_id = source_run.session_id \
                             AND active_run.status IN ('pending', 'running') \
                             AND active_run.record_status = 'active') \
                         AND EXISTS ( \
                           SELECT 1 FROM bcs_state_machine_definition_snapshots source_snapshot \
                           WHERE source_snapshot.env = source_run.env \
                             AND source_snapshot.run_id = source_run.run_id) \
                       LIMIT 1";
        let mut run_params = run_insert_params(&self.env, &command.run)?;
        // The rerun INSERT copies this value directly from the source row.
        run_params.remove(RUN_OPENING_MESSAGE_OVERRIDE_PARAM_INDEX);
        run_params.extend([
            DbValue::from(self.env.as_str()),
            DbValue::from(command.source_run_id.as_str()),
            DbValue::from(command.run.session_id.as_str()),
            DbValue::from(service_activation),
            DbValue::from(service_activation),
            DbValue::from(expected_activation),
        ]);
        let reactivate_sql = format!(
            "UPDATE bcs_group_sessions \
             SET status = 'running', output = NULL, error_message = NULL, \
                 input = ?, \
                 activation_count = activation_count + 1, completed_at = NULL, {} \
             WHERE ? = 1 AND env = ? AND session_id = ? \
               AND session_kind = 'service_invocation' AND status = 'completed' \
               AND activation_count = ? \
               AND EXISTS (SELECT 1 FROM bcs_state_machine_runs \
                           WHERE env = ? AND run_id = ? AND record_status = 'active')",
            self.flavor.set_modified_now(),
        );
        let snapshot_sql = "INSERT INTO bcs_state_machine_definition_snapshots \
                            (env, run_id, group_id, session_id, group_version, definition_id, \
                             definition_version, definition_content_hash, snapshot_blob_id, \
                             snapshot_json, resolved_participant_bindings_json, source_format, \
                             execution_plan_json, execution_plan_content_hash, execution_plan_compiler_version) \
                            SELECT source_snapshot.env, ?, source_snapshot.group_id, \
                                   source_snapshot.session_id, source_snapshot.group_version, \
                                   source_snapshot.definition_id, source_snapshot.definition_version, \
                                   source_snapshot.definition_content_hash, source_snapshot.snapshot_blob_id, \
                                   source_snapshot.snapshot_json, \
                                   source_snapshot.resolved_participant_bindings_json, \
                                   source_snapshot.source_format, source_snapshot.execution_plan_json, \
                                   source_snapshot.execution_plan_content_hash, \
                                   source_snapshot.execution_plan_compiler_version \
                            FROM bcs_state_machine_definition_snapshots source_snapshot \
                            WHERE source_snapshot.env = ? AND source_snapshot.run_id = ? \
                              AND EXISTS (SELECT 1 FROM bcs_state_machine_runs \
                                          WHERE env = ? AND run_id = ? \
                                            AND record_status = 'active')";
        let mut steps = vec![
            DbTransactionStep::Query(DbStatement::with_params(
                lock_sql,
                vec![
                    DbValue::from(self.env.as_str()),
                    DbValue::from(command.run.session_id.as_str()),
                ],
            )),
            DbTransactionStep::Execute(DbStatement::with_params(run_sql, run_params)),
            DbTransactionStep::Execute(DbStatement::with_params(
                reactivate_sql,
                vec![
                    DbValue::from(command.run.input.to_string()),
                    DbValue::from(service_activation),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(command.run.session_id.as_str()),
                    DbValue::from(expected_activation),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(command.run.run_id.as_str()),
                ],
            )),
            DbTransactionStep::Execute(DbStatement::with_params(
                snapshot_sql,
                vec![
                    DbValue::from(command.run.run_id.as_str()),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(command.source_run_id.as_str()),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(command.run.run_id.as_str()),
                ],
            )),
        ];
        steps.extend(build_guarded_node_runs_inserts(
            &self.env,
            &command.run.run_id,
            &command.nodes,
        ));
        let results = match self.db.transaction(steps).await {
            Ok(results) => results,
            Err(error) => {
                if let Some(existing) = self.get_direct_rerun(&command.source_run_id).await? {
                    return Ok(CreateStateMachineRerunOutcome::Existing(existing));
                }
                return Err(ServiceError::InternalError(format!(
                    "state machine rerun create: {error}"
                )));
            }
        };
        if matches!(
            results.get(1),
            Some(DbTransactionStepResult::Executed(result)) if result.affected_rows > 0
        ) {
            return Ok(CreateStateMachineRerunOutcome::Created);
        }
        if let Some(existing) = self.get_direct_rerun(&command.source_run_id).await? {
            return Ok(CreateStateMachineRerunOutcome::Existing(existing));
        }
        Ok(CreateStateMachineRerunOutcome::Conflict)
    }

    async fn get_direct_rerun(
        &self,
        source_run_id: &str,
    ) -> ServiceResult<Option<StateMachineRun>> {
        let sql = format!(
            "SELECT {SM_RUN_SELECT_COLS} FROM bcs_state_machine_runs \
             WHERE env = ? AND rerun_of = ? AND record_status = 'active' LIMIT 1"
        );
        let rows = self
            .db
            .query(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(self.env.as_str()),
                    DbValue::from(source_run_id),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine direct rerun get: {error}"))
            })?;
        rows.into_iter()
            .next()
            .map(row_to_state_machine_run)
            .transpose()
    }

    async fn get_run(&self, run_id: &str) -> ServiceResult<Option<StateMachineRun>> {
        let sql = format!(
            "SELECT {SM_RUN_SELECT_COLS} \
             FROM bcs_state_machine_runs \
             WHERE env = ? AND run_id = ? AND record_status = 'active' \
             LIMIT 1"
        );
        let rows = self
            .db
            .query(DbStatement::with_params(
                sql,
                vec![DbValue::from(self.env.as_str()), DbValue::from(run_id)],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine run get: {error}"))
            })?;
        rows.into_iter()
            .next()
            .map(row_to_state_machine_run)
            .transpose()
    }

    async fn list_running_runs(&self, after_run_id: Option<&str>, limit: usize) -> ServiceResult<Vec<StateMachineRun>> {
        if limit == 0 { return Ok(Vec::new()); }
        let sql = format!(
            "SELECT {SM_RUN_SELECT_COLS} FROM bcs_state_machine_runs \
             WHERE env = ? AND status = 'running' AND record_status = 'active' \
               AND run_id > ? ORDER BY run_id ASC LIMIT ?"
        );
        self.db.query(DbStatement::with_params(sql, vec![
            DbValue::from(self.env.as_str()), DbValue::from(after_run_id.unwrap_or("")),
            DbValue::from(limit as u64),
        ])).await.map_err(|error| ServiceError::InternalError(format!("state machine progression candidates: {error}")))?
            .into_iter().map(row_to_state_machine_run).collect()
    }

    async fn list_pending_runs(&self, after_run_id: Option<&str>, limit: usize) -> ServiceResult<Vec<StateMachineRun>> {
        if limit == 0 { return Ok(Vec::new()); }
        let sql = format!(
            "SELECT {SM_RUN_SELECT_COLS} FROM bcs_state_machine_runs \
             WHERE env = ? AND status = 'pending' AND record_status = 'active' \
               AND run_id > ? ORDER BY run_id ASC LIMIT ?"
        );
        self.db.query(DbStatement::with_params(sql, vec![
            DbValue::from(self.env.as_str()), DbValue::from(after_run_id.unwrap_or("")),
            DbValue::from(limit as u64),
        ])).await.map_err(|error| ServiceError::InternalError(format!("state machine progression candidates: {error}")))?
            .into_iter().map(row_to_state_machine_run).collect()
    }

    async fn get_run_by_session_id(
        &self,
        session_id: &str,
    ) -> ServiceResult<Option<StateMachineRun>> {
        let sql = format!(
            "SELECT {SM_RUN_SELECT_COLS} \
             FROM bcs_state_machine_runs \
             WHERE env = ? AND session_id = ? AND record_status = 'active' \
             ORDER BY created_at_ms DESC, id DESC \
             LIMIT 1"
        );
        let rows = self
            .db
            .query(DbStatement::with_params(
                sql,
                vec![DbValue::from(self.env.as_str()), DbValue::from(session_id)],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine run get by session: {error}"))
            })?;
        rows.into_iter()
            .next()
            .map(row_to_state_machine_run)
            .transpose()
    }

    async fn list_runs_by_session_id(
        &self,
        session_id: &str,
    ) -> ServiceResult<Vec<StateMachineRun>> {
        let sql = format!(
            "SELECT {SM_RUN_SELECT_COLS} \
             FROM bcs_state_machine_runs \
             WHERE env = ? AND session_id = ? AND record_status = 'active' \
             ORDER BY created_at_ms DESC, id DESC"
        );
        let rows = self
            .db
            .query(DbStatement::with_params(
                sql,
                vec![DbValue::from(self.env.as_str()), DbValue::from(session_id)],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine runs list by session: {error}"))
            })?;
        rows.into_iter().map(row_to_state_machine_run).collect()
    }

    async fn list_node_runs(&self, run_id: &str) -> ServiceResult<Vec<StateMachineNodeRun>> {
        let sql = format!(
            "SELECT {SM_NODE_SELECT_COLS} \
             FROM bcs_state_machine_node_runs \
             WHERE env = ? AND run_id = ? AND record_status = 'active' \
             ORDER BY node_id ASC"
        );
        let rows = self
            .db
            .query(DbStatement::with_params(
                sql,
                vec![DbValue::from(self.env.as_str()), DbValue::from(run_id)],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine node list: {error}"))
            })?;
        rows.into_iter()
            .map(row_to_state_machine_node_run)
            .collect()
    }

    async fn get_node_run(
        &self,
        run_id: &str,
        node_id: &str,
    ) -> ServiceResult<Option<StateMachineNodeRun>> {
        let sql = format!(
            "SELECT {SM_NODE_SELECT_COLS} \
             FROM bcs_state_machine_node_runs \
             WHERE env = ? AND run_id = ? AND node_id = ? AND record_status = 'active' \
             LIMIT 1"
        );
        let rows = self
            .db
            .query(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(self.env.as_str()),
                    DbValue::from(run_id),
                    DbValue::from(node_id),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine node get: {error}"))
            })?;
        rows.into_iter()
            .next()
            .map(row_to_state_machine_node_run)
            .transpose()
    }

    async fn mark_node_running(
        &self,
        run_id: &str,
        node_id: &str,
        attempt: i32,
        delivery_request_id: String,
        started_at: u64,
    ) -> ServiceResult<()> {
        let sql = format!(
            "UPDATE bcs_state_machine_node_runs \
             SET status = 'running', attempt = ?, delivery_request_id = ?, \
                 bot_delivery_run_id = NULL, outcome = NULL, responded_by = NULL, \
                 artifact_text = NULL, \
                 error_message = NULL, failure_action = NULL, started_at_ms = ?, completed_at_ms = NULL, \
                 timeout_deadline_ms = CASE \
                   WHEN node_timeout_ms IS NULL THEN NULL \
                   ELSE ? + node_timeout_ms \
                 END, \
                 {} \
             WHERE env = ? AND run_id = ? AND node_id = ? \
               AND record_status = 'active'",
            self.flavor.set_modified_now()
        );
        self.db
            .execute(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(attempt),
                    DbValue::from(delivery_request_id.as_str()),
                    DbValue::from(started_at),
                    DbValue::from(started_at),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(run_id),
                    DbValue::from(node_id),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine node mark running: {error}"))
            })?;
        Ok(())
    }

    async fn mark_node_running_if_run_active(
        &self,
        run_id: &str,
        node_id: &str,
        attempt: i32,
        delivery_request_id: String,
        started_at: u64,
    ) -> ServiceResult<bool> {
        let sql = match self.flavor {
            DbSqlFlavor::Mysql => format!(
                "UPDATE bcs_state_machine_node_runs n \
                 SET n.status = 'running', n.runtime_phase = 'dispatch_pending', n.delivery_request_id = ?, \
                     n.bot_delivery_run_id = NULL, n.outcome = NULL, \
                     n.responded_by = NULL, n.artifact_text = NULL, \
                     n.error_message = NULL, n.started_at_ms = ?, n.completed_at_ms = NULL, \
                     n.timeout_deadline_ms = CASE \
                       WHEN n.node_timeout_ms IS NULL THEN NULL \
                       ELSE ? + n.node_timeout_ms \
                     END, \
                     {} \
                 WHERE n.env = ? AND n.run_id = ? AND n.node_id = ? \
                   AND n.attempt = ? AND n.status IN ('pending', 'ready', 'retry_scheduled') \
                   AND n.record_status = 'active' \
                   AND EXISTS ( \
                     SELECT 1 FROM bcs_state_machine_runs r \
                     WHERE r.env = n.env AND r.run_id = n.run_id \
                       AND r.status = 'running' AND r.record_status = 'active' \
                   )",
                "n.gmt_modified = NOW()",
            ),
            DbSqlFlavor::Sqlite => format!(
                "UPDATE bcs_state_machine_node_runs \
                 SET status = 'running', runtime_phase = 'dispatch_pending', delivery_request_id = ?, \
                     bot_delivery_run_id = NULL, outcome = NULL, responded_by = NULL, \
                     artifact_text = NULL, \
                     error_message = NULL, started_at_ms = ?, completed_at_ms = NULL, \
                     timeout_deadline_ms = CASE \
                       WHEN node_timeout_ms IS NULL THEN NULL \
                       ELSE ? + node_timeout_ms \
                     END, \
                     {} \
                 WHERE env = ? AND run_id = ? AND node_id = ? \
                   AND attempt = ? AND status IN ('pending', 'ready', 'retry_scheduled') \
                   AND record_status = 'active' \
                   AND EXISTS ( \
                     SELECT 1 FROM bcs_state_machine_runs r \
                     WHERE r.env = bcs_state_machine_node_runs.env \
                       AND r.run_id = bcs_state_machine_node_runs.run_id \
                       AND r.status = 'running' AND r.record_status = 'active' \
                   )",
                self.flavor.set_modified_now(),
            ),
        };
        let result = self
            .db
            .execute(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(delivery_request_id.as_str()),
                    DbValue::from(started_at),
                    DbValue::from(started_at),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(run_id),
                    DbValue::from(node_id),
                    DbValue::from(attempt),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine node mark running CAS: {error}"))
            })?;
        Ok(result.affected_rows > 0)
    }

    async fn complete_node_attempt(
        &self,
        run_id: &str,
        node_id: &str,
        attempt: i32,
        outcome: String,
        artifact_text: String,
        responded_by: Option<String>,
        completed_at: u64,
    ) -> ServiceResult<bool> {
        let sql = format!(
            "UPDATE bcs_state_machine_node_runs \
             SET status = 'completed', runtime_phase = NULL, outcome = ?, responded_by = ?, artifact_text = ?, \
                 error_message = NULL, \
                 completed_at_ms = ?, timeout_deadline_ms = NULL, {} \
             WHERE env = ? AND run_id = ? AND node_id = ? \
               AND attempt = ? AND status = 'running' AND (runtime_phase IS NULL OR runtime_phase IN ('dispatch_pending', 'waiting_provider')) \
               AND record_status = 'active' \
               AND EXISTS ( \
                 SELECT 1 FROM bcs_state_machine_runs r \
                 WHERE r.env = bcs_state_machine_node_runs.env \
                   AND r.run_id = bcs_state_machine_node_runs.run_id \
                   AND r.status = 'running' AND r.record_status = 'active' \
               )",
            self.flavor.set_modified_now()
        );
        let result = self
            .db
            .execute(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(outcome),
                    DbValue::from(responded_by.as_deref()),
                    DbValue::from(artifact_text),
                    DbValue::from(completed_at),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(run_id),
                    DbValue::from(node_id),
                    DbValue::from(attempt),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine node complete: {error}"))
            })?;
        Ok(result.affected_rows > 0)
    }

    async fn mark_human_node_running_if_run_active(
        &self,
        command: MarkHumanNodeRunningCommand,
    ) -> ServiceResult<bool> {
        let sql = format!(
            "UPDATE bcs_state_machine_node_runs \
             SET status = 'running', delivery_request_id = NULL, \
                 bot_delivery_run_id = NULL, outcome = NULL, responded_by = NULL, \
                 artifact_text = NULL, error_message = NULL, started_at_ms = ?, \
                 completed_at_ms = NULL, timeout_deadline_ms = ?, {} \
             WHERE env = ? AND run_id = ? AND node_id = ? AND attempt = ? \
               AND status IN ('pending', 'ready') AND assignee_bot_id = '' \
               AND record_status = 'active' \
               AND EXISTS ( \
                 SELECT 1 FROM bcs_state_machine_runs r \
                 WHERE r.env = bcs_state_machine_node_runs.env \
                   AND r.run_id = bcs_state_machine_node_runs.run_id \
                   AND r.status = 'running' AND r.record_status = 'active' \
               )",
            self.flavor.set_modified_now()
        );
        let result = self
            .db
            .execute(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(command.started_at_ms),
                    DbValue::from(command.timeout_deadline_ms),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(command.run_id),
                    DbValue::from(command.node_id),
                    DbValue::from(command.attempt),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!(
                    "state machine human node mark running: {error}"
                ))
            })?;
        Ok(result.affected_rows > 0)
    }

    async fn record_node_artifact_if_running(
        &self,
        run_id: &str,
        node_id: &str,
        attempt: i32,
        artifact_text: String,
    ) -> ServiceResult<bool> {
        let sql = format!(
            "UPDATE bcs_state_machine_node_runs \
             SET artifact_text = ?, error_message = NULL, {} \
             WHERE env = ? AND run_id = ? AND node_id = ? \
               AND attempt = ? AND status = 'running' AND (runtime_phase IS NULL OR runtime_phase IN ('dispatch_pending', 'waiting_provider')) \
               AND record_status = 'active' \
               AND EXISTS ( \
                 SELECT 1 FROM bcs_state_machine_runs r \
                 WHERE r.env = bcs_state_machine_node_runs.env \
                   AND r.run_id = bcs_state_machine_node_runs.run_id \
                   AND r.status = 'running' AND r.record_status = 'active' \
               )",
            self.flavor.set_modified_now()
        );
        let result = self
            .db
            .execute(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(artifact_text),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(run_id),
                    DbValue::from(node_id),
                    DbValue::from(attempt),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine node record artifact: {error}"))
            })?;
        Ok(result.affected_rows > 0)
    }

    async fn record_human_response_if_running(
        &self,
        run_id: &str,
        node_id: &str,
        attempt: i32,
        artifact_text: String,
        responded_by: String,
    ) -> ServiceResult<bool> {
        let expected_artifact = artifact_text.clone();
        let expected_responder = responded_by.clone();
        let sql = format!(
            "UPDATE bcs_state_machine_node_runs \
             SET artifact_text = ?, responded_by = ?, error_message = NULL, {} \
             WHERE env = ? AND run_id = ? AND node_id = ? \
               AND attempt = ? AND status = 'running' AND runtime_phase IS NULL AND artifact_text IS NULL \
               AND record_status = 'active' \
               AND EXISTS ( \
                 SELECT 1 FROM bcs_state_machine_runs r \
                 WHERE r.env = bcs_state_machine_node_runs.env \
                   AND r.run_id = bcs_state_machine_node_runs.run_id \
                   AND r.status = 'running' AND r.record_status = 'active' \
               )",
            self.flavor.set_modified_now()
        );
        let result = self
            .db
            .execute(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(artifact_text),
                    DbValue::from(responded_by),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(run_id),
                    DbValue::from(node_id),
                    DbValue::from(attempt),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine human response record: {error}"))
            })?;
        if result.affected_rows > 0 {
            return Ok(true);
        }
        let rows = self.db.query(DbStatement::with_params(format!(
            "SELECT {SM_NODE_SELECT_COLS} FROM bcs_state_machine_node_runs WHERE env = ? AND run_id = ? AND node_id = ? AND runtime_phase IS NULL AND record_status = 'active' \
             AND EXISTS (SELECT 1 FROM bcs_state_machine_runs r WHERE r.env = bcs_state_machine_node_runs.env AND r.run_id = bcs_state_machine_node_runs.run_id AND r.status = 'running' AND r.record_status = 'active')"),
            vec![DbValue::from(self.env.as_str()), DbValue::from(run_id), DbValue::from(node_id)],
        )).await.map_err(|error| ServiceError::InternalError(format!("human response replay: {error}")))?;
        let Some(node) = rows.into_iter().next().map(row_to_state_machine_node_run).transpose()? else {
            return Ok(false);
        };
        Ok(node.status == StateMachineNodeStatus::Running
            && node.attempt == attempt
            && node.artifact_text.as_deref() == Some(expected_artifact.as_str())
            && node.responded_by.as_deref() == Some(expected_responder.as_str()))
    }

    async fn fail_node_attempt(
        &self,
        run_id: &str,
        node_id: &str,
        attempt: i32,
        error: String,
        completed_at: u64,
    ) -> ServiceResult<bool> {
        let sql = format!(
            "UPDATE bcs_state_machine_node_runs \
             SET status = 'failed', error_message = ?, completed_at_ms = ?, \
                 timeout_deadline_ms = NULL, failure_action = NULL, {} \
             WHERE env = ? AND run_id = ? AND node_id = ? \
               AND attempt = ? AND status = 'running' \
               AND record_status = 'active' \
               AND EXISTS ( \
                 SELECT 1 FROM bcs_state_machine_runs r \
                 WHERE r.env = bcs_state_machine_node_runs.env \
                   AND r.run_id = bcs_state_machine_node_runs.run_id \
                   AND r.status = 'running' AND r.record_status = 'active' \
               )",
            self.flavor.set_modified_now()
        );
        let result = self
            .db
            .execute(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(error),
                    DbValue::from(completed_at),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(run_id),
                    DbValue::from(node_id),
                    DbValue::from(attempt),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine node fail: {error}"))
            })?;
        Ok(result.affected_rows > 0)
    }

    async fn fail_node_attempt_with_action(&self, command: FailStateMachineNodeAttempt) -> ServiceResult<bool> {
        let action = failure_action_name(command.action);
        let sql = format!(
            "UPDATE bcs_state_machine_node_runs SET status = 'failed', error_message = ?, \
             completed_at_ms = ?, failure_action = ?, timeout_deadline_ms = NULL, {} \
             WHERE env = ? AND run_id = ? AND node_id = ? AND attempt = ? AND status = 'running' \
               AND record_status = 'active' \
               AND (? = 'fail_run' OR (attempt >= 0 AND attempt < CASE WHEN max_attempts > 0 THEN max_attempts ELSE 1 END - 1)) \
               AND EXISTS (SELECT 1 FROM bcs_state_machine_runs r \
                 WHERE r.env = bcs_state_machine_node_runs.env AND r.run_id = bcs_state_machine_node_runs.run_id \
                   AND r.status = 'running' AND r.record_status = 'active')",
            self.flavor.set_modified_now(),
        );
        let result = self.db.execute(DbStatement::with_params(sql, vec![
            DbValue::from(command.error), DbValue::from(command.completed_at_ms), DbValue::from(action),
            DbValue::from(self.env.as_str()), DbValue::from(command.run_id), DbValue::from(command.node_id),
            DbValue::from(command.attempt), DbValue::from(action),
        ])).await.map_err(|error| ServiceError::InternalError(format!("state machine node failure action: {error}")))?;
        Ok(result.affected_rows > 0)
    }

    async fn get_node_attempt_failure(&self, run_id: &str, node_id: &str, attempt: i32) -> ServiceResult<Option<StateMachineNodeAttemptFailure>> {
        let sql = format!("SELECT {SM_NODE_SELECT_COLS}, failure_action FROM bcs_state_machine_node_runs \
            WHERE env = ? AND run_id = ? AND node_id = ? AND attempt = ? AND status = 'failed' AND record_status = 'active' LIMIT 1");
        let rows = self.db.query(DbStatement::with_params(sql, vec![DbValue::from(self.env.as_str()),
            DbValue::from(run_id), DbValue::from(node_id), DbValue::from(attempt),
        ])).await.map_err(|error| ServiceError::InternalError(format!("state machine node failure read: {error}")))?;
        rows.into_iter().next().map(|row| {
            let action = match db_get_column_opt::<String>(&row, "failure_action")
                .map_err(|error| ServiceError::InternalError(error.to_string()))?.as_deref()
            {
                None => None,
                Some("retry") => Some(StateMachineFailureAction::Retry),
                Some("fail_run") => Some(StateMachineFailureAction::FailRun),
                Some(_) => return Err(ServiceError::InternalError("unknown persisted node failure action".into())),
            };
            Ok(StateMachineNodeAttemptFailure { node: row_to_state_machine_node_run(row)?, action })
        }).transpose()
    }

    async fn schedule_node_retry(
        &self,
        run_id: &str,
        node_id: &str,
        failed_attempt: i32,
        next_attempt: i32,
    ) -> ServiceResult<bool> {
        let sql = format!(
            "UPDATE bcs_state_machine_node_runs \
             SET status = 'retry_scheduled', attempt = ?, \
                 delivery_request_id = NULL, bot_delivery_run_id = NULL, \
                 artifact_text = NULL, error_message = NULL, failure_action = NULL, runtime_phase = NULL, recovery_lease_owner = NULL, recovery_lease_until_ms = NULL, started_at_ms = NULL, \
                 completed_at_ms = NULL, timeout_deadline_ms = NULL, \
                 {} \
             WHERE env = ? AND run_id = ? AND node_id = ? \
               AND attempt = ? AND status = 'failed' AND (failure_action IS NULL OR failure_action = 'retry') \
               AND record_status = 'active' \
               AND EXISTS ( \
                 SELECT 1 FROM bcs_state_machine_runs r \
                 WHERE r.env = bcs_state_machine_node_runs.env \
                   AND r.run_id = bcs_state_machine_node_runs.run_id \
                   AND r.status = 'running' AND r.record_status = 'active' \
               )",
            self.flavor.set_modified_now()
        );
        let result = self
            .db
            .execute(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(next_attempt),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(run_id),
                    DbValue::from(node_id),
                    DbValue::from(failed_attempt),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine node retry: {error}"))
            })?;
        Ok(result.affected_rows > 0)
    }

    async fn skip_node(&self, run_id: &str, node_id: &str, skipped_at: u64) -> ServiceResult<bool> {
        let sql = format!(
            "UPDATE bcs_state_machine_node_runs \
             SET status = 'skipped', completed_at_ms = ?, \
                 timeout_deadline_ms = NULL, {} \
             WHERE env = ? AND run_id = ? AND node_id = ? \
               AND status IN ('pending', 'ready', 'retry_scheduled') AND record_status = 'active' \
               AND EXISTS ( \
                 SELECT 1 FROM bcs_state_machine_runs r \
                 WHERE r.env = bcs_state_machine_node_runs.env \
                   AND r.run_id = bcs_state_machine_node_runs.run_id \
                   AND r.status = 'running' AND r.record_status = 'active' \
               )",
            self.flavor.set_modified_now()
        );
        let result = self
            .db
            .execute(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(skipped_at),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(run_id),
                    DbValue::from(node_id),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine node skip: {error}"))
            })?;
        Ok(result.affected_rows > 0)
    }

    async fn update_run_status(
        &self,
        run_id: &str,
        status: StateMachineRunStatus,
        output: Option<String>,
        error: Option<String>,
        updated_at: u64,
        completed_at: Option<u64>,
    ) -> ServiceResult<bool> {
        let sql = format!(
            "UPDATE bcs_state_machine_runs \
             SET status = ?, output_text = ?, error_message = ?, \
                 updated_at_ms = ?, completed_at_ms = ?, {} \
             WHERE env = ? AND run_id = ? AND record_status = 'active' \
               AND status NOT IN ('completed', 'failed', 'aborted')",
            self.flavor.set_modified_now()
        );
        let result = self
            .db
            .execute(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(run_status_to_str(status)),
                    DbValue::from(output.as_deref()),
                    DbValue::from(error.as_deref()),
                    DbValue::from(updated_at),
                    optional_u64_value(completed_at),
                    DbValue::from(self.env.as_str()),
                    DbValue::from(run_id),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("state machine run status update: {error}"))
            })?;
        Ok(result.affected_rows > 0)
    }

    async fn upsert_delivery_correlation(
        &self,
        correlation: StateMachineDeliveryCorrelation,
    ) -> ServiceResult<()> {
        let now = current_millis();
        let coalesce_bot_run = match self.flavor {
            DbSqlFlavor::Mysql => "COALESCE(VALUES(bot_delivery_run_id), bot_delivery_run_id)",
            DbSqlFlavor::Sqlite => "COALESCE(excluded.bot_delivery_run_id, bot_delivery_run_id)",
        };
        let correlation_upsert = self.flavor.on_conflict_update(
            &["env", "delivery_request_id"],
            &[
                "state_machine_run_id",
                "node_id",
                "attempt",
                "assignee_bot_id",
                "updated_at_ms",
            ],
            &[
                ("bot_delivery_run_id", coalesce_bot_run),
                ("record_status", "'active'"),
                ("gmt_modified", self.flavor.now()),
            ],
        );
        let sql = format!(
            "INSERT INTO bcs_state_machine_delivery_correlations \
             (env, state_machine_run_id, node_id, attempt, assignee_bot_id, \
              delivery_request_id, bot_delivery_run_id, created_at_ms, \
              updated_at_ms, record_status) \
             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active') \
             {correlation_upsert}"
        );
        self.db
            .execute(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(self.env.as_str()),
                    DbValue::from(correlation.state_machine_run_id.as_str()),
                    DbValue::from(correlation.node_id.as_str()),
                    DbValue::from(correlation.attempt),
                    DbValue::from(correlation.assignee_bot_id.as_str()),
                    DbValue::from(correlation.delivery_request_id.as_str()),
                    DbValue::from(correlation.bot_delivery_run_id.as_deref()),
                    DbValue::from(now),
                    DbValue::from(now),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("delivery correlation upsert: {error}"))
            })?;
        Ok(())
    }

    async fn register_delivery_alias(
        &self,
        delivery_request_id: &str,
        bot_delivery_run_id: String,
    ) -> ServiceResult<()> {
        let now = current_millis();
        let correlation_sql = format!(
            "UPDATE bcs_state_machine_delivery_correlations \
             SET bot_delivery_run_id = ?, updated_at_ms = ?, \
                 {} \
             WHERE env = ? AND delivery_request_id = ? \
               AND record_status = 'active'",
            self.flavor.set_modified_now()
        );
        let node_sql = format!(
            "UPDATE bcs_state_machine_node_runs \
             SET bot_delivery_run_id = ?, {} \
             WHERE env = ? AND delivery_request_id = ? \
               AND record_status = 'active'",
            self.flavor.set_modified_now()
        );
        let results = self
            .db
            .transaction(vec![
                DbTransactionStep::Execute(DbStatement::with_params(
                    correlation_sql,
                    vec![
                        DbValue::from(bot_delivery_run_id.as_str()),
                        DbValue::from(now),
                        DbValue::from(self.env.as_str()),
                        DbValue::from(delivery_request_id),
                    ],
                )),
                DbTransactionStep::Execute(DbStatement::with_params(
                    node_sql,
                    vec![
                        DbValue::from(bot_delivery_run_id.as_str()),
                        DbValue::from(self.env.as_str()),
                        DbValue::from(delivery_request_id),
                    ],
                )),
            ])
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("delivery correlation alias: {error}"))
            })?;
        let correlation_affected = match results.first() {
            Some(DbTransactionStepResult::Executed(result)) => result.affected_rows,
            _ => 0,
        };
        if correlation_affected == 0 {
            return Err(ServiceError::InternalError(format!(
                "delivery correlation not found: {delivery_request_id}"
            )));
        }
        Ok(())
    }

    async fn lookup_delivery_correlation(
        &self,
        run_id: &str,
    ) -> ServiceResult<Option<StateMachineDeliveryCorrelation>> {
        let request_sql = format!(
            "SELECT {SM_CORRELATION_SELECT_COLS} \
             FROM bcs_state_machine_delivery_correlations \
             WHERE env = ? AND delivery_request_id = ? AND record_status = 'active' \
             LIMIT 1"
        );
        let rows = self
            .db
            .query(DbStatement::with_params(
                request_sql,
                vec![DbValue::from(self.env.as_str()), DbValue::from(run_id)],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("delivery correlation lookup: {error}"))
            })?;
        if let Some(row) = rows.into_iter().next() {
            return row_to_delivery_correlation(row).map(Some);
        }

        let bot_run_sql = format!(
            "SELECT {SM_CORRELATION_SELECT_COLS} \
             FROM bcs_state_machine_delivery_correlations \
             WHERE env = ? AND bot_delivery_run_id = ? AND record_status = 'active' \
             LIMIT 1"
        );
        let rows = self
            .db
            .query(DbStatement::with_params(
                bot_run_sql,
                vec![DbValue::from(self.env.as_str()), DbValue::from(run_id)],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("delivery correlation alias lookup: {error}"))
            })?;
        rows.into_iter()
            .next()
            .map(row_to_delivery_correlation)
            .transpose()
    }

    async fn list_expired_running_node_runs(
        &self,
        now_ms: u64,
        timeout_grace_ms: u64,
        limit: usize,
    ) -> ServiceResult<Vec<StateMachineNodeRun>> {
        let sql = "SELECT n.run_id, n.node_id, n.status, n.attempt, n.node_timeout_ms, \
                          n.timeout_deadline_ms, n.max_attempts, n.assignee_bot_id, \
                          n.delivery_request_id, n.bot_delivery_run_id, n.artifact_text, \
                          n.error_message, n.started_at_ms, n.completed_at_ms \
                   FROM bcs_state_machine_node_runs n \
                   INNER JOIN bcs_state_machine_runs r \
                     ON r.env = n.env AND r.run_id = n.run_id \
                   WHERE n.env = ? AND n.status = 'running' \
                     AND n.timeout_deadline_ms IS NOT NULL \
                     AND n.timeout_deadline_ms + ? <= ? \
                     AND n.record_status = 'active' \
                     AND r.status = 'running' AND r.record_status = 'active' \
                   ORDER BY n.timeout_deadline_ms ASC, n.run_id ASC, n.node_id ASC \
                   LIMIT ?";
        let rows = self
            .db
            .query(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(self.env.as_str()),
                    DbValue::from(timeout_grace_ms),
                    DbValue::from(now_ms),
                    DbValue::from(limit as u64),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("expired state machine node list: {error}"))
            })?;
        rows.into_iter()
            .map(row_to_state_machine_node_run)
            .collect()
    }
}

#[async_trait]
impl CollaborationEventRepoPort for MySqlCollaborationStore {
    async fn append_event(
        &self,
        state_machine_run_id: &str,
        node_id: Option<&str>,
        attempt: Option<i32>,
        event_type: &str,
        payload: serde_json::Value,
        created_at: u64,
    ) -> ServiceResult<()> {
        let sql = "INSERT INTO bcs_collaboration_events \
                   (env, state_machine_run_id, node_id, attempt, event_type, \
                    payload_json, created_at_ms, record_status) \
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'active')";
        self.db
            .execute(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(self.env.as_str()),
                    DbValue::from(state_machine_run_id),
                    DbValue::from(node_id),
                    attempt.map(DbValue::from).unwrap_or(DbValue::Null),
                    DbValue::from(event_type),
                    DbValue::from(payload.to_string()),
                    DbValue::from(created_at),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("collaboration event append: {error}"))
            })?;
        Ok(())
    }

    async fn list_events_by_run_and_type(
        &self,
        state_machine_run_id: &str,
        event_type: &str,
    ) -> ServiceResult<Vec<CollaborationEventRecord>> {
        let sql = "SELECT state_machine_run_id, node_id, attempt, event_type, \
                          payload_json, created_at_ms \
                   FROM bcs_collaboration_events \
                   WHERE env = ? AND state_machine_run_id = ? AND event_type = ? \
                     AND record_status = 'active' \
                   ORDER BY id ASC";
        let rows = self
            .db
            .query(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(self.env.as_str()),
                    DbValue::from(state_machine_run_id),
                    DbValue::from(event_type),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("collaboration event list: {error}"))
            })?;
        rows.into_iter().map(row_to_collaboration_event).collect()
    }

    async fn list_events_by_run_node_and_type(
        &self,
        state_machine_run_id: &str,
        node_id: &str,
        event_type: &str,
    ) -> ServiceResult<Vec<CollaborationEventRecord>> {
        let sql = "SELECT state_machine_run_id, node_id, attempt, event_type, \
                          payload_json, created_at_ms \
                   FROM bcs_collaboration_events \
                   WHERE env = ? AND state_machine_run_id = ? AND node_id = ? \
                     AND event_type = ? AND record_status = 'active' \
                   ORDER BY id ASC";
        let rows = self
            .db
            .query(DbStatement::with_params(
                sql,
                vec![
                    DbValue::from(self.env.as_str()),
                    DbValue::from(state_machine_run_id),
                    DbValue::from(node_id),
                    DbValue::from(event_type),
                ],
            ))
            .await
            .map_err(|error| {
                ServiceError::InternalError(format!("collaboration event list by node: {error}"))
            })?;
        rows.into_iter().map(row_to_collaboration_event).collect()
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

fn run_insert_params(env: &str, run: &StateMachineRun) -> ServiceResult<Vec<DbValue>> {
    let opening_message_override_json = run
        .opening_message_override
        .as_ref()
        .map(serde_json::to_string)
        .transpose()
        .map_err(|error| {
            ServiceError::InternalError(format!(
                "serialize state-machine opening_message_override: {error}"
            ))
        })?;
    Ok(vec![
        DbValue::from(env),
        DbValue::from(run.run_id.as_str()),
        DbValue::from(run.root_run_id.as_deref()),
        DbValue::from(run.rerun_of.as_deref()),
        DbValue::from(run.definition_id.as_str()),
        DbValue::from(run.definition_version),
        DbValue::from(run.group_id.as_str()),
        DbValue::from(run.group_version),
        DbValue::from(run.session_id.as_str()),
        run.session_activation_count
            .map(DbValue::from)
            .unwrap_or(DbValue::Null),
        DbValue::from(run.created_by.as_deref()),
        DbValue::from(run_status_to_str(run.status)),
        DbValue::from(run.input.to_string()),
        DbValue::from(opening_message_override_json.as_deref()),
        DbValue::from(run.output.as_deref()),
        DbValue::from(run.error.as_deref()),
        DbValue::from(run.created_at),
        DbValue::from(run.updated_at),
        optional_u64_value(run.completed_at),
    ])
}

fn build_guarded_node_runs_inserts(
    env: &str,
    run_id: &str,
    nodes: &[StateMachineNodeRun],
) -> Vec<DbTransactionStep> {
    // 48 * 17 + 2 bind parameters stays below SQLite's legacy 999 limit.
    // Both dialects accept this derived UNION ALL table; the outer guard is
    // evaluated once per chunk inside the existing Session-locked transaction.
    const COLUMNS: &str = "env, run_id, node_id, status, attempt, node_timeout_ms, \
        timeout_deadline_ms, max_attempts, assignee_bot_id, outcome, responded_by, \
        delivery_request_id, bot_delivery_run_id, artifact_text, error_message, \
        started_at_ms, completed_at_ms, record_status";
    let first_row = COLUMNS.split(", ").enumerate().map(|(index, column)| {
        format!("{} AS {}", if index == 17 { "'active'" } else { "?" }, column)
    }).collect::<Vec<_>>().join(", ");
    nodes.chunks(48).map(|chunk| {
        let mut rows = vec![format!("SELECT {first_row}")];
        rows.extend((1..chunk.len()).map(|_| "SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active'".into()));
        let sql = format!("INSERT INTO bcs_state_machine_node_runs ({COLUMNS}) \
            SELECT batch.* FROM ({}) AS batch WHERE EXISTS ( \
                SELECT 1 FROM bcs_state_machine_runs \
                WHERE env = ? AND run_id = ? AND record_status = 'active')", rows.join(" UNION ALL "));
        let mut params = Vec::with_capacity(chunk.len() * 17 + 2);
        for node in chunk { params.extend(node_insert_params(env, run_id, node)); }
        params.extend([DbValue::from(env), DbValue::from(run_id)]);
        DbTransactionStep::Execute(DbStatement::with_params(sql, params))
    }).collect()
}

fn build_node_runs_insert(
    env: &str,
    run_id: &str,
    nodes: &[StateMachineNodeRun],
) -> Option<(String, Vec<DbValue>)> {
    if nodes.is_empty() {
        return None;
    }
    let placeholders = nodes
        .iter()
        .map(|_| "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active')")
        .collect::<Vec<_>>()
        .join(", ");
    let sql = format!(
        "INSERT INTO bcs_state_machine_node_runs \
         (env, run_id, node_id, status, attempt, node_timeout_ms, \
          timeout_deadline_ms, max_attempts, assignee_bot_id, outcome, responded_by, \
          delivery_request_id, bot_delivery_run_id, artifact_text, error_message, \
          started_at_ms, completed_at_ms, record_status) \
         VALUES {placeholders}"
    );
    let mut params = Vec::with_capacity(nodes.len() * 17);
    for node in nodes {
        params.extend(node_insert_params(env, run_id, node));
    }
    Some((sql, params))
}

fn node_insert_params(
    env: &str,
    run_id: &str,
    node: &StateMachineNodeRun,
) -> Vec<DbValue> {
    vec![
        DbValue::from(env),
        DbValue::from(run_id),
        DbValue::from(node.node_id.as_str()),
        DbValue::from(node_status_to_str(node.status)),
        DbValue::from(node.attempt),
        optional_u64_value(node.node_timeout_ms),
        optional_u64_value(node.timeout_deadline_ms),
        DbValue::from(node.max_attempts),
        DbValue::from(node.assignee_bot_id.as_deref().unwrap_or("")),
        DbValue::from(node.outcome.as_deref()),
        DbValue::from(node.responded_by.as_deref()),
        DbValue::from(node.delivery_request_id.as_deref()),
        DbValue::from(node.bot_delivery_run_id.as_deref()),
        DbValue::from(node.artifact_text.as_deref()),
        DbValue::from(node.error.as_deref()),
        optional_u64_value(node.started_at),
        optional_u64_value(node.completed_at),
    ]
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

#[derive(Clone)]
pub struct DbCollaborationTemplateRepo {
    db: Arc<dyn DbPlugin>,
    env: String,
}

impl DbCollaborationTemplateRepo {
    pub fn new(db: Arc<dyn DbPlugin>, env: impl Into<String>) -> Self {
        Self {
            db,
            env: env.into(),
        }
    }
}

#[async_trait]
impl CollaborationTemplateRepoPort for DbCollaborationTemplateRepo {
    async fn list_entries(&self) -> ServiceResult<Vec<CollaborationTemplateEntry>> {
        let rows = self
            .db
            .query(DbStatement::with_params(
                "SELECT template_id, priority \
                   FROM bcs_collaboration_templates \
                  WHERE env = ? \
                    AND visibility = 'public' \
                    AND record_status = 'active' \
                  ORDER BY priority, template_id",
                vec![DbValue::from(self.env.clone())],
            ))
            .await
            .map_err(|error| db_plugin_error("list templates", error))?;

        let mut entries = Vec::with_capacity(rows.len());
        let mut ids = Vec::with_capacity(rows.len());
        for row in rows {
            let id = db_string(&row, "template_id")?;
            let priority = template_priority_from_row(&row)?;
            ids.push(id.clone());
            entries.push(CollaborationTemplateEntry {
                id,
                tags: Vec::new(),
                priority,
                available_languages: Vec::new(),
            });
        }
        if ids.is_empty() {
            return Ok(entries);
        }

        let tags_by_template = self.tags_for_templates(&ids).await?;
        let languages_by_template = self.languages_for_templates(&ids).await?;
        for entry in &mut entries {
            entry.tags = tags_by_template.get(&entry.id).cloned().unwrap_or_default();
            entry.available_languages = languages_by_template
                .get(&entry.id)
                .cloned()
                .unwrap_or_default();
        }

        Ok(entries)
    }

    async fn get_raw_yaml(&self, id: &str, lang: &str) -> ServiceResult<Option<String>> {
        let rows = self
            .db
            .query(DbStatement::with_params(
                "SELECT c.yaml_text \
                   FROM bcs_collaboration_template_contents c \
                   JOIN bcs_collaboration_templates t \
                     ON t.env = c.env AND t.template_id = c.template_id \
                  WHERE c.env = ? \
                    AND c.template_id = ? \
                    AND c.lang = ? \
                    AND c.record_status = 'active' \
                    AND t.record_status = 'active' \
                    AND t.visibility = 'public' \
                  LIMIT 1",
                vec![
                    DbValue::from(self.env.clone()),
                    DbValue::from(id.to_string()),
                    DbValue::from(lang.to_string()),
                ],
            ))
            .await
            .map_err(|error| db_plugin_error("get template YAML", error))?;

        rows.first()
            .map(|row| db_string(row, "yaml_text"))
            .transpose()
    }

    async fn available_languages(&self, id: &str) -> ServiceResult<Vec<String>> {
        let rows = self
            .db
            .query(DbStatement::with_params(
                "SELECT c.lang \
                   FROM bcs_collaboration_template_contents c \
                   JOIN bcs_collaboration_templates t \
                     ON t.env = c.env AND t.template_id = c.template_id \
                  WHERE c.env = ? \
                    AND c.template_id = ? \
                    AND c.record_status = 'active' \
                    AND t.record_status = 'active' \
                    AND t.visibility = 'public' \
                  ORDER BY c.lang",
                vec![
                    DbValue::from(self.env.clone()),
                    DbValue::from(id.to_string()),
                ],
            ))
            .await
            .map_err(|error| db_plugin_error("list template languages", error))?;
        collect_string_column(rows, "lang")
    }

    async fn supported_languages(&self) -> ServiceResult<Vec<String>> {
        let rows = self
            .db
            .query(DbStatement::with_params(
                "SELECT DISTINCT c.lang \
                   FROM bcs_collaboration_template_contents c \
                   JOIN bcs_collaboration_templates t \
                     ON t.env = c.env AND t.template_id = c.template_id \
                  WHERE c.env = ? \
                    AND c.record_status = 'active' \
                    AND t.record_status = 'active' \
                    AND t.visibility = 'public' \
                  ORDER BY c.lang",
                vec![DbValue::from(self.env.clone())],
            ))
            .await
            .map_err(|error| db_plugin_error("list supported template languages", error))?;
        collect_string_column(rows, "lang")
    }
}

impl DbCollaborationTemplateRepo {
    async fn tags_for_templates(
        &self,
        ids: &[String],
    ) -> ServiceResult<BTreeMap<String, Vec<String>>> {
        let rows = self
            .db
            .query(DbStatement::with_params(
                format!(
                    "SELECT template_id, tag \
                       FROM bcs_collaboration_template_tags \
                      WHERE env = ? AND template_id IN ({}) \
                      ORDER BY template_id, tag",
                    placeholders(ids.len())
                ),
                env_and_ids_params(&self.env, ids),
            ))
            .await
            .map_err(|error| db_plugin_error("list template tags", error))?;

        let mut tags_by_template: BTreeMap<String, Vec<String>> = BTreeMap::new();
        for row in rows {
            let id = db_string(&row, "template_id")?;
            let tag = db_string(&row, "tag")?;
            tags_by_template.entry(id).or_default().push(tag);
        }
        Ok(tags_by_template)
    }

    async fn languages_for_templates(
        &self,
        ids: &[String],
    ) -> ServiceResult<BTreeMap<String, Vec<String>>> {
        let rows = self
            .db
            .query(DbStatement::with_params(
                format!(
                    "SELECT template_id, lang \
                       FROM bcs_collaboration_template_contents \
                      WHERE env = ? \
                        AND record_status = 'active' \
                        AND template_id IN ({}) \
                      ORDER BY template_id, lang",
                    placeholders(ids.len())
                ),
                env_and_ids_params(&self.env, ids),
            ))
            .await
            .map_err(|error| db_plugin_error("list template content languages", error))?;

        let mut languages_by_template: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
        for row in rows {
            let id = db_string(&row, "template_id")?;
            let lang = db_string(&row, "lang")?;
            languages_by_template.entry(id).or_default().insert(lang);
        }
        Ok(languages_by_template
            .into_iter()
            .map(|(id, languages)| (id, languages.into_iter().collect()))
            .collect())
    }
}

fn collect_string_column(rows: Vec<DbRow>, column: &str) -> ServiceResult<Vec<String>> {
    rows.into_iter()
        .map(|row| db_string(&row, column))
        .collect()
}

fn template_priority_from_row(row: &DbRow) -> ServiceResult<u32> {
    let priority = db_u64(row, "priority")?;
    u32::try_from(priority).map_err(|error| {
        ServiceError::InternalError(format!(
            "template priority out of range: {priority} ({error})"
        ))
    })
}

fn placeholders(count: usize) -> String {
    std::iter::repeat_n("?", count)
        .collect::<Vec<_>>()
        .join(", ")
}

fn env_and_ids_params(env: &str, ids: &[String]) -> Vec<DbValue> {
    let mut params = Vec::with_capacity(ids.len() + 1);
    params.push(DbValue::from(env.to_string()));
    params.extend(ids.iter().cloned().map(DbValue::from));
    params
}

fn db_plugin_error(action: &str, error: DbError) -> ServiceError {
    ServiceError::InternalError(format!("template database {action}: {error}"))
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
mod tests {
    use super::*;
    use bcs_db_api::DbPlugin;
    use bcs_db_local::LocalSqliteDbPlugin;
    use bcs_service_api::{
        CollaborationTemplateRepoPort, StateMachineDefinitionRepoPort, StateMachineRunRepoPort,
    };

    async fn sqlite_template_repo()
    -> Result<(Arc<dyn DbPlugin>, DbCollaborationTemplateRepo), Box<dyn std::error::Error>> {
        let db: Arc<dyn DbPlugin> = Arc::new(LocalSqliteDbPlugin::new()?);
        db.execute(DbStatement::new(
            "CREATE TABLE bcs_collaboration_templates (
                env TEXT NOT NULL,
                template_id TEXT NOT NULL,
                visibility TEXT NOT NULL,
                priority INTEGER NOT NULL,
                record_status TEXT NOT NULL,
                PRIMARY KEY (env, template_id)
            )",
        ))
        .await?;
        db.execute(DbStatement::new(
            "CREATE TABLE bcs_collaboration_template_contents (
                env TEXT NOT NULL,
                template_id TEXT NOT NULL,
                lang TEXT NOT NULL,
                yaml_text TEXT NOT NULL,
                record_status TEXT NOT NULL,
                PRIMARY KEY (env, template_id, lang)
            )",
        ))
        .await?;
        db.execute(DbStatement::new(
            "CREATE TABLE bcs_collaboration_template_tags (
                env TEXT NOT NULL,
                template_id TEXT NOT NULL,
                tag TEXT NOT NULL,
                PRIMARY KEY (env, template_id, tag)
            )",
        ))
        .await?;

        Ok((db.clone(), DbCollaborationTemplateRepo::new(db, "dev")))
    }

    async fn sqlite_state_machine_store()
    -> Result<(Arc<dyn DbPlugin>, MySqlCollaborationStore), Box<dyn std::error::Error>> {
        let db: Arc<dyn DbPlugin> = Arc::new(LocalSqliteDbPlugin::new()?);
        db.execute(DbStatement::new(
            "CREATE TABLE bcs_group_sessions (
                env TEXT NOT NULL,
                session_id TEXT NOT NULL,
                group_id TEXT NOT NULL DEFAULT 'group',
                session_kind TEXT NOT NULL DEFAULT 'chat',
                status TEXT NOT NULL DEFAULT 'running',
                input TEXT DEFAULT NULL,
                output TEXT DEFAULT NULL,
                error_message TEXT DEFAULT NULL,
                activation_count INTEGER NOT NULL DEFAULT 1,
                completed_at INTEGER DEFAULT NULL,
                gmt_modified TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(env, session_id)
            )",
        ))
        .await?;
        db.execute(DbStatement::new(
            "CREATE TABLE bcs_state_machine_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                gmt_create TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                gmt_modified TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                env TEXT NOT NULL,
                run_id TEXT NOT NULL,
                root_run_id TEXT DEFAULT NULL,
                rerun_of TEXT DEFAULT NULL,
                definition_id TEXT NOT NULL,
                definition_version INTEGER NOT NULL,
                group_id TEXT NOT NULL,
                group_version INTEGER NOT NULL,
                session_id TEXT NOT NULL,
                session_activation_count INTEGER DEFAULT NULL,
                created_by TEXT DEFAULT NULL,
                status TEXT NOT NULL,
                input_json TEXT DEFAULT NULL,
                opening_message_override_json TEXT DEFAULT NULL,
                output_text TEXT DEFAULT NULL,
                error_message TEXT DEFAULT NULL,
                created_at_ms INTEGER NOT NULL,
                updated_at_ms INTEGER NOT NULL,
                completed_at_ms INTEGER DEFAULT NULL,
                record_status TEXT NOT NULL DEFAULT 'active',
                UNIQUE(env, run_id),
                UNIQUE(env, rerun_of)
            )",
        ))
        .await?;
        db.execute(DbStatement::new(
            "CREATE TABLE bcs_state_machine_definition_snapshots (
                env TEXT NOT NULL,
                run_id TEXT NOT NULL,
                group_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                group_version INTEGER NOT NULL,
                definition_id TEXT NOT NULL,
                definition_version INTEGER NOT NULL,
                definition_content_hash TEXT NOT NULL,
                snapshot_blob_id TEXT DEFAULT NULL,
                snapshot_json TEXT DEFAULT NULL,
                execution_plan_json TEXT DEFAULT NULL,
                execution_plan_content_hash TEXT DEFAULT NULL,
                execution_plan_compiler_version TEXT DEFAULT NULL,
                resolved_participant_bindings_json TEXT DEFAULT NULL,
                source_format TEXT NOT NULL DEFAULT 'yaml',
                UNIQUE(env, run_id)
            )",
        ))
        .await?;
        db.execute(DbStatement::new(
            "CREATE TABLE bcs_state_machine_node_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                gmt_create TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                gmt_modified TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                env TEXT NOT NULL,
                run_id TEXT NOT NULL,
                node_id TEXT NOT NULL,
                status TEXT NOT NULL,
                attempt INTEGER NOT NULL DEFAULT 0,
                node_timeout_ms INTEGER DEFAULT NULL,
                timeout_deadline_ms INTEGER DEFAULT NULL,
                max_attempts INTEGER NOT NULL DEFAULT 1,
                assignee_bot_id TEXT NOT NULL,
                outcome TEXT DEFAULT NULL,
                responded_by TEXT DEFAULT NULL,
                delivery_request_id TEXT DEFAULT NULL,
                bot_delivery_run_id TEXT DEFAULT NULL,
                artifact_text TEXT DEFAULT NULL,
                runtime_phase TEXT DEFAULT NULL,
                error_message TEXT DEFAULT NULL,
                started_at_ms INTEGER DEFAULT NULL,
                completed_at_ms INTEGER DEFAULT NULL,
                record_status TEXT NOT NULL DEFAULT 'active',
                UNIQUE(env, run_id, node_id)
            )",
        ))
        .await?;

        Ok((
            db.clone(),
            MySqlCollaborationStore::sqlite(db, "dev".to_string()),
        ))
    }

    #[tokio::test]
    async fn sqlite_store_marks_node_running_with_cas_sql() -> Result<(), Box<dyn std::error::Error>>
    {
        let (db, store) = sqlite_state_machine_store().await?;
        db.execute(DbStatement::with_params(
            "INSERT INTO bcs_group_sessions (env, session_id) VALUES (?, ?)",
            vec![DbValue::from("dev"), DbValue::from("session")],
        ))
        .await?;
        let run = StateMachineRun {
            run_id: "run-sqlite-cas".to_string(),
            root_run_id: Some("run-sqlite-cas".to_string()),
            rerun_of: None,
            definition_id: "definition".to_string(),
            definition_version: 1,
            group_id: "group".to_string(),
            group_version: 1,
            session_id: "session".to_string(),
            session_activation_count: None,
            created_by: None,
            status: StateMachineRunStatus::Running,
            input: serde_json::Value::Null,
            opening_message_override: None,
            output: None,
            error: None,
            created_at: 1_000,
            updated_at: 1_000,
            completed_at: None,
        };
        let node = StateMachineNodeRun {
            run_id: run.run_id.clone(),
            node_id: "answer".to_string(),
            status: StateMachineNodeStatus::Pending,
            attempt: 0,
            node_timeout_ms: Some(120_000),
            timeout_deadline_ms: None,
            max_attempts: 2,
            assignee_bot_id: Some("bot-a".to_string()),
            outcome: None,
            responded_by: None,
            delivery_request_id: None,
            bot_delivery_run_id: None,
            artifact_text: None,
            error: None,
            started_at: None,
            completed_at: None,
        };
        assert!(
            store
                .create_run_if_session_idle(run, vec![node])
                .await?
        );
        assert!(
            !store
                .create_run_if_session_idle(
                    StateMachineRun {
                        run_id: "run-sqlite-concurrent".to_string(),
                        root_run_id: Some("run-sqlite-concurrent".to_string()),
                        rerun_of: None,
                        definition_id: "definition".to_string(),
                        definition_version: 1,
                        group_id: "group".to_string(),
                        group_version: 1,
                        session_id: "session".to_string(),
                        session_activation_count: None,
                        created_by: None,
                        status: StateMachineRunStatus::Running,
                        input: serde_json::Value::Null,
                        opening_message_override: None,
                        output: None,
                        error: None,
                        created_at: 1_001,
                        updated_at: 1_001,
                        completed_at: None,
                    },
                    Vec::new(),
                )
                .await?
        );

        let marked = store
            .mark_node_running_if_run_active(
                "run-sqlite-cas",
                "answer",
                0,
                "delivery-1".to_string(),
                2_000,
            )
            .await?;

        assert!(marked);
        let node = store
            .get_node_run("run-sqlite-cas", "answer")
            .await?
            .expect("node exists");
        assert_eq!(node.status, StateMachineNodeStatus::Running);
        assert_eq!(node.delivery_request_id.as_deref(), Some("delivery-1"));
        assert_eq!(node.started_at, Some(2_000));
        assert_eq!(node.timeout_deadline_ms, Some(122_000));

        let recorded = store
            .record_node_artifact_if_running("run-sqlite-cas", "answer", 0, "candidate".to_string())
            .await?;
        assert!(recorded);
        let node = store
            .get_node_run("run-sqlite-cas", "answer")
            .await?
            .expect("node exists");
        assert_eq!(node.status, StateMachineNodeStatus::Running);
        assert_eq!(node.artifact_text.as_deref(), Some("candidate"));

        Ok(())
    }

    #[tokio::test]
    async fn sqlite_store_round_trips_and_rejects_invalid_run_opening_message_overrides()
    -> Result<(), Box<dyn std::error::Error>> {
        let (db, store) = sqlite_state_machine_store().await?;
        let opening_messages = vec![
            None,
            Some(OpeningMessage::Text("Run {{bcs.run_id}}".to_string())),
            Some(serde_json::from_value(serde_json::json!({
                "type": "card",
                "component": "partnerCard.OneShotSummary",
                "params": {"runId": "{{bcs.run_id}}"}
            }))?),
            Some(serde_json::from_value(serde_json::json!({
                "type": "panel",
                "component": "partnerPanel.OneShotRunView",
                "params": {"runId": "{{bcs.run_id}}"},
                "tab": {"title": "One Shot", "closable": true}
            }))?),
        ];

        for (index, opening_message_override) in opening_messages.into_iter().enumerate() {
            let run_id = format!("run-opening-{index}");
            let run = StateMachineRun {
                run_id: run_id.clone(),
                root_run_id: Some(run_id.clone()),
                rerun_of: None,
                definition_id: "definition".to_string(),
                definition_version: 1,
                group_id: "group".to_string(),
                group_version: 1,
                session_id: format!("session-opening-{index}"),
                session_activation_count: None,
                created_by: None,
                status: StateMachineRunStatus::Running,
                input: serde_json::Value::Null,
                opening_message_override: opening_message_override.clone(),
                output: None,
                error: None,
                created_at: index as u64 + 1,
                updated_at: index as u64 + 1,
                completed_at: None,
            };
            store.create_run(run, Vec::new()).await?;
            assert_eq!(
                store
                    .get_run(&run_id)
                    .await?
                    .expect("round-tripped run")
                    .opening_message_override,
                opening_message_override
            );
        }

        db.execute(DbStatement::with_params(
            "UPDATE bcs_state_machine_runs \
             SET opening_message_override_json = ? WHERE env = ? AND run_id = ?",
            vec![
                DbValue::from("{invalid"),
                DbValue::from("dev"),
                DbValue::from("run-opening-0"),
            ],
        ))
        .await?;
        let error = store
            .get_run("run-opening-0")
            .await
            .expect_err("invalid persisted override must fail the read");
        assert!(error.to_string().contains("opening_message_override_json"));
        Ok(())
    }

    #[tokio::test]
    async fn sqlite_one_shot_rerun_atomically_inherits_source_opening_message_override()
    -> Result<(), Box<dyn std::error::Error>> {
        let (db, store) = sqlite_state_machine_store().await?;
        db.execute(DbStatement::with_params(
            "INSERT INTO bcs_group_sessions \
             (env, session_id, group_id, session_kind, status, activation_count) \
             VALUES (?, ?, ?, 'chat', 'running', 1)",
            vec![
                DbValue::from("dev"),
                DbValue::from("session-one-shot-rerun"),
                DbValue::from("group"),
            ],
        ))
        .await?;
        let definition: CollaborationDefinition = serde_yaml::from_str(
            r#"
api_version: bcs.collaboration/v1
id: definition
version: 1
name: One-Shot Rerun Definition
runtime:
  kind: chat
"#,
        )?;
        let opening_message: OpeningMessage = serde_json::from_value(serde_json::json!({
            "type": "panel",
            "component": "partnerPanel.OneShotRunView",
            "params": {"runId": "{{bcs.run_id}}"}
        }))?;
        let source = StateMachineRun {
            run_id: "run-one-shot-source".to_string(),
            root_run_id: Some("run-one-shot-source".to_string()),
            rerun_of: None,
            definition_id: "definition".to_string(),
            definition_version: 1,
            group_id: "group".to_string(),
            group_version: 1,
            session_id: "session-one-shot-rerun".to_string(),
            session_activation_count: None,
            created_by: None,
            status: StateMachineRunStatus::Failed,
            input: serde_json::Value::Null,
            opening_message_override: Some(opening_message.clone()),
            output: None,
            error: Some("failed".to_string()),
            created_at: 1,
            updated_at: 2,
            completed_at: Some(2),
        };
        store.create_run(source.clone(), Vec::new()).await?;
        store
            .save_run_snapshot(&source, 1, &definition, None, None)
            .await?;
        let mut child = source.clone();
        child.run_id = "run-one-shot-child".to_string();
        child.rerun_of = Some(source.run_id.clone());
        child.status = StateMachineRunStatus::Pending;
        child.opening_message_override = None;
        child.error = None;
        child.created_at = 3;
        child.updated_at = 3;
        child.completed_at = None;

        assert!(matches!(
            store
                .create_rerun_if_session_idle(CreateStateMachineRerun {
                    source_run_id: source.run_id,
                    run: child.clone(),
                    nodes: Vec::new(),
                    reactivate_service_session: false,
                })
                .await?,
            CreateStateMachineRerunOutcome::Created
        ));
        assert_eq!(
            store
                .get_run(&child.run_id)
                .await?
                .expect("rerun child")
                .opening_message_override,
            Some(opening_message)
        );
        Ok(())
    }

    #[tokio::test]
    async fn sqlite_store_reactivates_session_creates_one_rerun_and_copies_snapshot_atomically()
    -> Result<(), Box<dyn std::error::Error>> {
        let (db, store) = sqlite_state_machine_store().await?;
        db.execute(DbStatement::with_params(
            "INSERT INTO bcs_group_sessions \
             (env, session_id, group_id, session_kind, status, activation_count) \
             VALUES (?, ?, ?, 'service_invocation', 'completed', 1)",
            vec![
                DbValue::from("dev"),
                DbValue::from("session-rerun"),
                DbValue::from("group"),
            ],
        ))
        .await?;
        let definition: CollaborationDefinition = serde_yaml::from_str(
            r#"
api_version: bcs.collaboration/v1
id: definition
version: 1
name: Rerun Definition
runtime:
  kind: chat
"#,
        )?;
        let mut source = StateMachineRun {
            run_id: "run-source".to_string(),
            root_run_id: Some("run-source".to_string()),
            rerun_of: None,
            definition_id: "definition".to_string(),
            definition_version: 1,
            group_id: "group".to_string(),
            group_version: 1,
            session_id: "session-rerun".to_string(),
            session_activation_count: Some(1),
            created_by: None,
            status: StateMachineRunStatus::Failed,
            input: serde_json::json!({"question": "retry"}),
            opening_message_override: None,
            output: None,
            error: Some("failed".to_string()),
            created_at: 1,
            updated_at: 2,
            completed_at: Some(2),
        };
        let mut completed_source = source.clone();
        completed_source.run_id = "run-completed-source".to_string();
        completed_source.root_run_id = Some(completed_source.run_id.clone());
        completed_source.status = StateMachineRunStatus::Completed;
        completed_source.error = None;
        store
            .create_run(completed_source.clone(), Vec::new())
            .await?;
        store
            .save_run_snapshot(&completed_source, 1, &definition, None, None)
            .await?;
        let mut rejected_child = completed_source.clone();
        rejected_child.run_id = "run-completed-child".to_string();
        rejected_child.rerun_of = Some(completed_source.run_id.clone());
        rejected_child.session_activation_count = Some(2);
        rejected_child.status = StateMachineRunStatus::Pending;
        rejected_child.completed_at = None;
        assert!(matches!(
            store
                .create_rerun_if_session_idle(CreateStateMachineRerun {
                    source_run_id: completed_source.run_id,
                    run: rejected_child,
                    nodes: Vec::new(),
                    reactivate_service_session: true,
                })
                .await?,
            CreateStateMachineRerunOutcome::Conflict
        ));

        store.create_run(source.clone(), Vec::new()).await?;
        store
            .save_run_snapshot(&source, 1, &definition, None, None)
            .await?;

        let mut child = source.clone();
        child.run_id = "run-child".to_string();
        child.rerun_of = Some(source.run_id.clone());
        child.session_activation_count = Some(2);
        child.status = StateMachineRunStatus::Pending;
        child.error = None;
        child.created_at = 3;
        child.updated_at = 3;
        child.completed_at = None;
        let command = CreateStateMachineRerun {
            source_run_id: source.run_id.clone(),
            run: child.clone(),
            nodes: Vec::new(),
            reactivate_service_session: true,
        };
        assert!(matches!(
            store.create_rerun_if_session_idle(command.clone()).await?,
            CreateStateMachineRerunOutcome::Created
        ));
        assert!(store.get_run_snapshot(&child.run_id).await?.is_some());
        let session_rows = db
            .query(DbStatement::with_params(
                "SELECT status, activation_count \
                 FROM bcs_group_sessions WHERE env = ? AND session_id = ?",
                vec![DbValue::from("dev"), DbValue::from("session-rerun")],
            ))
            .await?;
        let session_row = session_rows.first().expect("reactivated session row");
        assert_eq!(db_string(session_row, "status")?, "running");
        assert_eq!(db_i32(session_row, "activation_count")?, 2);
        assert!(matches!(
            store.create_rerun_if_session_idle(command).await?,
            CreateStateMachineRerunOutcome::Existing(existing)
                if existing.run_id == child.run_id
        ));

        source.run_id = "run-other-source".to_string();
        source.root_run_id = Some(source.run_id.clone());
        source.created_at = 4;
        source.updated_at = 4;
        store.create_run(source.clone(), Vec::new()).await?;
        store
            .save_run_snapshot(&source, 1, &definition, None, None)
            .await?;
        let mut other_child = child;
        other_child.run_id = "run-other-child".to_string();
        other_child.root_run_id = Some(source.run_id.clone());
        other_child.rerun_of = Some(source.run_id.clone());
        other_child.session_activation_count = Some(3);
        assert!(matches!(
            store
                .create_rerun_if_session_idle(CreateStateMachineRerun {
                    source_run_id: source.run_id,
                    run: other_child,
                    nodes: Vec::new(),
                    reactivate_service_session: true,
                })
                .await?,
            CreateStateMachineRerunOutcome::Conflict
        ));
        Ok(())
    }

    async fn insert_template(
        db: &dyn DbPlugin,
        id: &str,
        visibility: &str,
        priority: i64,
        status: &str,
    ) -> Result<(), Box<dyn std::error::Error>> {
        db.execute(DbStatement::with_params(
            "INSERT INTO bcs_collaboration_templates \
             (env, template_id, visibility, priority, record_status) VALUES (?, ?, ?, ?, ?)",
            vec![
                DbValue::from("dev"),
                DbValue::from(id.to_string()),
                DbValue::from(visibility.to_string()),
                DbValue::from(priority),
                DbValue::from(status.to_string()),
            ],
        ))
        .await?;
        Ok(())
    }

    async fn insert_template_content(
        db: &dyn DbPlugin,
        id: &str,
        lang: &str,
        yaml: &str,
        status: &str,
    ) -> Result<(), Box<dyn std::error::Error>> {
        db.execute(DbStatement::with_params(
            "INSERT INTO bcs_collaboration_template_contents \
             (env, template_id, lang, yaml_text, record_status) VALUES (?, ?, ?, ?, ?)",
            vec![
                DbValue::from("dev"),
                DbValue::from(id.to_string()),
                DbValue::from(lang.to_string()),
                DbValue::from(yaml.to_string()),
                DbValue::from(status.to_string()),
            ],
        ))
        .await?;
        Ok(())
    }

    async fn insert_template_tag(
        db: &dyn DbPlugin,
        id: &str,
        tag: &str,
    ) -> Result<(), Box<dyn std::error::Error>> {
        db.execute(DbStatement::with_params(
            "INSERT INTO bcs_collaboration_template_tags (env, template_id, tag) VALUES (?, ?, ?)",
            vec![
                DbValue::from("dev"),
                DbValue::from(id.to_string()),
                DbValue::from(tag.to_string()),
            ],
        ))
        .await?;
        Ok(())
    }

    #[tokio::test]
    async fn template_repo_reads_only_active_public_templates()
    -> Result<(), Box<dyn std::error::Error>> {
        let (db, repo) = sqlite_template_repo().await?;
        insert_template(db.as_ref(), "public-template", "public", 10, "active").await?;
        insert_template(db.as_ref(), "private-template", "private", 20, "active").await?;
        insert_template(db.as_ref(), "deleted-template", "public", 30, "deleted").await?;
        insert_template_content(
            db.as_ref(),
            "public-template",
            "zh-CN",
            "name: Public\nruntime:\n  kind: chat\n",
            "active",
        )
        .await?;
        insert_template_content(
            db.as_ref(),
            "public-template",
            "en-US",
            "name: Public\nruntime:\n  kind: chat\n",
            "active",
        )
        .await?;
        insert_template_content(
            db.as_ref(),
            "private-template",
            "zh-CN",
            "name: Private\nruntime:\n  kind: chat\n",
            "active",
        )
        .await?;
        insert_template_content(
            db.as_ref(),
            "deleted-template",
            "zh-CN",
            "name: Deleted\nruntime:\n  kind: chat\n",
            "active",
        )
        .await?;
        insert_template_tag(db.as_ref(), "public-template", "qa").await?;

        let entries = repo.list_entries().await?;
        assert_eq!(entries.len(), 1);
        assert_eq!(entries[0].id, "public-template");
        assert_eq!(entries[0].tags, vec!["qa"]);
        assert_eq!(entries[0].available_languages, vec!["en-US", "zh-CN"]);

        assert_eq!(
            repo.supported_languages().await?,
            vec!["en-US".to_string(), "zh-CN".to_string()]
        );
        assert_eq!(
            repo.available_languages("private-template").await?,
            Vec::<String>::new()
        );
        assert!(
            repo.get_raw_yaml("public-template", "zh-CN")
                .await?
                .is_some()
        );
        assert!(
            repo.get_raw_yaml("private-template", "zh-CN")
                .await?
                .is_none()
        );
        assert!(
            repo.get_raw_yaml("deleted-template", "zh-CN")
                .await?
                .is_none()
        );

        Ok(())
    }

    #[tokio::test]
    async fn memory_store_preserves_source_yaml_and_rejects_same_version_source_mismatch() {
        let store = MemoryCollaborationStore::new();
        let source_yaml = r#"
api_version: bcs.collaboration/v1
id: def-source
version: 1
name: Source Definition
runtime:
  kind: chat
"#;
        let definition: CollaborationDefinition = serde_yaml::from_str(source_yaml).unwrap();
        store
            .upsert_with_source_yaml(definition.clone(), source_yaml.to_string())
            .await
            .unwrap();

        let record = store.get_record("def-source", 1).await.unwrap().unwrap();
        assert_eq!(record.source_format.as_deref(), Some("yaml"));
        assert_eq!(record.yaml_text.as_deref(), Some(source_yaml));

        let source_yaml_with_comment = r#"
# same normalized definition, different authoring source
api_version: bcs.collaboration/v1
id: def-source
version: 1
name: Source Definition
runtime:
  kind: chat
"#;
        let err = store
            .upsert_with_source_yaml(definition, source_yaml_with_comment.to_string())
            .await
            .unwrap_err();
        assert!(matches!(err, ServiceError::Conflict(_)));
    }

    #[tokio::test]
    async fn memory_store_expires_only_running_nodes_on_running_runs() {
        let store = MemoryCollaborationStore::new();
        let run = StateMachineRun {
            run_id: "run-timeout".to_string(),
            root_run_id: Some("run-timeout".to_string()),
            rerun_of: None,
            definition_id: "def".to_string(),
            definition_version: 1,
            group_id: "group".to_string(),
            group_version: 1,
            session_id: "session".to_string(),
            session_activation_count: None,
            created_by: None,
            status: StateMachineRunStatus::Running,
            input: serde_json::Value::Null,
            opening_message_override: None,
            output: None,
            error: None,
            created_at: 1,
            updated_at: 1,
            completed_at: None,
        };
        let node = StateMachineNodeRun {
            run_id: run.run_id.clone(),
            node_id: "node-a".to_string(),
            status: StateMachineNodeStatus::Running,
            attempt: 0,
            node_timeout_ms: Some(100),
            timeout_deadline_ms: Some(100),
            max_attempts: 1,
            assignee_bot_id: Some("bot-a".to_string()),
            outcome: None,
            responded_by: None,
            delivery_request_id: Some("delivery-a".to_string()),
            bot_delivery_run_id: None,
            artifact_text: None,
            error: None,
            started_at: Some(0),
            completed_at: None,
        };
        store.create_run(run.clone(), vec![node]).await.unwrap();

        let expired = store
            .list_expired_running_node_runs(700, 500, 10)
            .await
            .unwrap();
        assert_eq!(expired.len(), 1);

        store
            .update_run_status(
                &run.run_id,
                StateMachineRunStatus::Failed,
                None,
                Some("failed".to_string()),
                800,
                Some(800),
            )
            .await
            .unwrap();
        assert!(
            !store
                .fail_node_attempt(&run.run_id, "node-a", 0, "too late".to_string(), 900,)
                .await
                .unwrap()
        );
        let expired_after_terminal = store
            .list_expired_running_node_runs(900, 500, 10)
            .await
            .unwrap();
        assert!(expired_after_terminal.is_empty());
    }
}
