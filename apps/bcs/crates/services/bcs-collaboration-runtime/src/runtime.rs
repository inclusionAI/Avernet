use std::{
    collections::{BTreeMap, BTreeSet, HashSet},
    sync::Arc,
    time::{Duration, Instant},
};

use async_trait::async_trait;
use bcs_domain::state_machine_history::{merge_state_machine_history, physical_message_id, project_state_machine_message};
use bcs_domain::{
    BCS_STATE_MACHINE_MESSAGE_SENDER, BCS_STATE_MACHINE_MESSAGE_SENDER_NAME,
    CollaborationDefinition, CollaborationDefinitionRef, CollaborationRuntimeDefinition, Group,
    GroupKind, GroupMessage, GroupMessageType, GroupRuntimeBinding, GroupStatus, GroupStrategy,
    HumanMessageView, MessageAudience, MessageOwnerFilter, MessageQuery, MessageRole,
    MessageVisibilityDomain, NewMessage, OpeningMessage, OpeningMessageRenderContext,
    OpeningMessageScope, Participant, ParticipantMode, ParticipantRole, RenderedOpeningMessage,
    ResolvedParticipant, ResolvedParticipantBinding, RuntimeParticipantBinding,
    STATE_MACHINE_PANEL_MESSAGE_TYPE, SenderType,
    Session, StateMachineAssignee, StateMachineDeliveryCorrelation, StateMachineNodeKind,
    StateMachineNodeRun, StateMachineNodeStatus, StateMachineRun, StateMachineRunStatus,
};
use bcs_protocol::{
    BCS_PROTOCOL_VERSION, BcsFrame, EventFrame, GroupContextInput, GroupContextParticipant,
    build_chat_send_frame,
};
use bcs_service_api::port::repo::{MessageRepoPort, StateMachineEventfulTransition};
use bcs_service_api::port::{EventRecordFactoryPort, NewEvent};
use bcs_service_api::types::{
    EVENT_SCHEMA_VERSION_V1, EventActor, EventActorType, EventScope, EventSubject,
};
use bcs_service_api::{
    AuthenticatedHumanCaller, BotDeliveryCommand, BotDeliveryKind, BotDeliveryPort,
    BotDeliveryTarget, BotRegistryCoreService, BotRunContext, BotRunContextPort,
    CancelStateMachineRunCommand, ChatEventState, CollaborationDefinitionRecord,
    CollaborationDefinitionValidationOutcome, CollaborationEventRepoPort,
    CollaborationRuntimeError, CollaborationRuntimeService, ConfigureGroupRuntimeCommand,
    ConfigureGroupRuntimeOutcome, CreateOrReactivateCommand, DefinitionYamlSource,
    CreatorRunAccess, CreatorRunResult, CreatorSubmission,
    FrontendDeliveryCommand, FrontendDeliveryKind, FrontendDeliveryPort, FrontendDeliveryTarget,
    GroupCollaborationDefinitionView, GroupCoreService, GroupRuntimeBindingRepoPort,
    HandleBotTerminalEventCommand, HandleBotTerminalEventOutcome, HandleSessionHumanInputCommand,
    HandleSessionHumanInputOutcome, HumanInputReadyEvent, HumanRunAccessCommand, JudgeArtifact,
    JudgeEvaluatorPort, JudgeRequest, ListPendingHumanNodesCommand,
    MAX_COLLABORATION_DEFINITION_YAML_BYTES, MESSAGE_LOG_SCHEMA_VERSION, MSG_LOG_TARGET,
    MarkHumanNodeRunningCommand, MessageLogContent, MessageLogEventType, MessageLogMode,
    MessageLogStatus, NewSessionParams, PatchGroupCollaborationDefinitionCommand,
    PendingHumanNodeView, RerunStateMachineCommand, RerunStateMachineOutcome,
    RespondHumanNodeCommand, RespondHumanNodeOutcome, RunFallbackDelivery, ServiceError,
    SessionChannelOutboundPort, SessionHistoryResult, SessionKind,
    SessionManagementService, SessionStateMachinePermissionCommand,
    SessionStateMachinePermissionView, SessionStatus, SessionUseCaseError,
    StartSessionStateMachineRunCommand, StartStateMachineRunCommand, StartStateMachineRunOutcome,
    StateMachineDefinitionRepoPort, StateMachineGraphDefinitionView, StateMachineGraphEdgeView,
    StateMachineGraphNodeView, StateMachineJudgeOutputView, StateMachineNodeRunView,
    StateMachineNodeSubStatus, StateMachineResultPublishCommand, StateMachineResultPublisherPort,
    StateMachineRunAccessCommand, StateMachineRunGraphView, StateMachineRunRepoPort,
    StateMachineRunView, StateMachineTerminalEvent, StateMachineTerminalStatus,
    UpgradeGroupCollaborationDefinitionCommand, ValidateCollaborationDefinitionYamlCommand,
    message_log_json,
};
use bcs_service_api::{CreateStateMachineRerun, CreateStateMachineRerunOutcome, FailStateMachineNodeAttempt, StateMachineFailureGuard, StateMachineFailureAction};
use chrono::{SecondsFormat, TimeZone, Utc};
use serde_json::Value;
use tracing::{info, warn};
use uuid::Uuid;

const RUNTIME_CLEANUP_SESSION_LIMIT: u64 = i64::MAX as u64;

use crate::definition::{
    CompiledStateMachine, project_definition_graph, reject_explicit_participant_roles,
    validate_definition,
};
use crate::validation::validate_authoring_definition_yaml_with_instrumentation;

const DEFAULT_JUDGE_TIMEOUT_MS: u64 = 90_000;
const MAX_HUMAN_RESPONSE_BYTES: usize = 64 * 1024;
const SESSION_STATE_MACHINE_POLICY_VERSION: &str = "session_state_machine_v1";

fn event_timestamp(milliseconds: u64) -> Result<String, CollaborationRuntimeError> {
    Utc.timestamp_millis_opt(i64::try_from(milliseconds).map_err(|_| {
        CollaborationRuntimeError::InvalidRequest("Event timestamp is out of range".to_string())
    })?)
    .single()
    .map(|value| value.to_rfc3339_opts(SecondsFormat::Millis, true))
    .ok_or_else(|| {
        CollaborationRuntimeError::InvalidRequest("Event timestamp is invalid".to_string())
    })
}

fn predecessor_node_ids(compiled: &CompiledStateMachine, node_id: &str) -> Vec<String> {
    let mut predecessor_node_ids = compiled.upstreams.get(node_id).cloned().unwrap_or_default();
    predecessor_node_ids.sort();
    predecessor_node_ids.dedup();
    predecessor_node_ids
}

fn content_value(value: Value) -> Result<Value, CollaborationRuntimeError> {
    let size = serde_json::to_vec(&value)
        .map_err(|error| CollaborationRuntimeError::InvalidRequest(error.to_string()))?
        .len();
    Ok(serde_json::json!({
        "content_type": "application/json",
        "size_bytes": size,
        "json": value,
        "truncated": false
    }))
}

#[path = "runtime_termination.rs"]
mod termination;
use termination::Termination;
#[path = "runtime_run_result.rs"]
mod run_result;

#[path = "runtime_judge.rs"]
mod judge_recovery;
use judge_recovery::JudgingProgress;
#[path = "runtime_recovery_gap.rs"]
mod runtime_recovery_gap;
#[path = "runtime_terminal_im.rs"]
mod terminal_im;

#[path = "runtime_publication.rs"]
mod publication;

#[path = "runtime_opening.rs"]
mod opening_recovery;

#[path = "runtime_dispatch.rs"]
mod dispatch_recovery;
#[path = "runtime_disconnect.rs"]
mod disconnect;

#[path = "runtime_metadata.rs"]
mod metadata_projection;
#[path = "runtime_observability.rs"]
mod loop_observability;
use metadata_projection::{message_history_error, output_message_id, output_message_key, stored_output_message};

enum JudgeEvaluationResult {
    Outcome(String, Option<bcs_service_api::JudgeDecision>),
    Failed(String, Value),
}

#[path = "runtime_message_history.rs"]
mod message_history;

#[path = "runtime_history_query.rs"]
mod history_query;

pub struct CollaborationRuntime {
    websocket_dispatch_pinning: bool,
    pinned_dispatches: disconnect::PinnedDispatches,
    history_persistence_enabled: bool,
    history_cutoff_timestamp: u64,
    loop_instrumentation: Option<Arc<dyn bcs_service_api::StateMachineLoopInstrumentationHook>>,
    fixed_loop_limits: bcs_config_api::FixedLoopLimits,
    loop_execution_enabled: bool,
    nested_loop_execution_enabled: bool,
    definitions: Arc<dyn StateMachineDefinitionRepoPort>,
    bindings: Arc<dyn GroupRuntimeBindingRepoPort>,
    runs: Arc<dyn StateMachineRunRepoPort>,
    events: Arc<dyn CollaborationEventRepoPort>,
    groups: Arc<dyn GroupCoreService>,
    sessions: Arc<dyn SessionManagementService>,
    bot_delivery: Arc<dyn BotDeliveryPort>,
    bot_registry: Option<Arc<dyn BotRegistryCoreService>>,
    bot_run_context: Option<Arc<dyn BotRunContextPort>>,
    provider_chat_run_timeout_ms: u64,
    frontend_delivery: Option<Arc<dyn FrontendDeliveryPort>>,
    message_repo: Option<Arc<dyn MessageRepoPort>>,
    session_channel_outbound: Option<Arc<dyn SessionChannelOutboundPort>>,
    result_publisher: Option<Arc<dyn StateMachineResultPublisherPort>>,
    event_record_factory: Option<Arc<dyn EventRecordFactoryPort>>,
    judge: Arc<dyn JudgeEvaluatorPort>,
}

struct ResolvedDefinition {
    definition: CollaborationDefinition,
    source: ResolvedDefinitionSource,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum ResolvedDefinitionSource {
    Inline,
    Stored,
}

#[path = "runtime_node_activation.rs"]
mod node_activation;
#[path = "runtime_views.rs"]
mod views;
#[path = "runtime_progression.rs"]
mod progression;
#[path = "runtime_failure.rs"]
mod failure;
#[path = "runtime_evaluation.rs"]
mod evaluation;
#[path = "runtime_authoring.rs"]
mod authoring;
use authoring::*;
#[path = "runtime_graph.rs"]
mod graph;
use graph::*;
#[path = "runtime_diagnostics.rs"]
mod diagnostics;
use diagnostics::*;
#[path = "runtime_render.rs"]
mod render;
use render::*;
#[path = "runtime_launch.rs"]
mod launch;
#[path = "runtime_human_response.rs"]
mod human_response;
#[path = "runtime_bot_callback.rs"]
mod bot_callback;
#[path = "runtime_group_configuration.rs"]
mod group_configuration;
#[path = "runtime_service.rs"]
mod service;

impl CollaborationRuntime {
    /// Enable connection tracking for opted-in Chat nodes only when the
    /// configured delivery port supports both identity lookup and pinned send.
    /// Without that guarantee a missing identity cannot establish disconnection.
    pub fn with_websocket_dispatch_pinning(mut self) -> Self {
        self.websocket_dispatch_pinning = true;
        self
    }

    pub fn with_history_persistence(mut self, enabled: bool) -> Self { self.history_persistence_enabled = enabled; self }

    pub fn with_history_cutoff_timestamp(mut self, timestamp: u64) -> Self {
        self.history_cutoff_timestamp = timestamp;
        self
    }

    pub fn new(
        definitions: Arc<dyn StateMachineDefinitionRepoPort>,
        bindings: Arc<dyn GroupRuntimeBindingRepoPort>,
        runs: Arc<dyn StateMachineRunRepoPort>,
        events: Arc<dyn CollaborationEventRepoPort>,
        groups: Arc<dyn GroupCoreService>,
        sessions: Arc<dyn SessionManagementService>,
        bot_delivery: Arc<dyn BotDeliveryPort>,
        judge: Arc<dyn JudgeEvaluatorPort>,
    ) -> Self {
        Self {
            websocket_dispatch_pinning: false,
            pinned_dispatches: disconnect::PinnedDispatches::default(),
            history_persistence_enabled: false,
            history_cutoff_timestamp: 0,
            loop_instrumentation: None,
            fixed_loop_limits: bcs_config_api::FixedLoopLimits::default(),
            loop_execution_enabled: false,
            nested_loop_execution_enabled: false,
            definitions,
            bindings,
            runs,
            events,
            groups,
            sessions,
            bot_delivery,
            bot_registry: None,
            bot_run_context: None,
            provider_chat_run_timeout_ms: bcs_service_api::DEFAULT_PROVIDER_CALLBACK_TIMEOUT_MS,
            judge,
            frontend_delivery: None,
            message_repo: None,
            session_channel_outbound: None,
            result_publisher: None,
            event_record_factory: None,
        }
    }

    pub fn with_bot_registry(mut self, bot_registry: Arc<dyn BotRegistryCoreService>) -> Self {
        self.bot_registry = Some(bot_registry);
        self
    }

    pub fn with_fixed_loop_limits(mut self, limits: bcs_config_api::FixedLoopLimits) -> Self {
        self.fixed_loop_limits = limits;
        self
    }

    pub fn with_loop_instrumentation(
        mut self, hook: Option<Arc<dyn bcs_service_api::StateMachineLoopInstrumentationHook>>,
    ) -> Self {
        self.loop_instrumentation = hook;
        self
    }

    /// Explicitly enable fixed Loop execution.
    pub fn with_loop_execution(self) -> Self {
        self.with_loop_execution_enabled(true)
    }

    /// Bootstrap injects the same capability for validation and every execution entrypoint.
    pub fn with_loop_execution_enabled(mut self, enabled: bool) -> Self {
        self.loop_execution_enabled = enabled;
        self
    }

    /// Controls admission of new nested Loop Runs; recovery never consults this switch.
    pub fn with_nested_loop_execution_enabled(mut self, enabled: bool) -> Self {
        self.nested_loop_execution_enabled = enabled;
        self
    }

    fn compile_for_execution(
        &self,
        definition: CollaborationDefinition,
    ) -> Result<crate::fixed_loop::CompiledAuthoringDefinition, CollaborationRuntimeError> {
        let v2 = matches!(&definition.runtime,
            CollaborationRuntimeDefinition::StateMachine(machine) if machine.version == 2);
        if !v2 {
            let execution = validate_definition(definition)?;
            return Ok(crate::fixed_loop::CompiledAuthoringDefinition {
                definition: execution.definition.clone(), execution, plan: None,
            });
        }
        if !self.loop_execution_enabled {
            return Err(CollaborationRuntimeError::InvalidDefinition(
                "v2 execution is disabled until runtime and recovery support is enabled".into(),
            ));
        }
        let compiled = crate::fixed_loop::compile_authoring_definition_with_instrumentation(
            definition, &self.fixed_loop_limits, self.loop_instrumentation.as_deref(),
        ).map_err(|error| CollaborationRuntimeError::InvalidDefinition(format!(
                "{} {}: {}", error.code, error.path, error.message
            )))?;
        if compiled.plan.as_ref().is_some_and(|plan|
            plan.compiler_version == crate::fixed_loop::NESTED_FIXED_LOOP_COMPILER_VERSION)
            && !self.nested_loop_execution_enabled
        {
            return Err(CollaborationRuntimeError::InvalidDefinition(
                "state_machine.loop.nesting execution is not enabled for new Runs".into(),
            ));
        }
        Ok(compiled)
    }

    pub fn with_bot_run_context(mut self, bot_run_context: Arc<dyn BotRunContextPort>) -> Self {
        self.bot_run_context = Some(bot_run_context);
        self
    }

    pub fn with_provider_chat_run_timeout_ms(mut self, timeout_ms: u64) -> Self {
        self.provider_chat_run_timeout_ms = timeout_ms;
        self
    }

    pub fn with_frontend_delivery(
        mut self,
        frontend_delivery: Arc<dyn FrontendDeliveryPort>,
    ) -> Self {
        self.frontend_delivery = Some(frontend_delivery);
        self
    }

    pub fn with_message_repo(mut self, message_repo: Arc<dyn MessageRepoPort>) -> Self {
        self.message_repo = Some(message_repo);
        self
    }

    pub fn with_session_channel_outbound(
        mut self,
        outbound: Arc<dyn SessionChannelOutboundPort>,
    ) -> Self {
        self.session_channel_outbound = Some(outbound);
        self
    }

    pub fn with_result_publisher(
        mut self,
        publisher: Arc<dyn StateMachineResultPublisherPort>,
    ) -> Self {
        self.result_publisher = Some(publisher);
        self
    }

    pub fn with_event_record_factory(
        mut self,
        event_record_factory: Arc<dyn EventRecordFactoryPort>,
    ) -> Self {
        self.event_record_factory = Some(event_record_factory);
        self
    }

    fn prepare_public_event(
        &self,
        event_type: &str,
        run: &StateMachineRun,
        subject_type: &str,
        subject_id: &str,
        producer_key_suffix: &str,
        actor_id: Option<&str>,
        actor_type: Option<EventActorType>,
        occurred_at_ms: u64,
        data: BTreeMap<String, Value>,
    ) -> Result<Option<bcs_service_api::port::repo::AppendEventRecord>, CollaborationRuntimeError>
    {
        let Some(factory) = self.event_record_factory.as_ref() else {
            return Ok(None);
        };
        let occurred_at = event_timestamp(occurred_at_ms)?;
        factory
            .prepare(NewEvent {
                event_id: format!("evt_{}", Uuid::new_v4()),
                event_type: event_type.to_string(),
                schema_version: EVENT_SCHEMA_VERSION_V1.to_string(),
                producer: "bcs-state-machine".to_string(),
                producer_key: format!("{event_type}:{}:{producer_key_suffix}", run.run_id),
                occurred_at,
                subject: EventSubject {
                    subject_type: subject_type.to_string(),
                    id: subject_id.to_string(),
                },
                scope: EventScope {
                    group_id: Some(run.group_id.clone()),
                    session_id: Some(run.session_id.clone()),
                    run_id: Some(run.run_id.clone()),
                    ..EventScope::default()
                },
                stream_key: format!("state-machine-run:{}", run.run_id),
                actor: actor_id.zip(actor_type).map(|(id, actor_type)| EventActor {
                    actor_type,
                    id: id.to_string(),
                    display_name: None,
                }),
                correlation_id: Some(run.run_id.clone()),
                causation_event_id: None,
                trace_id: None,
                data,
            })
            .map_err(|error| {
                CollaborationRuntimeError::Internal(ServiceError::InternalError(error.to_string()))
            })
    }

    async fn resolve_definition(
        &self,
        cmd: &StartStateMachineRunCommand,
        group_binding: Option<&GroupRuntimeBinding>,
    ) -> Result<ResolvedDefinition, CollaborationRuntimeError> {
        if let Some(yaml) = &cmd.definition_yaml {
            validate_v2_definition_input(serde_yaml::from_str(yaml)
                .map_err(|error| CollaborationRuntimeError::InvalidDefinition(error.to_string()))?)?;
            let definition: CollaborationDefinition = serde_yaml::from_str(yaml)
                .map_err(|error| CollaborationRuntimeError::InvalidDefinition(error.to_string()))?;
            reject_explicit_participant_roles(&definition)?;
            return Ok(ResolvedDefinition {
                definition,
                source: ResolvedDefinitionSource::Inline,
            });
        }
        if let Some(value) = &cmd.definition {
            validate_v2_definition_input(serde_yaml::to_value(value)
                .map_err(|error| CollaborationRuntimeError::InvalidDefinition(error.to_string()))?)?;
            let definition: CollaborationDefinition = serde_json::from_value(value.clone())
                .map_err(|error| CollaborationRuntimeError::InvalidDefinition(error.to_string()))?;
            reject_explicit_participant_roles(&definition)?;
            return Ok(ResolvedDefinition {
                definition,
                source: ResolvedDefinitionSource::Inline,
            });
        }
        if let Some(definition_ref) = &cmd.definition_ref {
            let definition = self
                .definitions
                .get(&definition_ref.id, definition_ref.version)
                .await?
                .ok_or_else(|| {
                    CollaborationRuntimeError::DefinitionNotFound(
                        definition_ref.id.clone(),
                        definition_ref.version,
                    )
                })?;
            return Ok(ResolvedDefinition {
                definition,
                source: ResolvedDefinitionSource::Stored,
            });
        }
        if let Some(binding) = group_binding {
            if let Some(definition_ref) = &binding.default_definition {
                let definition = self
                    .definitions
                    .get(&definition_ref.id, definition_ref.version)
                    .await?
                    .ok_or_else(|| {
                        CollaborationRuntimeError::DefinitionNotFound(
                            definition_ref.id.clone(),
                            definition_ref.version,
                        )
                    })?;
                return Ok(ResolvedDefinition {
                    definition,
                    source: ResolvedDefinitionSource::Stored,
                });
            }
        }
        Err(CollaborationRuntimeError::InvalidRequest(
            "group has no default collaboration definition binding; create or bind the group definition before starting a state-machine run".to_string(),
        ))
    }

    async fn run_view(
        &self,
        run_id: &str,
    ) -> Result<Option<StateMachineRunView>, CollaborationRuntimeError> {
        let Some(run) = self.runs.get_run(run_id).await? else {
            return Ok(None);
        };
        let nodes = self.runs.list_node_runs(run_id).await?;
        let judge_outputs = self.judge_outputs(run_id).await?;
        let node_execution_metadata = self.run_plan_for_view(run_id).await?.map(|plan|
            plan.node_metadata.iter().filter_map(|(id, meta)|
                crate::definition::node_execution_metadata(meta).map(|execution| (id.clone(), execution))).collect());
        Ok(Some(StateMachineRunView {
            run,
            nodes,
            node_execution_metadata,
            judge_outputs,
        }))
    }

    async fn judge_outputs(
        &self,
        run_id: &str,
    ) -> Result<Vec<StateMachineJudgeOutputView>, CollaborationRuntimeError> {
        let events = self
            .events
            .list_events_by_run_and_type(run_id, "state_machine.judge.completed")
            .await?;
        events
            .into_iter()
            .map(|event| {
                let decision = serde_json::from_value(event.payload).map_err(|error| {
                    CollaborationRuntimeError::InvalidRequest(format!(
                        "invalid state_machine.judge.completed payload: {error}"
                    ))
                })?;
                Ok(StateMachineJudgeOutputView {
                    node_id: event.node_id.unwrap_or_default(),
                    attempt: event.attempt.unwrap_or_default(),
                    created_at: event.created_at,
                    decision,
                })
            })
            .collect()
    }

    async fn judge_outputs_for_node(
        &self,
        run_id: &str,
        node_id: &str,
    ) -> Result<Vec<StateMachineJudgeOutputView>, CollaborationRuntimeError> {
        let events = self
            .events
            .list_events_by_run_node_and_type(run_id, node_id, "state_machine.judge.completed")
            .await?;
        events
            .into_iter()
            .map(|event| {
                let decision = serde_json::from_value(event.payload).map_err(|error| {
                    CollaborationRuntimeError::InvalidRequest(format!(
                        "invalid state_machine.judge.completed payload: {error}"
                    ))
                })?;
                Ok(StateMachineJudgeOutputView {
                    node_id: event.node_id.unwrap_or_else(|| node_id.to_string()),
                    attempt: event.attempt.unwrap_or_default(),
                    created_at: event.created_at,
                    decision,
                })
            })
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use bcs_collaboration_store::MemoryCollaborationStore;
    use bcs_group_store::MemoryGroupRepo;
    use bcs_service_api::JudgeDecision;
    use bcs_session::SessionManagementServiceImpl;
    use bcs_session_store::MemorySessionRepo;
    use bcs_test_support::{NoopBotDeliveryPort, NoopGroupCoreService};

    #[derive(Debug)]
    struct UnusedJudge;

    #[async_trait]
    impl JudgeEvaluatorPort for UnusedJudge {
        async fn judge(&self, _request: JudgeRequest) -> Result<JudgeDecision, ServiceError> {
            unreachable!("missing-node retry check must not invoke the Judge")
        }
    }

    #[test]
    fn default_judge_timeout_is_ninety_seconds() {
        assert_eq!(DEFAULT_JUDGE_TIMEOUT_MS, 90_000);
    }

    #[test]
    fn default_opening_message_keeps_the_existing_state_machine_panel() {
        assert_eq!(
            default_state_machine_opening_message("run-1", Some("发布检查")),
            RenderedOpeningMessage {
                content: concat!(
                    "<AixUI\n",
                    "  type=\"panel\"\n",
                    "  component=\"bcsPanel.StateMachineRunView\"\n",
                    "  tab='{\"id\":\"state-machine-run-run-1\",\"title\":\"State Machine - 发布检查\",\"closable\":true}'\n",
                    "  params='{\"runId\":\"run-1\"}'\n",
                    "/>"
                )
                .to_string(),
                component: Some("bcsPanel.StateMachineRunView".to_string()),
            }
        );
    }

    #[test]
    fn one_shot_opening_message_is_run_scoped_for_chat_and_manager_worker_groups() {
        let run = StateMachineRun {
            run_id: "run-1".to_string(),
            root_run_id: Some("run-1".to_string()),
            rerun_of: None,
            definition_id: "one-shot".to_string(),
            definition_version: 1,
            group_id: "group-1".to_string(),
            group_version: 1,
            session_id: "session-1".to_string(),
            session_activation_count: None,
            created_by: None,
            status: StateMachineRunStatus::Running,
            input: Value::Null,
            opening_message_override: None,
            output: None,
            error: None,
            created_at: 1,
            updated_at: 1,
            completed_at: None,
        };
        for strategy in [GroupStrategy::Chat, GroupStrategy::ManagerWorker] {
            let mut group = Group::new("group-1", "driver", Vec::new());
            group.group_strategy = strategy;
            group.opening_message = Some(OpeningMessage::Text(
                "Session opening {{bcs.session_id}}".to_string(),
            ));

            assert_eq!(
                render_state_machine_opening_message(&group, &run, Some("一次性任务"))
                    .expect("render one-shot panel"),
                default_state_machine_opening_message("run-1", Some("一次性任务"))
            );

            let mut overridden_run = run.clone();
            overridden_run.opening_message_override = Some(
                serde_json::from_value(serde_json::json!({
                    "type": "panel",
                    "component": "bcsPanel.UndercoverGamePanel",
                    "params": {
                        "groupId": "{{bcs.group_id}}",
                        "sessionId": "{{bcs.session_id}}",
                        "runId": "{{bcs.run_id}}",
                        "phase": "speaking",
                        "round": 1
                    },
                    "tab": {
                        "id": "undercover-speak-r1-a1-{{bcs.run_id}}",
                        "title": "谁是卧底 · 第 1 轮发言",
                        "closable": true
                    }
                }))
                .expect("valid one-shot panel"),
            );
            let rendered =
                render_state_machine_opening_message(&group, &overridden_run, Some("一次性任务"))
                    .expect("render explicit one-shot panel");
            assert_eq!(rendered.component.as_deref(), Some("bcsPanel.UndercoverGamePanel"));
            assert!(rendered.content.contains("\"groupId\":\"group-1\""));
            assert!(rendered.content.contains("\"sessionId\":\"session-1\""));
            assert!(rendered.content.contains("\"runId\":\"run-1\""));
            assert!(rendered.content.contains("undercover-speak-r1-a1-run-1"));
            assert!(!rendered.content.contains("Session opening"));
        }
    }

    #[test]
    fn authoring_yaml_rejects_top_level_identity() {
        let yaml = r#"
api_version: bcs.collaboration/v1
id: user-owned
name: Bad Definition
runtime:
  kind: chat
"#;
        let err = reject_authoring_yaml_identity(yaml).unwrap_err();
        assert!(matches!(
            err,
            CollaborationRuntimeError::InvalidDefinition(_)
        ));
    }

    #[test]
    fn build_node_runs_treats_zero_timeout_as_disabled() {
        let yaml = r#"
api_version: bcs.collaboration/v1
id: def-timeout
version: 1
name: Timeout Definition
participants:
  worker:
    bot_id: bot-a
runtime:
  kind: state_machine
  state_machine:
    version: 1
    defaults:
      node_timeout_ms: 0
    nodes:
      step:
        kind: bot_task
        display_name: Step
        assignee:
          type: bot_binding
          binding: worker
        instruction: Do the work.
        final_output: true
"#;
        let definition: CollaborationDefinition = serde_yaml::from_str(yaml).unwrap();
        let compiled = validate_definition(definition).unwrap();
        let run = StateMachineRun {
            run_id: "run-timeout-zero".to_string(),
            root_run_id: Some("run-timeout-zero".to_string()),
            rerun_of: None,
            definition_id: compiled.definition.id.clone(),
            definition_version: compiled.definition.version,
            group_id: "group".to_string(),
            group_version: 1,
            session_id: "session".to_string(),
            session_activation_count: None,
            created_by: None,
            status: StateMachineRunStatus::Running,
            input: Value::Null,
            opening_message_override: None,
            output: None,
            error: None,
            created_at: 1,
            updated_at: 1,
            completed_at: None,
        };
        let mut resolved = BTreeMap::new();
        resolved.insert(
            "worker".to_string(),
            ResolvedParticipantBinding {
                source: "definition_legacy_bot_id".to_string(),
                binding_source: None,
                bot_ids: vec!["bot-a".to_string()],
                participants: vec![ResolvedParticipant {
                    bot_id: "bot-a".to_string(),
                    bcs_participant_role: ParticipantRole::Driver,
                }],
                extensions: Default::default(),
            },
        );
        let nodes = build_node_runs(&compiled, &run, &resolved).unwrap();
        assert_eq!(nodes.len(), 1);
        assert_eq!(nodes[0].node_timeout_ms, None);
        assert_eq!(nodes[0].attempt, 0);
    }

    #[test]
    fn runtime_cleanup_session_limit_is_sqlite_representable() {
        assert!(RUNTIME_CLEANUP_SESSION_LIMIT <= i64::MAX as u64);
    }

    #[tokio::test]
    async fn retry_check_rejects_a_missing_persisted_node() {
        let store = Arc::new(MemoryCollaborationStore::new());
        let sessions = Arc::new(SessionManagementServiceImpl::new(
            Arc::new(MemorySessionRepo::new()),
            Arc::new(MemoryGroupRepo::new()),
        ));
        let runtime = CollaborationRuntime::new(
            store.clone(),
            store.clone(),
            store.clone(),
            store,
            Arc::new(NoopGroupCoreService),
            sessions,
            Arc::new(NoopBotDeliveryPort),
            Arc::new(UnusedJudge),
        );
        let definition: CollaborationDefinition = serde_yaml::from_str(
            r#"
api_version: bcs.collaboration/v1
id: missing-node
version: 1
name: Missing Node
participants:
  worker:
    bot_id: bot-a
runtime:
  kind: state_machine
  state_machine:
    version: 1
    nodes:
      step:
        kind: bot_task
        display_name: Step
        assignee:
          type: bot_binding
          binding: worker
        instruction: Do the work.
        final_output: true
"#,
        )
        .unwrap();
        let compiled = validate_definition(definition).unwrap();
        let run = StateMachineRun {
            run_id: "run-missing-node".to_string(),
            root_run_id: Some("run-missing-node".to_string()),
            rerun_of: None,
            definition_id: compiled.definition.id.clone(),
            definition_version: compiled.definition.version,
            group_id: "group".to_string(),
            group_version: 1,
            session_id: "session".to_string(),
            session_activation_count: None,
            created_by: None,
            status: StateMachineRunStatus::Running,
            input: Value::Null,
            opening_message_override: None,
            output: None,
            error: None,
            created_at: 1,
            updated_at: 1,
            completed_at: None,
        };
        runtime
            .runs
            .create_run(run.clone(), Vec::new())
            .await
            .unwrap();
        let group = Group::new("group", "owner", Vec::new());

        let error = runtime
            .resume_failed_node(
                &compiled,
                &group,
                &run,
                "missing",
                0,
            )
            .await
            .expect_err("missing persisted node must prevent retry scheduling");

        assert!(matches!(
            error,
            CollaborationRuntimeError::NodeNotFound { run_id, node_id }
                if run_id == "run-missing-node" && node_id == "missing"
        ));
    }
}
