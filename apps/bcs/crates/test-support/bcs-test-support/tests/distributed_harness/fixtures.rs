use super::*;
use serde_json::json;

pub fn scope() -> TaskScope {
    TaskScope {
        tenant: TenantId("tenant-a".into()),
        principal: PrincipalId("caller-a".into()),
    }
}

pub fn instance() -> Instance {
    Instance {
        node: "worker-a".into(),
        incarnation: "boot-2".into(),
    }
}

pub fn owner() -> SessionOwnership {
    SessionOwnership {
        sid: Sid("session-a".into()),
        shard: ShardId(42),
        owner: ShardOwner {
            instance: instance(),
            epoch: WorkerEpoch(14),
        },
    }
}

pub fn position() -> InboxPos {
    InboxPos {
        sid: owner().sid,
        token: ReplayToken {
            backend: BackendId("fixture".into()),
            generation: LogGeneration("generation-2".into()),
            value: "position-8".into(),
        },
    }
}

pub fn proof() -> CommitReceipt {
    CommitReceipt {
        sid: owner().sid,
        owner: owner().owner,
        commit_id: CommitId("commit-8".into()),
        content_digest: Digest("checkpoint-digest".into()),
        sequence: CommitSeq(8),
        consumed: Some(position()),
        proof: "commit-proof".into(),
    }
}

pub fn source() -> EffectSource {
    EffectSource {
        require_current_owner: false,
        commit: proof(),
        effect_id: EffectId {
            sid: owner().sid,
            commit: CommitSeq(8),
            index: NonZeroU32::MIN,
        },
        content_digest: Digest("effect-digest".into()),
    }
}

pub fn payload() -> Payload {
    Payload::Inline(json!({"text":"continue"}))
}

pub fn input() -> InputEnvelope {
    InputEnvelope {
        hop: Default::default(),
        schema_version: 1,
        sid: owner().sid,
        tid: Tid("task-a".into()),
        input_id: InputId("input-a".into()),
        business_digest: Digest("input-digest".into()),
        body: InputBody::User { payload: payload() },
    }
}

pub fn receipt() -> AdmissionReceipt {
    let input = input();
    AdmissionReceipt {
        sid: input.sid,
        tid: input.tid,
        input_id: input.input_id,
        business_digest: input.business_digest,
    }
}

pub fn admission() -> AdmitRequest {
    AdmitRequest {
        scope: scope(),
        input: input(),
        create_session: Some(spec()),
        create_task: Some(snapshot()),
    }
}

pub fn content() -> TaskContent {
    TaskContent {
        detail: Default::default(),
        status: TaskStatus::Working,
        interactions: vec![],
        snapshot: payload(),
        result_ref: None,
    }
}

pub fn event_id() -> EventId {
    EventId {
        commit: CommitSeq(8),
        index: NonZeroU32::MIN,
    }
}

pub fn task_view() -> TaskView {
    TaskView {
        scope: scope(),
        sid: owner().sid,
        tid: input().tid,
        content: content(),
        covered_through: Some(event_id()),
    }
}

pub fn snapshot() -> TaskSnapshot {
    TaskSnapshot {
        deadline: None,
        schema_version: 2,
        scope: scope(),
        sid: owner().sid,
        tid: input().tid,
        content: content(),
        output_limits: PHASE_ONE_OUTPUT_LIMITS,
        output_usage: OutputUsage::default(),
        snapshot_event_id: Some(event_id()),
        source_commit: CommitSeq(8),
        created_at: TimestampMillis(100),
        updated_at: TimestampMillis(200),
    }
}

pub fn cursor() -> TaskCursor {
    TaskCursor {
        sid: owner().sid,
        tid: input().tid,
        token: position().token,
    }
}

pub fn state() -> RunnerState {
    RunnerState {
        format_version: 1,
        value: json!({"step":1}),
    }
}

pub fn checkpoint() -> Checkpoint {
    Checkpoint {
        format_version: 1,
        commit_seq: CommitSeq(8),
        consumed: Some(position()),
        tasks: vec![TaskProgress {
            trace_id: None,
            steps: 0,
            tid: input().tid,
            phase: TaskPhase::Running,
            input: payload(),
            result_ref: None,
            output_limits: PHASE_ONE_OUTPUT_LIMITS,
            output_usage: OutputUsage::default(),
            publication: SnapshotProgress::default(),
            finalization: None,
        }]
        .into(),
        downstream_contexts: Default::default(),
        pending_cancel_did: None,
        runner_state: Some(TaskRunnerState {
            tid: input().tid,
            state: state(),
        }),
        dispatch_seq: Default::default(),
        deadlines: vec![],
        deadline_history: Default::default(),
        view_drafts: Default::default(),
        last_event_id: Some(event_id()),
        outbox: Some(CommittedBatch {
            created_at: None,
            commit_id: proof().commit_id,
            source_commit: CommitSeq(8),
            content_digest: Digest("batch-digest".into()),
            effects: vec![Effect {
                id: source().effect_id,
                content_digest: source().content_digest,
                kind: EffectKind::PublishSnapshot {
                    snapshot: snapshot(),
                },
            }],
        }),
    }
}

pub fn target() -> AgentId {
    AgentId("agent-a".into())
}

pub fn spec() -> SessionSpec {
    SessionSpec {
        context_mode: ContextMode::DownstreamAssigned, external_context_id: None,
        expires_at_ms: TimestampMillis(0),
        schema_version: 1,
        sid: owner().sid,
        shard: owner().shard,
        scope: scope(),
        target: SessionTarget::Group { group: GroupId("group-a".into()) },
        mode_envelope: ModeConfigEnvelope {
            mode: CollaborationMode::StateMachine,
            mode_version: 1,
            revision: "2".into(),
            digest: Digest("workflow-digest".into()),
            payload: Payload::Inline(serde_json::json!({})),
        },
        authorized_agents: vec![AuthorizedAgent {
            agent: target(),
        }],
        limits: SessionLimits {
            max_queued_tasks: 10,
            task_timeout_millis: 60_000,
            max_inline_bytes: 4096,
        },
        digest: Digest("spec-digest".into()),
        created_at: TimestampMillis(100),
    }
}

pub fn dispatch_view() -> DispatchView {
    DispatchView {
        spec: DispatchSpec {
            hop: Default::default(),
            schema_version: 1,
            sid: owner().sid,
            tid: input().tid,
            did: Did("dispatch-a".into()),
            source: CorrelationKey("node-a".into()),
            attempt: 1,
            agent: target(),
            pool: PoolId("pool-a".into()),
            downstream_context: None,
            request: payload(),
            deadline: TimestampMillis(60_100),
        },
        control: DispatchControlState {
            cancel: None,
            pending_input: vec![],
        },
        execution: DispatchExecution {
            holder: Some(holder()),
            phase: DispatchPhase::Accepted,
            remote: Some(remote()),
            direct_message: None,
            rejected_input: None,
            confirmed_input_through: Some(InputSeq(1)),
            cancellation: CancelObservation::NotSent,
            outcome: None,
        },
    }
}

pub fn holder() -> Holder {
    Holder {
        instance: instance(),
        epoch: HolderEpoch(3),
    }
}

pub fn remote() -> RemoteTaskRef {
    RemoteTaskRef {
        hitl: false,
        task_id: "remote-a".into(),
        context_id: None,
    }
}

pub fn final_record() -> FinalTaskRecord {
    FinalTaskRecord {
        detail: Default::default(),
        schema_version: 2,
        scope: scope(),
        sid: owner().sid,
        tid: input().tid,
        status: TerminalStatus::Completed,
        snapshot: payload(),
        result: payload(),
        source_commit: CommitSeq(8),
        finalized_at: TimestampMillis(300),
    }
}

pub fn blob() -> BlobRef {
    BlobRef {
        key: "result-a".into(),
        digest: Digest("content-digest".into()),
    }
}
