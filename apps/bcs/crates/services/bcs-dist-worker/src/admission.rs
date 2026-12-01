//! Initialize task state once, retaining the canonical request selected by Inbox.
use async_trait::async_trait;
use bcs_dist_model::*;
use bcs_service_api::{
    core::dist_admission::*,
    port::repo::distributed::{
        common::StoreError,
        group_round::{
            GroupRequestIdentity, GroupRequestRecord, GroupRoundRepoPort, GroupStartRequest,
            decode_strict_license,
        },
        inbox::*,
        node_history::NodeHistoryRepoPort,
        result::BlobStorePort,
        session::SessionStorePort,
    },
};
use std::{num::NonZeroU64, sync::Arc};

pub struct WorkerTaskAdmission {
    inbox: Arc<dyn InboxProducerPort>,
    /// Strict-group rounds admit through the checkpoint-licensed repo; the
    /// generic inbox entry stays the old-RPC-compatible path and never
    /// installs rounds for a strict-claimed Session.
    strict: Option<StrictAdmission>,
    now: Arc<dyn Fn() -> TimestampMillis + Send + Sync>,
}

struct StrictAdmission {
    rounds: Arc<dyn GroupRoundRepoPort>,
    sessions: Arc<dyn SessionStorePort>,
    history: Option<(Arc<dyn NodeHistoryRepoPort>, Arc<dyn BlobStorePort>)>,
}

impl WorkerTaskAdmission {
    pub fn new(
        inbox: Arc<dyn InboxProducerPort>,
        now: Arc<dyn Fn() -> TimestampMillis + Send + Sync>,
    ) -> Self {
        Self {
            inbox,
            strict: None,
            now,
        }
    }

    /// Canonical Worker-side strict-round admission entry: the only writer of
    /// group round licenses (Gateways submit trusted scope and stable intent
    /// here, they never write checkpoints).
    pub fn with_rounds(
        inbox: Arc<dyn InboxProducerPort>,
        rounds: Arc<dyn GroupRoundRepoPort>,
        sessions: Arc<dyn SessionStorePort>,
        now: Arc<dyn Fn() -> TimestampMillis + Send + Sync>,
    ) -> Self {
        Self {
            inbox,
            strict: Some(StrictAdmission { rounds, sessions, history: None }),
            now,
        }
    }

    pub fn with_node_history(
        mut self,
        history: Arc<dyn NodeHistoryRepoPort>,
        blobs: Arc<dyn BlobStorePort>,
    ) -> Result<Self, StoreError> {
        self.strict.as_mut().ok_or_else(|| invalid("strict_rounds_unconfigured"))?
            .history = Some((history, blobs));
        Ok(self)
    }

    /// One recoverable round per context. Authorization belongs to the
    /// calling use case; the check here only pins the trusted caller scope.
    pub async fn admit_group_round(
        &self,
        scope: &TaskScope,
        request: &GroupStartRequest,
    ) -> Result<Admission, StoreError> {
        if request.input.key.scope != *scope {
            return Err(StoreError::Invalid {
                code: "group_scope_untrusted".into(),
            });
        }
        let strict = self.strict_admission()?;
        let Some((history, blobs)) = &strict.history else {
            return strict.rounds.admit(request).await;
        };
        let key = &request.input.key;
        let identity = GroupRequestIdentity::strict(scope, &key.group, &request.request_id);
        match strict.rounds.lookup(&identity).await? {
            GroupRequestRecord::Accepted(original) | GroupRequestRecord::Prepared(original) => {
                let mut replay = request.clone();
                replay.input.history_cut = original.input.history_cut;
                return strict.rounds.admit(&replay).await;
            }
            GroupRequestRecord::Expired => return Ok(Admission::Expired),
            GroupRequestRecord::Absent => {}
        }
        let spec = strict.sessions.get_spec(&key.sid).await?
            .ok_or_else(|| invalid("group_round_definition_missing"))?;
        if key.generation > NonZeroU64::MIN {
            let current = strict.sessions.load(&key.sid).await?;
            let previous = current.as_ref()
                .and_then(|state| state.checkpoint.runner_state.as_ref())
                .and_then(|state| decode_strict_license(&state.state.value))
                .ok_or_else(|| invalid("group_round_generation"))?;
            if previous.generation.checked_add(1) != Some(key.generation) {
                return Err(invalid("group_round_generation"));
            }
            if !Self::previous_closed(strict, &previous).await? {
                return Ok(Admission::Busy);
            }
        }
        let mut request = request.clone();
        request.input.history_cut = crate::node_history::capture(
            history.as_ref(), blobs.as_ref(), &spec, key,
        ).await?;
        strict.rounds.admit(&request).await
    }

    async fn previous_closed(strict: &StrictAdmission, license: &bcs_service_api::port::repo::distributed::group_round::StrictLicense) -> Result<bool, StoreError> {
        Ok(strict.rounds.get(&license.round_key()).await?.is_some_and(|view| view.terminal.is_some()))
    }

    fn strict_admission(&self) -> Result<&StrictAdmission, StoreError> {
        self.strict.as_ref().ok_or_else(|| invalid("strict_rounds_unconfigured"))
    }

    /// Freeze a new strict round from the immutable SessionSpec, not from
    /// the current directory revision of a reused context.
    async fn group_round_of(
        &self,
        scope: &TaskScope,
        command: &TaskAdmissionCommand,
        spec: &SessionSpec,
        generation: NonZeroU64,
        received_at: TimestampMillis,
    ) -> Result<GroupStartRequest, StoreError> {
        let InputBody::User { payload } = &command.input.body else {
            return Err(invalid("group_round_body"));
        };
        let Payload::Inline(value) = payload else {
            return Err(invalid("group_round_payload_inline"));
        };
        let parts = value.get("parts").and_then(serde_json::Value::as_array)
            .filter(|parts| !parts.is_empty()).ok_or_else(|| invalid("group_round_parts"))?;
        let ordered_parts = parts.iter().map(|part| {
            let fields = part.as_object().filter(|fields| fields.len() == 1)
                .ok_or_else(|| invalid("group_round_part_unsupported"))?;
            if let Some(text) = fields.get("text").and_then(serde_json::Value::as_str) {
                Ok(RoundPart::Text { text: text.to_owned() })
            } else if let Some(data) = fields.get("data") {
                Ok(RoundPart::Data { data: data.clone() })
            } else {
                Err(invalid("group_round_part_unsupported"))
            }
        }).collect::<Result<Vec<_>, _>>()?;
        let key = RoundKey {
            scope: scope.clone(), group: group_of(spec)?.clone(), sid: spec.sid.clone(),
            tid: command.input.tid.clone(), generation,
        };
        let (history, blobs) = self.strict_admission()?.history.as_ref()
            .ok_or_else(|| invalid("node_history_unconfigured"))?;
        let history_cut = crate::node_history::capture(history.as_ref(), blobs.as_ref(), spec, &key).await?;
        let mut configuration = value.get("return_configuration").cloned().unwrap_or_else(|| serde_json::json!({
            "mode": "text", "blocking": true, "history_length": 0, "accept_text": true, "wait_timeout_millis": null,
        }));
        if let Some(wait) = value.get("effective_wait_ms").and_then(|v| v.as_u64()) {
            configuration.as_object_mut().ok_or_else(|| invalid("group_return_configuration"))?.insert("effective_wait_ms".into(), wait.into());
        }
        Ok(GroupStartRequest {
            input: RoundInput {
                schema_version: RoundSchemaVersion::V1,
                source: GroupRoundSource::GroupA2a,
                key,
                ordered_parts,
                workflow_ref: config_of(spec)?.workflow,
                history_cut,
                execution_deadline: i64::try_from(spec.limits.task_timeout_millis).ok()
                    .and_then(|ms| received_at.0.checked_add(ms)).map(TimestampMillis)
                    .ok_or_else(|| invalid("task_deadline_range"))?,
            },
            request_id: RequestId(command.input.input_id.0.clone()),
            request_digest: command.input.business_digest.clone(),
            normalization_ref: BlobRef {
                key: format!("group-round-norm:v1:{}", command.input.input_id.0),
                digest: bcs_dist_encoding::digest_json(&serde_json::json!({
                    "schema_version": 1,
                    "defaults": {"output_mode": "text"},
                })),
            },
            return_configuration: configuration,
        })
    }

    /// First-session recovery before the round registry row exists. Only the
    /// generation-one bootstrap can have a staged inbox record without a
    /// registry row; successors reserve through the round repo first.
    async fn original_group_round(
        &self,
        scope: &TaskScope,
        spec: &SessionSpec,
        command: &TaskAdmissionCommand,
    ) -> Result<Option<GroupStartRequest>, StoreError> {
        let input_id = bcs_dist_encoding::group_start_input_id(
            scope,
            group_of(spec)?,
            &RequestId(command.input.input_id.0.clone()),
            &command.input.business_digest,
        );
        let Some(original) = self.inbox.lookup(scope, &input_id).await? else {
            return Ok(None);
        };
        let InputBody::User { payload: Payload::Inline(value) } = original.input.body else {
            return Err(invalid("group_round_encoding"));
        };
        let request = serde_json::from_value(value).map_err(|_| invalid("group_round_encoding"))?;
        Ok(Some(request))
    }

    /// First-session bootstrap only. The repo stages successor starts itself,
    /// after classifying Busy, stale generations and retained request keys.
    async fn stage_first_round(
        &self,
        mut initial: AdmitRequest,
        request: &GroupStartRequest,
    ) -> Result<StrictRoundStage, StoreError> {
        initial.input.input_id = bcs_dist_encoding::group_start_input_id(&request.input.key.scope, &request.input.key.group, &request.request_id, &request.request_digest);
        initial.input.body = InputBody::User {
            payload: Payload::Inline(serde_json::to_value(request)
                .map_err(|_| invalid("group_round_encoding"))?),
        };
        self.inbox.stage_strict_round(
            initial,
            StrictRoundIdentity {
                request_id: request.request_id.0.clone(),
                generation: request.input.key.generation.get(),
            },
        ).await
    }

    async fn admit_strict_start(
        &self,
        scope: &TaskScope,
        command: &TaskAdmissionCommand,
        received_at: TimestampMillis,
    ) -> Result<AdmitOutcome, StoreError> {
        let strict = self.strict_admission()?;
        let sid = &command.input.sid;
        let existing = strict.sessions.get_spec(sid).await?;
        let initial = if existing.is_none() {
            Some(self.initialize(scope, command, received_at)?)
        } else {
            None
        };
        let spec = existing.as_ref()
            .or_else(|| initial.as_ref().and_then(|request| request.create_session.as_ref()))
            .ok_or_else(|| invalid("group_round_definition_missing"))?;
        if spec.scope != *scope || spec.sid != *sid || !matches!(&spec.target, SessionTarget::Group { .. }) || spec.mode_envelope.mode != CollaborationMode::StateMachine {
            return Err(invalid("group_round_session_binding"));
        }
        if command.create_session.as_ref().is_some_and(|proposed| proposed.target != spec.target) {
            return Ok(AdmitOutcome::ContentConflict);
        }
        let request_id = RequestId(command.input.input_id.0.clone());
        let identity = GroupRequestIdentity::strict(scope, group_of(spec)?, &request_id);
        let request = match strict.rounds.lookup(&identity).await? {
            GroupRequestRecord::Accepted(original) | GroupRequestRecord::Prepared(original) => {
                if !same_round_intent(&original, spec, command) {
                    return Ok(AdmitOutcome::ContentConflict);
                }
                original
            }
            GroupRequestRecord::Expired => return Err(round_expired()),
            GroupRequestRecord::Absent => {
                let current = strict.sessions.load(sid).await?;
                let license = current.as_ref()
                    .and_then(|state| state.checkpoint.runner_state.as_ref())
                    .and_then(|state| decode_strict_license(&state.state.value));
                if license.as_ref().is_some_and(|license| {
                    license.scope != *scope || license.sid != *sid || spec.target != (SessionTarget::Group { group:license.group.clone() })
                }) {
                    return Err(invalid("group_round_session_binding"));
                }
                let mut request = if let Some(license) = license {
                    if !Self::previous_closed(strict, &license).await? {
                        if current.as_ref().is_some_and(|state| state.recovery.quarantined) {
                            return Ok(AdmitOutcome::Quarantined);
                        }
                        return Err(StoreError::NotApplied { code: "group_round_busy".into() });
                    }
                    let generation = license.generation.checked_add(1)
                        .ok_or_else(|| invalid("group_round_generation"))?;
                    self.group_round_of(scope, command, spec, generation, received_at).await?
                } else {
                    match self.original_group_round(scope, spec, command).await? {
                        Some(original) if same_round_intent(&original, spec, command) => original,
                        Some(_) => return Ok(AdmitOutcome::ContentConflict),
                        None => self.group_round_of(scope, command, spec, NonZeroU64::MIN, received_at).await?,
                    }
                };
                if let Some(initial) = &initial
                    && matches!(self.stage_first_round(initial.clone(), &request).await?,
                        StrictRoundStage::Delivered(AdmitOutcome::ContentConflict))
                {
                    // A concurrent identical bootstrap may have selected
                    // its own clock-derived fields first.
                    match self.original_group_round(scope, spec, command).await? {
                        Some(original) if same_round_intent(&original, spec, command) => request = original,
                        _ => return Ok(AdmitOutcome::ContentConflict),
                    }
                }
                request
            }
        };
        let mut outcome = strict.rounds.admit(&request).await?;
        if outcome == Admission::Conflict {
            // Lookup is not a reservation. A concurrent same-key successor
            // may have frozen a different deadline before our bind CAS.
            if let GroupRequestRecord::Accepted(original) | GroupRequestRecord::Prepared(original) =
                strict.rounds.lookup(&identity).await?
                && original != request
                && same_round_intent(&original, spec, command)
            {
                outcome = strict.rounds.admit(&original).await?;
            }
        }
        match outcome {
            Admission::New { accepted } | Admission::Replay { accepted } => {
                Ok(AdmitOutcome::Accepted(AdmissionReceipt {
                    sid: accepted.input.key.sid,
                    tid: accepted.input.key.tid,
                    input_id: command.input.input_id.clone(),
                    business_digest: accepted.request_digest,
                }))
            }
            Admission::Busy => Err(StoreError::NotApplied {
                code: "group_round_busy".into(),
            }),
            Admission::Conflict => Ok(AdmitOutcome::ContentConflict),
            Admission::Expired => Err(round_expired()),
        }
    }

    fn initialize(
        &self,
        scope: &TaskScope,
        command: &TaskAdmissionCommand,
        now: TimestampMillis,
    ) -> Result<AdmitRequest, StoreError> {
        let input = command.input.clone();
        let create_session = command
            .create_session
            .as_ref()
            .map(|definition| {
                let shard = input
                    .sid
                    .shard()
                    .map_err(|_| invalid("session_id_format"))?;
                let digest = bcs_dist_encoding::digest_json(&serde_json::json!({
                    "target": definition.target, "mode": definition.mode_envelope,
                    "authorized_agents": definition.authorized_agents, "limits": definition.limits,
                }));
                Ok(SessionSpec {
                    schema_version: SESSION_SCHEMA_VERSION,
                    sid: input.sid.clone(),
                    shard,
                    scope: scope.clone(),
                    target: definition.target.clone(),
                    mode_envelope: definition.mode_envelope.clone(),
                    authorized_agents: definition.authorized_agents.clone(),
                    limits: definition.limits.clone(),
                    digest,
                    created_at: now,
                })
            })
            .transpose()?;
        let create_task = command.start_task.then(|| TaskSnapshot {
            deadline: None,
            schema_version: 1,
            scope: scope.clone(),
            sid: input.sid.clone(),
            tid: input.tid.clone(),
            content: TaskContent {
                status: TaskStatus::Submitted,
                interactions: vec![],
                snapshot: Payload::Inline(
                    serde_json::json!({"format_version":DISPLAY_FORMAT_VERSION,"units":[]}),
                ),
                result_ref: None,
            },
            output_limits: PHASE_ONE_OUTPUT_LIMITS,
            output_usage: OutputUsage::default(),
            snapshot_event_id: None,
            source_commit: CommitSeq(0),
            created_at: now,
            updated_at: now,
        });
        Ok(AdmitRequest {
            scope: scope.clone(),
            input,
            create_session,
            create_task,
        })
    }

    async fn recover(
        &self,
        scope: &TaskScope,
        command: &TaskAdmissionCommand,
        original: AdmitRequest,
    ) -> Result<AdmitOutcome, StoreError> {
        // Caller intent and initialized request integrity are distinct checks.
        // Never compare a newly generated timestamp/config with the original.
        let same = original.scope == *scope
            && original.input.schema_version == command.input.schema_version
            && original.input.input_id == command.input.input_id
            && original.input.sid == command.input.sid
            && original.input.tid == command.input.tid
            && original.input.body == command.input.body
            && original.create_task.is_some() == command.start_task
            && command.create_session.as_ref().is_none_or(|proposed| {
                original
                    .create_session
                    .as_ref()
                    .is_some_and(|frozen| frozen.target == proposed.target)
            });
        if !same {
            return Ok(AdmitOutcome::ContentConflict);
        }
        self.inbox.admit(original).await
    }
}

pub(crate) fn group_of(spec: &SessionSpec) -> Result<&GroupId, StoreError> {
    match &spec.target {
        SessionTarget::Group { group } if spec.mode_envelope.mode == CollaborationMode::StateMachine && spec.mode_envelope.mode_version == 1 => Ok(group),
        _ => Err(invalid("group_target_or_mode")),
    }
}

pub(crate) fn config_of(spec: &SessionSpec) -> Result<bcs_service_api::core::dist_fsm::FsmModeConfig, StoreError> {
    group_of(spec)?;
    let Payload::Inline(value) = &spec.mode_envelope.payload else { return Err(invalid("group_config_unresolved")); };
    let config: bcs_service_api::core::dist_fsm::FsmModeConfig = serde_json::from_value(value.clone()).map_err(|_| invalid("group_config_encoding"))?;
    if bcs_dist_encoding::digest_json(value) != spec.mode_envelope.digest || config.workflow.revision != spec.mode_envelope.revision {
        return Err(invalid("group_config_mismatch"));
    }
    Ok(config)
}

fn same_round_intent(
    original: &GroupStartRequest,
    spec: &SessionSpec,
    command: &TaskAdmissionCommand,
) -> bool {
    let key = &original.input.key;
    key.scope == spec.scope
        && matches!(&spec.target, SessionTarget::Group { group } if group == &key.group)
        && key.sid == command.input.sid
        && key.tid == command.input.tid
        && original.request_id.0 == command.input.input_id.0
        && original.request_digest == command.input.business_digest
}

fn round_expired() -> StoreError {
    StoreError::NotApplied { code: "group_round_expired".into() }
}

fn invalid(code: &str) -> StoreError {
    StoreError::Invalid { code: code.into() }
}
#[async_trait]
impl TaskAdmissionCoreService for WorkerTaskAdmission {
    async fn lookup_group_start(
        &self, scope: &TaskScope, group: &GroupId, id: &InputId,
    ) -> Result<GroupStartLookup, StoreError> {
        let request = RequestId(id.0.clone());
        let key = GroupRequestIdentity::strict(scope, group, &request);
        Ok(match self.strict_admission()?.rounds.lookup(&key).await? {
            GroupRequestRecord::Absent => GroupStartLookup::Absent,
            GroupRequestRecord::Prepared(_) => GroupStartLookup::Prepared,
            GroupRequestRecord::Expired => GroupStartLookup::Expired,
            GroupRequestRecord::Accepted(round) => {
                let key = round.input.key;
                if key.scope != *scope || key.group != *group || round.request_id != request {
                    return Err(invalid("group_request_binding"));
                }
                GroupStartLookup::Accepted(AdmissionReceipt {
                    sid: key.sid, tid: key.tid, input_id: id.clone(), business_digest: round.request_digest,
                }, round.return_configuration.get("effective_wait_ms").and_then(|v| v.as_u64()))
            }
        })
    }

    async fn admit(
        &self,
        scope: &TaskScope,
        command: TaskAdmissionCommand,
    ) -> Result<AdmitOutcome, StoreError> {
        let received_at = command.received_at.unwrap_or_else(|| (self.now)());
        if command.start_task != matches!(command.input.body, InputBody::User { .. })
            || (!command.start_task && command.create_session.is_some())
        {
            return Err(invalid("invalid_task_creation"));
        }
        // Route by the durable entrance, not by whether this start also
        // creates a session. Neither initial nor successor Group REST rounds
        // may use the generic JSON-RPC inbox path.
        if command.start_task
            && CreationSource::of_sid(&command.input.sid) == Some(CreationSource::GroupA2a)
        {
            return self.admit_strict_start(scope, &command, received_at).await;
        }
        // The Gateway has checked the request's entrance and grants. Only
        // a GroupA2a Cancel can use the licensed control entry; legacy and
        // other controls retain the generic Inbox path and its source fence.
        if self.strict.is_some()
            && matches!(command.input.body, InputBody::Cancel { .. })
            && CreationSource::of_sid(&command.input.sid) == Some(CreationSource::GroupA2a)
        {
            return self.inbox.admit_strict_cancel(self.initialize(scope, &command, received_at)?).await;
        }
        if let Some(original) = self.inbox.lookup(scope, &command.input.input_id).await? {
            return self.recover(scope, &command, original).await;
        }
        let request = self.initialize(scope, &command, received_at)?;
        let outcome = self.inbox.admit(request).await;
        if matches!(outcome, Ok(AdmitOutcome::ContentConflict))
            || matches!(&outcome, Err(StoreError::Invalid { code }) if code == "task_deadline_range")
        {
            // The initial miss is not a reservation: another gateway may have
            // won with a valid earlier timestamp, even if our budget overflows.
            if let Some(original) = self.inbox.lookup(scope, &command.input.input_id).await? {
                return self.recover(scope, &command, original).await;
            }
        }
        outcome
    }
}
