#![allow(
    clippy::unwrap_used,
    clippy::expect_used,
    reason = "processor behavior tests"
)]
use super::decision::*;
use bcs_dist_model::*;
use bcs_dist_projection::OutputProjectionService;
use bcs_service_api::{core::dist_runner::*, port::repo::distributed::session::*};
use std::collections::BTreeMap;

pub(super) fn task() -> TaskProgress {
    TaskProgress {
        trace_id: Some("trace-a".into()),
        steps: 0,
        tid: Tid("s0001.session.task".into()),
        phase: TaskPhase::Running,
        input: Payload::Inline(serde_json::Value::Null),
        result_ref: None,
        output_limits: PHASE_ONE_OUTPUT_LIMITS,
        output_usage: OutputUsage::default(),
        publication: SnapshotProgress::default(),
        finalization: None,
    }
}
pub(super) fn spec() -> SessionSpec {
    SessionSpec {
        context_mode: ContextMode::DownstreamAssigned,
        external_context_id: None,
        expires_at_ms: TimestampMillis(0),
        schema_version: 1,
        sid: Sid("s0001.session".into()),
        shard: ShardId(1),
        scope: TaskScope {
            tenant: TenantId("tenant".into()),
            principal: PrincipalId("principal".into()),
        },
        target: SessionTarget::Group { group: GroupId("group".into()) },
        mode_envelope: ModeConfigEnvelope {
            mode: CollaborationMode::StateMachine,
            mode_version: 1,
            revision: "1".into(),
            digest: Digest("digest".into()),
            payload: Payload::Inline(serde_json::json!({})),
        },
        authorized_agents: vec![],
        limits: SessionLimits {
            max_queued_tasks: 32,
            task_timeout_millis: 60000,
            max_inline_bytes: 65536,
        },
        digest: Digest("spec".into()),
        created_at: TimestampMillis(0),
    }
}
fn decision(actions: Vec<ActionIntent>) -> Decision {
    Decision {
        next_state: RunnerState {
            format_version: 1,
            value: serde_json::json!({"next":1}),
        },
        actions,
        next_deadlines: vec![],
    }
}
fn show(text: String) -> ActionIntent {
    ActionIntent::Show {
        tid: task().tid,
        source: CorrelationKey("source".into()),
        artifact_id: ArtifactId("answer".into()),
        class: OutputClass::Output,
        completion: ArtifactCompletion::Completed,
        update: ArtifactUpdate::Upsert {
            content: Payload::Inline(serde_json::json!(text)),
        },
    }
}
fn check(decision: Decision) -> Result<ValidatedDecision, DecisionFailure> {
    validate_decision(
        DecisionContext {
            enqueued_at_ms: 10,
            spec: &spec(),
            task: &task(),
            display: &DisplaySnapshot {
                format_version: 1,
                units: vec![],
            },
            dispatches: &BTreeMap::new(),
            registered_deadlines: &[],
            deadline_history: &BTreeMap::new(),
            dispatch_pool: &PoolId("pool".into()),
        },
        decision,
        &OutputProjectionService,
    )
}

#[test]
fn whole_decision_rejects_terminal_status_after_an_otherwise_valid_show() {
    assert!(matches!(
        check(decision(vec![
            show("hello".into()),
            ActionIntent::SetStatus {
                tid: task().tid,
                status: TaskStatus::Completed,
                interactions: vec![],
            }
        ])),
        Err(DecisionFailure::Invalid("terminal_set_status"))
    ));
}

#[test]
fn large_output_is_accepted_while_private_runner_state_remains_bounded() {
    let text = "x".repeat(9 * 1024 * 1024);
    let output = check(decision(vec![show(text.clone())])).unwrap();
    assert_eq!(output.display.units[0].content, serde_json::json!(text));
    let mut candidate = decision(vec![]);
    candidate.next_state.value = serde_json::json!("x".repeat(65_536));
    assert!(matches!(
        check(candidate),
        Err(DecisionFailure::Invalid("runner_state_bound"))
    ));
}

#[test]
fn validated_output_retains_the_original_operation_and_full_display() {
    let valid = check(decision(vec![show("hello".into())])).unwrap();
    assert_eq!(valid.display.units[0].content, serde_json::json!("hello"));
    assert_eq!(valid.usage.cumulative_bytes, 7);
    assert_eq!(valid.events.len(), 1);
    assert!(matches!(valid.events[0], OutputBody::Artifact { .. }));
}

mod terminal_confirmation;

#[test]
fn sealed_commit_digest_covers_checkpoint_and_rejects_corrupted_late_effects() {
    use super::{
        commit::{seal_candidate, verify_checkpoint},
        effects::{EffectFailure, validate_batch},
    };
    use bcs_service_api::port::repo::distributed::common::*;
    use std::collections::VecDeque;
    let owner = SessionOwnership {
        sid: spec().sid,
        shard: ShardId(1),
        owner: ShardOwner {
            instance: Instance {
                node: "worker".into(),
                incarnation: "one".into(),
            },
            epoch: WorkerEpoch(1),
        },
    };
    let candidate = Checkpoint {
        format_version: 1,
        commit_seq: CommitSeq(1),
        consumed: None,
        tasks: VecDeque::from([task()]),
        downstream_contexts: BTreeMap::new(),
        pending_cancel_did: None,
        runner_state: None,
        dispatch_seq: BTreeMap::new(),
        deadlines: vec![],
        deadline_history: Default::default(),
        view_drafts: BTreeMap::new(),
        last_event_id: None,
        outbox: Some(CommittedBatch {
            created_at: None,
            commit_id: CommitId(String::new()),
            source_commit: CommitSeq(0),
            content_digest: Digest(String::new()),
            effects: vec![],
        }),
    };
    let request = seal_candidate(
        owner.clone(),
        CommitSeq(0),
        CommitId("frozen".into()),
        candidate.clone(),
        false,
        64 * 1024,
    )
    .unwrap();
    let same = seal_candidate(
        owner.clone(),
        CommitSeq(0),
        CommitId("frozen".into()),
        candidate.clone(),
        false,
        64 * 1024,
    )
    .unwrap();
    assert_eq!(request.content_digest, same.content_digest);
    let mut changed = candidate;
    changed.deadlines.push(Deadline {
        id: DeadlineId("timeout-one".into()),
        at: TimestampMillis(10),
        kind: DeadlineKind::Task { tid: task().tid },
    });
    let changed = seal_candidate(
        owner.clone(),
        CommitSeq(0),
        CommitId("frozen".into()),
        changed,
        false,
        64 * 1024,
    )
    .unwrap();
    assert_ne!(request.content_digest, changed.content_digest);
    let receipt = CommitReceipt {
        sid: owner.sid,
        owner: owner.owner,
        commit_id: request.commit_id,
        content_digest: request.content_digest,
        sequence: CommitSeq(1),
        consumed: None,
        proof: "provider-proof".into(),
    };
    verify_checkpoint(&request.candidate, &receipt).unwrap();
    let mut corrupted = request.candidate.clone();
    corrupted.tasks[0].output_usage.cumulative_bytes = 123;
    assert!(verify_checkpoint(&corrupted, &receipt).is_err());
    let mut batch = request.candidate.outbox.unwrap();
    validate_batch(&batch, &receipt).unwrap();
    batch.effects.push(Effect {
        id: EffectId {
            sid: receipt.sid.clone(),
            commit: CommitSeq(1),
            index: std::num::NonZeroU32::MIN,
        },
        content_digest: Digest("forged".into()),
        kind: EffectKind::AppendEvents {
            previous: None,
            events: vec![],
        },
    });
    assert!(matches!(
        validate_batch(&batch, &receipt),
        Err(EffectFailure::Blocked("outbox_effect_identity"))
    ));
}

fn initial() -> Checkpoint {
    Checkpoint {
        format_version: 1,
        commit_seq: CommitSeq(0),
        consumed: None,
        tasks: std::collections::VecDeque::from([task()]),
        downstream_contexts: BTreeMap::new(),
        pending_cancel_did: None,
        runner_state: None,
        dispatch_seq: BTreeMap::new(),
        deadlines: vec![],
        deadline_history: Default::default(),
        view_drafts: BTreeMap::new(),
        last_event_id: None,
        outbox: None,
    }
}
fn metadata(status: TaskStatus) -> TaskSnapshot {
    TaskSnapshot {
        deadline: None,
        schema_version: TASK_CONTENT_SCHEMA_VERSION,
        scope: spec().scope,
        sid: spec().sid,
        tid: task().tid,
        content: TaskContent {
            detail: Default::default(),
            status,
            interactions: vec![],
            snapshot: Payload::Inline(serde_json::json!({"format_version":1,"units":[]})),
            result_ref: None,
        },
        output_limits: PHASE_ONE_OUTPUT_LIMITS,
        output_usage: OutputUsage::default(),
        snapshot_event_id: None,
        source_commit: CommitSeq(0),
        created_at: TimestampMillis(0),
        updated_at: TimestampMillis(0),
    }
}
fn completed(checkpoint: &Checkpoint) -> super::effects::CompletedEffects {
    let batch = checkpoint.outbox.as_ref().unwrap();
    super::effects::CompletedEffects {
        commit_id: batch.commit_id.clone(),
        sequence: batch.source_commit,
        digest: batch.content_digest.clone(),
        saved: BTreeMap::new(),
    }
}

#[test]
fn independent_finalization_only_cancels_unfinished_dispatches() {
    let mut checkpoint = initial();
    for (id, terminal_seen) in [("finished", true), ("running", false)] {
        checkpoint.dispatch_seq.insert(Did(id.into()), DispatchSequence {
            tid: task().tid, holder_epoch: HolderEpoch(1), sequence: InputSeq(1), terminal_seen,
        });
    }
    let result = super::lifecycle::finalize_independently(
        &checkpoint, &metadata(TaskStatus::Working), TerminalStatus::Failed,
        "OutputQuotaExceeded", TimestampMillis(10), None,
    ).unwrap();
    let canceled: Vec<_> = result.outbox.unwrap().effects.into_iter().filter_map(|effect| match effect.kind {
        EffectKind::RequestCancel { did, .. } => Some(did.0),
        _ => None,
    }).collect();
    assert_eq!(canceled, ["running"]);
}

#[test]
fn finish_requires_archive_confirmation_and_a_separate_terminal_commit() {
    use super::transitions::*;
    let decision = check(decision(vec![
        show("hello".into()),
        ActionIntent::FinishTask {
            tid: task().tid,
            status: TerminalStatus::Completed,
            result: Payload::Inline(serde_json::json!({"done":true})),
        },
    ]))
    .unwrap();
    let metadata = metadata(TaskStatus::Submitted);
    let first = apply_decision(&initial(), &metadata, decision, TimestampMillis(10), None).unwrap();
    assert!(matches!(
        first.tasks[0].phase,
        TaskPhase::AwaitingResult {
            status: TerminalStatus::Completed
        }
    ));
    assert!(
        first
            .outbox
            .as_ref()
            .unwrap()
            .effects
            .iter()
            .any(|effect| matches!(effect.kind, EffectKind::SaveResult { .. }))
    );
    assert!(first.outbox.as_ref().unwrap().effects.iter().all(|effect| !matches!(&effect.kind,
        EffectKind::PublishSnapshot { snapshot } if snapshot.content.status == TaskStatus::Completed)));
    assert!(next_checkpoint(&first, None).is_err());
    let mut proof = completed(&first);
    assert!(archive_confirmed(&first, &metadata, TimestampMillis(11), &proof).is_err());
    proof.saved.insert(
        task().tid,
        BlobRef {
            key: "archive".into(),
            digest: Digest("archive-digest".into()),
        },
    );
    let mut mismatched = first.clone();
    mismatched.tasks[0].finalization.as_mut().unwrap().record.result =
        Payload::Inline(serde_json::json!("other result"));
    assert!(archive_confirmed(&mismatched, &metadata, TimestampMillis(11), &proof).is_err(),
        "the archive receipt must match the frozen record, not just its tid");
    let recovered = serde_json::from_slice(&serde_json::to_vec(&first).unwrap()).unwrap();
    let second = archive_confirmed(&recovered, &metadata, TimestampMillis(11), &proof).unwrap();
    let EffectKind::AppendEvents { events, .. } = &second.outbox.as_ref().unwrap().effects[0].kind else {
        panic!("terminal output missing");
    };
    assert_eq!(events[0].hop, HopMetadata::new(11, Some("trace-a".into())));
    assert_eq!(second.commit_seq, CommitSeq(2));
    assert_eq!(second.tasks[0].phase, TaskPhase::Done);
    assert_eq!(
        second.tasks[0].finalization.as_ref().unwrap().record,
        first.tasks[0].finalization.as_ref().unwrap().record
    );
    assert!(
        !second.tasks[0]
            .finalization
            .as_ref()
            .unwrap()
            .terminal_published
    );
    assert!(next_checkpoint(&second, None).is_err());
    for missing in 0..2 {
        let mut partial = second.clone();
        partial.outbox.as_mut().unwrap().effects.remove(missing);
        assert!(super::lifecycle::business_base(&partial, Some(&completed(&partial))).is_err(),
            "both terminal append and snapshot publication must be proven");
    }
    let clean = super::lifecycle::business_base(&second, Some(&completed(&second))).unwrap();
    assert!(clean.tasks.is_empty());
    assert_eq!(clean.commit_seq, second.commit_seq, "planning cleanup is not a CAS");
}

#[test]
fn a_persisted_snapshot_deadline_flushes_the_last_small_delta_without_new_output() {
    use super::transitions::apply_decision;
    let metadata = metadata(TaskStatus::Working);
    let first = apply_decision(
        &initial(),
        &metadata,
        check(decision(vec![show("hello".into())])).unwrap(),
        TimestampMillis(10),
        None,
    )
    .unwrap();
    assert_eq!(first.tasks[0].publication.pending_events, 1);
    assert_eq!(
        first.tasks[0]
            .publication
            .flush_deadline
            .as_ref()
            .unwrap()
            .at,
        TimestampMillis(1010)
    );
    assert!(
        first
            .outbox
            .as_ref()
            .unwrap()
            .effects
            .iter()
            .all(|effect| !matches!(effect.kind, EffectKind::PublishSnapshot { .. }))
    );
    let Payload::Inline(value) = &first.view_drafts[&task().tid].snapshot else {
        panic!()
    };
    let display = serde_json::from_value(value.clone()).unwrap();
    let quiet = validate_decision(
        DecisionContext {
            enqueued_at_ms: 1010,
            spec: &spec(),
            task: &first.tasks[0],
            display: &display,
            dispatches: &BTreeMap::new(),
            registered_deadlines: &[],
            deadline_history: &BTreeMap::new(),
            dispatch_pool: &PoolId("pool".into()),
        },
        decision(vec![]),
        &OutputProjectionService,
    )
    .unwrap();
    let flushed = apply_decision(
        &first,
        &metadata,
        quiet,
        TimestampMillis(1010),
        Some(&completed(&first)),
    )
    .unwrap();
    assert_eq!(flushed.tasks[0].publication.pending_events, 0);
    assert!(flushed.tasks[0].publication.flush_deadline.is_none());
    assert!(flushed.outbox.as_ref().unwrap().effects.iter().any(|effect| matches!(&effect.kind,
        EffectKind::PublishSnapshot { snapshot } if snapshot.snapshot_event_id == first.last_event_id)));
}

#[test]
fn independent_queue_rejection_preserves_the_running_task_and_its_state() {
    use super::{lifecycle::*, transitions::*};
    let mut before = initial();
    before.runner_state = Some(TaskRunnerState {
        tid: task().tid,
        state: decision(vec![]).next_state,
    });
    let mut rejected = metadata(TaskStatus::Submitted);
    rejected.tid = Tid("s0001.session.overflow".into());
    before.tasks.push_back(TaskProgress {
        steps: 0,
        tid: rejected.tid.clone(),
        phase: TaskPhase::Queued,
        ..task()
    });
    let first = finalize_independently(
        &before,
        &rejected,
        TerminalStatus::Rejected,
        "QueueCapacityExceeded",
        TimestampMillis(10),
        None,
    )
    .unwrap();
    assert_eq!(first.runner_state, before.runner_state);
    assert_eq!(first.tasks[0].phase, TaskPhase::Running);
    assert!(matches!(
        first.tasks[1].phase,
        TaskPhase::AwaitingResult {
            status: TerminalStatus::Rejected
        }
    ));
    let mut proof = completed(&first);
    proof.saved.insert(
        rejected.tid.clone(),
        BlobRef {
            key: "archive".into(),
            digest: Digest("result".into()),
        },
    );
    let second = archive_confirmed(&first, &rejected, TimestampMillis(11), &proof).unwrap();
    assert_eq!(second.runner_state, before.runner_state);
    assert_eq!(second.tasks[1].phase, TaskPhase::Done);
    assert!(retire_published(&second, None).is_err());
    let third = retire_published(&second, Some(&completed(&second))).unwrap();
    assert_eq!(third.tasks.len(), 1);
    assert_eq!(third.runner_state, before.runner_state);
    assert!(!third.view_drafts.contains_key(&rejected.tid));
}

#[test]
fn nested_task_ids_do_not_steal_another_tasks_dispatch_obligations() {
    use super::{lifecycle::*, transitions::*};
    let mut before = initial();
    let child = Tid(format!("{}.child", task().tid.0));
    before.tasks[0].tid = child.clone();
    before.runner_state = Some(TaskRunnerState {
        tid: child.clone(),
        state: decision(vec![]).next_state,
    });
    let parent = metadata(TaskStatus::Submitted);
    before.tasks.push_back(TaskProgress {
        phase: TaskPhase::Queued,
        ..task()
    });
    let did = Did(format!("{}.dispatch", child.0));
    before.dispatch_seq.insert(
        did.clone(),
        DispatchSequence {
            terminal_seen: false,
                    tid: child.clone(),
            holder_epoch: HolderEpoch(1),
            sequence: InputSeq(0),
        },
    );
    let first = finalize_independently(
        &before,
        &parent,
        TerminalStatus::Canceled,
        "CanceledByUser",
        TimestampMillis(1),
        None,
    )
    .unwrap();
    assert!(
        first
            .outbox
            .as_ref()
            .unwrap()
            .effects
            .iter()
            .all(|e| !matches!(e.kind, EffectKind::RequestCancel { .. }))
    );
    let mut proof = completed(&first);
    proof.saved.insert(
        parent.tid.clone(),
        BlobRef {
            key: "parent-result".into(),
            digest: Digest("parent".into()),
        },
    );
    let second = archive_confirmed(&first, &parent, TimestampMillis(2), &proof).unwrap();
    let third = retire_published(&second, Some(&completed(&second))).unwrap();
    assert_eq!(third.dispatch_seq[&did].tid, child);
}

#[test]
fn task_deadlines_replace_runner_owned_entries_and_deduplicate_runtime_timeout() {
    use super::{lifecycle::*, transitions::*};
    let mut before = initial();
    let owned = Deadline {
        id: task_timeout_id(&task().tid),
        at: TimestampMillis(60000),
        kind: DeadlineKind::Task { tid: task().tid },
    };
    before.deadlines.push(owned.clone());
    let custom = Deadline {
        id: DeadlineId("runner-timeout".into()),
        at: TimestampMillis(10000),
        kind: DeadlineKind::Task { tid: task().tid },
    };
    let mut first_decision = check(decision(vec![])).unwrap();
    first_decision.deadlines = vec![owned.clone(), custom.clone()];
    let metadata = metadata(TaskStatus::Working);
    let first =
        apply_decision(&before, &metadata, first_decision, TimestampMillis(1), None).unwrap();
    assert_eq!(first.deadlines, vec![owned.clone(), custom]);
    let mut second_decision = check(decision(vec![])).unwrap();
    second_decision.deadlines = vec![owned.clone()];
    let second = apply_decision(
        &first,
        &metadata,
        second_decision,
        TimestampMillis(2),
        Some(&completed(&first)),
    )
    .unwrap();
    assert_eq!(second.deadlines, vec![owned]);
}

#[test]
fn quiet_snapshot_flush_preserves_custom_task_deadlines_and_private_state() {
    use super::transitions::*;
    let metadata = metadata(TaskStatus::Working);
    let custom = Deadline {
        id: DeadlineId("runner-deadline".into()),
        at: TimestampMillis(20000),
        kind: DeadlineKind::Task { tid: task().tid },
    };
    let mut decision = check(decision(vec![show("last delta".into())])).unwrap();
    decision.deadlines.push(custom.clone());
    let first = apply_decision(&initial(), &metadata, decision, TimestampMillis(10), None).unwrap();
    assert!(first.tasks[0].publication.flush_deadline.is_some());
    let Payload::Inline(value) = &first.view_drafts[&task().tid].snapshot else {
        panic!()
    };
    let display = serde_json::from_value(value.clone()).unwrap();
    let flushed = flush_snapshot(
        &first,
        &metadata,
        display,
        TimestampMillis(1010),
        Some(&completed(&first)),
    )
    .unwrap();
    assert_eq!(flushed.deadlines, vec![custom]);
    assert_eq!(flushed.runner_state, first.runner_state);
    assert!(flushed.tasks[0].publication.flush_deadline.is_none());
    assert_eq!(flushed.tasks[0].steps, first.tasks[0].steps);
}

#[test]
fn repeated_status_actions_are_rejected_before_building_unbounded_status_events() {
    let status = ActionIntent::SetStatus {
        tid: task().tid,
        status: TaskStatus::Working,
        interactions: vec![],
    };
    assert!(matches!(check(decision(vec![status.clone(), status])),
        Err(DecisionFailure::Invalid("multiple_status_actions"))));
}

#[test]
fn encoded_interaction_metadata_at_the_limit_fits_and_one_more_byte_fails_the_task() {
    let did = Did(format!("{}.agent.1", task().tid.0));
    let mut interactions = vec![Interaction {
        id: InteractionId("question".into()),
        origin: InteractionOrigin::Dispatch { did: did.clone() },
        kind: InteractionKind::HumanInput,
        prompt: Some(String::new()),
    }];
    let budget = MAX_INTERACTION_METADATA_BYTES - serde_json::to_vec(&interactions).unwrap().len();
    interactions[0].prompt = Some("a".repeat(budget));
    let dispatches = BTreeMap::from([(
        did.clone(),
        DispatchSpec {
            hop: Default::default(),
            schema_version: DISPATCH_SCHEMA_VERSION,
            did,
            sid: spec().sid,
            tid: task().tid,
            source: CorrelationKey("agent".into()),
            agent: AgentId("bot".into()),
            pool: PoolId("pool".into()),
            attempt: 1,
            downstream_context: None,
            request: Payload::Inline(serde_json::Value::Null),
            deadline: TimestampMillis(1000),
        },
    )]);
    let ask = |interactions| {
        validate_decision(
            DecisionContext {
                enqueued_at_ms: 10,
                spec: &spec(),
                task: &task(),
                display: &DisplaySnapshot {
                    format_version: 1,
                    units: vec![],
                },
                dispatches: &dispatches,
                registered_deadlines: &[],
                deadline_history: &BTreeMap::new(),
                dispatch_pool: &PoolId("pool".into()),
            },
            decision(vec![ActionIntent::SetStatus {
                tid: task().tid,
                status: TaskStatus::InputRequired,
                interactions,
            }]),
            &OutputProjectionService,
        )
    };
    assert!(ask(interactions.clone()).is_ok());
    interactions[0].prompt.as_mut().unwrap().push('b');
    assert!(matches!(
        ask(interactions),
        Err(DecisionFailure::OutputQuota)
    ));
}

fn start_request(agent: &str) -> ActionIntent {
    ActionIntent::StartDispatch(DispatchRequest {
        schema_version: DISPATCH_SCHEMA_VERSION,
        sid: spec().sid,
        tid: task().tid,
        did: Did(format!("{}.dispatch", task().tid.0)),
        source: CorrelationKey("answer".into()),
        attempt: 1,
        agent: AgentId(agent.into()),
        downstream_context: None,
        request: Payload::Inline(serde_json::json!("request")),
        deadline: TimestampMillis(1000),
    })
}
fn check_dispatch(agent: &str, pool: &str) -> Result<ValidatedDecision, DecisionFailure> {
    let mut session = spec();
    session.authorized_agents = vec![AuthorizedAgent { agent: AgentId("agent-a".into()) }];
    validate_decision(
        DecisionContext {
            enqueued_at_ms: 10,
            spec: &session,
            task: &task(),
            display: &DisplaySnapshot { format_version: 1, units: vec![] },
            dispatches: &BTreeMap::new(),
            registered_deadlines: &[Deadline { id: super::lifecycle::task_timeout_id(&task().tid), at: TimestampMillis(750),
                kind: DeadlineKind::Task { tid: task().tid } }],
            deadline_history: &BTreeMap::new(),
            dispatch_pool: &PoolId(pool.into()),
        },
        decision(vec![start_request(agent)]),
        &OutputProjectionService,
    )
}

#[test]
fn a_dispatch_to_an_unauthorized_agent_is_rejected() {
    assert_eq!(
        check_dispatch("agent-b", "pool-x").err(),
        Some(DecisionFailure::Invalid("dispatch_binding"))
    );
}

#[test]
fn the_worker_fixes_the_pool_of_each_new_dispatch_from_its_own_configuration() {
    for pool in ["pool-x", "pool-y"] {
        let validated = check_dispatch("agent-a", pool).unwrap();
        let [EffectKind::CreateDispatch { spec }] = &validated.effects[..] else {
            panic!("expected one CreateDispatch effect")
        };
        assert_eq!(spec.pool, PoolId(pool.into()));
        assert_eq!(spec.hop, HopMetadata::new(10, Some("trace-a".into())));
        assert_eq!(spec.deadline, TimestampMillis(750));
        assert_eq!(spec.agent, AgentId("agent-a".into()));
    }
}

#[test]
fn an_unusable_worker_pool_fails_the_decision_instead_of_committing_a_dispatch() {
    assert_eq!(
        check_dispatch("agent-a", "").err(),
        Some(DecisionFailure::Invalid("action_identity"))
    );
}

#[test]
fn first_working_is_one_covered_effect_but_a_later_round_keeps_the_prior_head() {
    let make = |base: &Checkpoint| super::transitions::apply_decision(
        base, &metadata(TaskStatus::Submitted), check(decision(vec![])).unwrap(),
        TimestampMillis(10), None,
    ).unwrap();
    let first = make(&initial());
    let effects = first.outbox.unwrap().effects;
    assert_eq!(effects.len(), 1);
    let body = serde_json::to_value(&effects[0].kind).unwrap();
    assert_eq!(body["kind"], "publish_working");
    assert_eq!(body["event"]["hop"], serde_json::json!({"enqueued_at_ms":10,"trace_id":"trace-a"}));
    assert_eq!(body["event"]["id"], body["snapshot"]["snapshot_event_id"]);
    let mut later = initial();
    later.commit_seq = CommitSeq(4);
    later.last_event_id = Some(EventId { commit: CommitSeq(3), index: std::num::NonZeroU32::MIN });
    let effects = make(&later).outbox.unwrap().effects;
    assert!(matches!(&effects[..], [Effect { kind: EffectKind::PublishWorking { previous, event, snapshot }, .. }]
        if *previous == later.last_event_id && snapshot.snapshot_event_id == Some(event.id)));
}

#[test]
fn sealing_ignores_hop_fields_but_preserves_nested_business_fields() {
    use super::{capacity::owner, commit::seal_candidate, transitions::apply_decision};
    let seal = |trace: &str, at, payload: &str| {
        let mut base = initial();
        base.tasks[0].trace_id = Some(trace.into());
        let mut decision = check_dispatch("agent-a", "pool").unwrap();
        decision.hop = HopMetadata::new(at, base.tasks[0].trace_id.clone());
        let EffectKind::CreateDispatch { spec } = &mut decision.effects[0] else { panic!() };
        spec.hop = decision.hop.clone();
        spec.request = Payload::Inline(serde_json::json!({"hop":{"trace_id":payload}}));
        let mut owner = owner();
        owner.sid = spec.sid.clone();
        let candidate = apply_decision(&base, &metadata(TaskStatus::Submitted), decision, TimestampMillis(10), None).unwrap();
        seal_candidate(owner, CommitSeq(0), CommitId("same".into()), candidate, false, 65536).unwrap()
    };
    let first = seal("first", 9, "business");
    let replay = seal("another", 100000, "business");
    assert_ne!(first.candidate, replay.candidate);
    assert_eq!(first.content_digest, replay.content_digest);
    assert_ne!(first.content_digest, seal("first", 9, "changed").content_digest);
}
