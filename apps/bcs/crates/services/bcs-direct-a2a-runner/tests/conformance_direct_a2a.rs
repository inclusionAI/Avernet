#![allow(clippy::unwrap_used, reason = "test fixtures and assertions")]
use bcs_direct_a2a_runner::{DirectA2aRunner, DirectA2aState};
use bcs_dist_encoding::digest_json;
use bcs_dist_model::*;
use bcs_service_api::core::dist_runner::*;
use bcs_test_support::contract::distributed::services::collaboration_mode_runner_service_contract_tests;
use serde_json::{Value, json};

fn tid() -> Tid {
    Tid("task".into())
}

fn spec() -> SessionSpec {
    let agent = AgentId("bot".into());
    let config = json!({"agent": agent});
    SessionSpec {
        context_mode: ContextMode::DownstreamAssigned,
        external_context_id: None,
        expires_at_ms: TimestampMillis(0),
        schema_version: 1,
        sid: Sid("session".into()),
        shard: ShardId(0),
        scope: TaskScope {
            tenant: TenantId("tenant".into()),
            principal: PrincipalId("bot:caller".into()),
        },
        target: SessionTarget::DirectAgent { agent: agent.clone() },
        mode_envelope: ModeConfigEnvelope {
            mode: CollaborationMode::DirectA2a,
            mode_version: 1,
            revision: "1".into(),
            digest: digest_json(&config),
            payload: Payload::Inline(config),
        },
        authorized_agents: vec![AuthorizedAgent { agent }],
        limits: SessionLimits {
            max_queued_tasks: 2,
            task_timeout_millis: 1000,
            max_inline_bytes: 65536,
        },
        digest: Digest("test".into()),
        created_at: TimestampMillis(0),
    }
}

fn event(kind: AgentEventKind, value: Value) -> RunnerInput {
    RunnerInput::Agent {
        tid: tid(),
        event: AgentEvent {
            did: Did("task.agent.1".into()),
            holder_epoch: HolderEpoch(1),
            seq: InputSeq(1),
            kind,
            remote_event_id: None,
            payload: Payload::Inline(value),
        },
    }
}

fn chunk(value: &str, append: bool, last: bool) -> RunnerInput {
    event(
        AgentEventKind::Delta,
        json!({
            "artifact":{"artifactId":"a", "parts":[{"text": value}]}, "append": append, "last_chunk": last,
        }),
    )
}

struct Task {
    spec: SessionSpec,
    config: AuthorizedAgent,
    state: DirectA2aState,
}

impl Task {
    async fn new() -> Self {
        let spec = spec();
        let Payload::Inline(raw) = &spec.mode_envelope.payload else { panic!("expected inline config") };
        let config = DirectA2aRunner
            .parse_and_validate_config(
                raw,
                &spec.authorized_agents,
                &spec.limits,
            )
            .unwrap();
        let state = DirectA2aRunner
            .init_task(&spec, &config, &tid(), &Default::default(), TimestampMillis(100))
            .await
            .unwrap();
        Self { spec, config, state }
    }

    async fn reduce(&mut self, input: RunnerInput) -> TypedDecision<DirectA2aState> {
        let decision = DirectA2aRunner
            .reduce_task(
                &self.spec,
                &self.config,
                &tid(),
                &Default::default(),
                &self.state,
                &[input],
                TimestampMillis(100),
            )
            .await
            .unwrap();
        // Exercise the same persisted representation a different Worker would restore.
        self.state =
            serde_json::from_value(serde_json::to_value(&decision.next_state).unwrap()).unwrap();
        decision
    }

    async fn start(&mut self) -> Deadline {
        let payload = Payload::Inline(json!({"parts":[{"text":"hello"}]}));
        let d = self.reduce(RunnerInput::Start { tid: tid(), deadline: TimestampMillis(850), payload: payload.clone() }).await;
        let [ActionIntent::StartDispatch(call)] = &d.actions[..] else {
            panic!("expected a single dispatch")
        };
        assert_eq!(call.agent, self.config.agent);
        assert_eq!(call.source.0, "agent");
        assert_eq!(call.did.0, "task.agent.1");
        assert_eq!(call.downstream_context, None);
        assert_eq!(call.request, payload);
        assert_eq!(call.deadline, TimestampMillis(850));
        assert_eq!(d.next_deadlines.len(), 1);
        d.next_deadlines[0].clone()
    }
}

fn assert_show(action: &ActionIntent, expected: ArtifactUpdate) {
    assert!(
        matches!(action, ActionIntent::Show { artifact_id, update, class: OutputClass::Output, .. }
        if artifact_id.0 == "answer" && update == &expected),
        "{action:?}"
    );
}

fn upsert(text: &str) -> ArtifactUpdate {
    ArtifactUpdate::Upsert { content: Payload::Inline(json!(text)) }
}

#[tokio::test]
async fn malformed_chunk_flags_are_rejected_before_show() {
    let mut task = Task::new().await;
    task.start().await;
    for mut payload in [json!({"append":false}), json!({"last_chunk":false}),
        json!({"append":"true","last_chunk":true}), json!({"append":false,"last_chunk":null})] {
        payload["artifact"] = json!({"artifactId":"a", "parts":[{"text":"hello"}]});
        let result = DirectA2aRunner.reduce_task(
            &task.spec, &task.config, &tid(), &Default::default(), &task.state,
            &[event(AgentEventKind::Delta, payload)], TimestampMillis(100),
        ).await;
        assert!(matches!(result, Err(RunnerError::InvalidWorkflow { .. })));
    }
}

#[tokio::test]
async fn sealed_artifacts_only_accept_one_complete_replacement_per_reattachment() {
    let mut task = Task::new().await;
    task.start().await;
    task.reduce(chunk("hello", false, true)).await;
    for snapshot in [false, true] {
        if snapshot {
            task.reduce(event(AgentEventKind::Snapshot, json!({"task":{"artifacts":[]}}))).await;
        }
        for (append, last) in [(true, true), (true, false), (false, false), (false, true)] {
            let result = DirectA2aRunner.reduce_task(
                &task.spec, &task.config, &tid(), &Default::default(), &task.state,
                &[chunk("hello", append, last)], TimestampMillis(100),
            ).await;
            if snapshot && !append && last {
                assert_show(&result.unwrap().actions[0], upsert("hello"));
            } else {
                assert!(matches!(result, Err(RunnerError::InvalidWorkflow { code }) if code == "delta_after_completion"));
            }
        }
    }
    task.reduce(chunk("hello", false, true)).await;
    let repeated = DirectA2aRunner.reduce_task(
        &task.spec, &task.config, &tid(), &Default::default(), &task.state,
        &[chunk("hello", false, true)], TimestampMillis(100),
    ).await;
    assert!(matches!(repeated, Err(RunnerError::InvalidWorkflow { code }) if code == "delta_after_completion"));
}

#[tokio::test]
async fn delta_snapshot_and_authoritative_final_share_one_output() {
    let mut task = Task::new().await;
    let deadline = task.start().await;
    let first = task.reduce(chunk("hello", true, false)).await;
    assert_show(&first.actions[0], ArtifactUpdate::AppendText { delta: Payload::Inline(json!("hello")) });
    assert_eq!(first.next_deadlines, vec![deadline]);
    let d = task.reduce(chunk("!", true, false)).await;
    assert_show(&d.actions[0], ArtifactUpdate::AppendText { delta: Payload::Inline(json!("!")) });
    let d = task.reduce(chunk("replacement", false, false)).await;
    assert_show(&d.actions[0], upsert("replacement"));
    let d = task
        .reduce(event(
            AgentEventKind::Snapshot,
            json!({"task":{"artifacts":[
                {"artifactId":"a","parts":[{"text":"recovered"}]}
            ]}}),
        ))
        .await;
    assert_show(&d.actions[0], upsert("recovered"));
    let d = task
        .reduce(event(
            AgentEventKind::Final,
            json!({
                "state":"completed", "artifacts":[{"artifactId":"a","parts":[{"text":"final"}]}]
            }),
        ))
        .await;
    assert_show(&d.actions[0], upsert("final"));
    assert!(matches!(
        d.actions[1],
        ActionIntent::FinishTask { status: TerminalStatus::Completed, .. }
    ));
    assert!(d.next_deadlines.is_empty());
}

#[tokio::test]
async fn status_only_and_message_final_preserve_stream() {
    for (value, output) in [
        (json!({"state":"completed"}), None),
        (json!({"state":"completed", "artifacts":[]}), None),
        (json!({"state":"completed", "message":{"parts":[{"text":"Done"}]}}), None),
    ] {
        let mut task = Task::new().await;
        task.start().await;
        task.reduce(chunk("partial", false, true)).await;
        let d = task.reduce(event(AgentEventKind::Final, value)).await;
        if let Some(text) = output {
            assert_show(&d.actions[0], upsert(text));
        }
        assert_eq!(d.actions.len(), 1 + usize::from(output.is_some()));
        assert!(matches!(
            d.actions.last(),
            Some(ActionIntent::FinishTask { status: TerminalStatus::Completed, .. })
        ));
    }
}

#[tokio::test]
async fn mixed_parts_survive_stream_projection_and_snapshot() {
    use bcs_dist_projection::OutputProjectionService;
    use bcs_service_api::{core::dist_projection::OutputProjectionCoreService, port::dist_output::DistOutputAdapterPort};
    let file = json!({"url":"https://example.com/report.pdf", "mediaType":"application/pdf", "metadata":{"label":"report"}});
    let text = json!({"text":"caption", "metadata":{"language":"en"}});
    let data = json!({"data":{"count":1}});
    for parts in [vec![file.clone(), text.clone(), data.clone()], vec![text.clone(), file.clone(), data.clone()]] {
        let mut task = Task::new().await;
        task.start().await;
        let mut display = DisplaySnapshot { format_version: 1, units: vec![] };
        let mut expected = vec![];
        for part in parts {
            let decision = task.reduce(event(AgentEventKind::Delta, json!({
                "artifact":{"artifactId":"a", "parts":[part.clone()]}, "append":true, "last_chunk":expected.len() == 2
            }))).await;
            for action in decision.actions {
                let ActionIntent::Show { source, artifact_id, class, completion, update, .. } = action else { panic!() };
                let change = ArtifactChange { source, artifact_id, class, completion, update };
                let wire = bcs_dist_a2a_output::A2aOutputAdapter.artifact(&change).unwrap();
                assert_eq!(wire["last_chunk"], expected.len() == 2);
                assert_eq!(wire["artifact"]["parts"], json!([part]));
                display = OutputProjectionService.fold_committed(&display, &[change], &PHASE_ONE_OUTPUT_LIMITS).unwrap();
            }
            expected.push(part);
            let wire = bcs_dist_a2a_output::A2aOutputAdapter.snapshot(&serde_json::to_value(&display).unwrap()).unwrap();
            assert_eq!(wire["artifacts"][0]["parts"], json!(expected));
        }
        let final_decision = task.reduce(event(AgentEventKind::Final, json!({"state":"completed"}))).await;
        assert_eq!(final_decision.actions.len(), 1);
        assert!(serde_json::to_string(&task.state).unwrap().len() < 512);
    }
}

#[tokio::test]
async fn message_only_final_supplies_an_answer() {
    let mut task = Task::new().await;
    task.start().await;
    let decision = task.reduce(event(AgentEventKind::Final, json!({
        "state":"completed", "message":{"parts":[{"text":"answer"}]}
    }))).await;
    assert_show(&decision.actions[0], upsert("answer"));
    assert_eq!(decision.actions.len(), 2);
}

#[tokio::test]
async fn questions_preserve_prompts_and_forward_only_the_matching_reply() {
    let mut task = Task::new().await;
    task.start().await;
    for seq in 1..=2 {
        let id = InteractionId(format!("question-{seq}"));
        let (kind, status) = if seq == 1 {
            (AgentEventKind::InputRequired { interaction: id.clone() }, TaskStatus::InputRequired)
        } else {
            (AgentEventKind::AuthRequired { interaction: id.clone() }, TaskStatus::AuthRequired)
        };
        let d = task
            .reduce(event(kind, json!({"message":{"parts":[{"text":"Please confirm"}]}})))
            .await;
        let [ActionIntent::SetStatus { status: waiting, interactions, .. }] = d.actions.as_slice()
        else {
            panic!()
        };
        assert_eq!(waiting, &status);
        assert_eq!(interactions[0].id, id);
        assert_eq!(interactions[0].prompt.as_deref(), Some("Please confirm"));
        assert_eq!(
            interactions[0].origin,
            InteractionOrigin::Dispatch { did: Did("task.agent.1".into()) }
        );
        let reply = RunnerInput::HumanReply {
            tid: tid(),
            interaction: id,
            responder: PrincipalId("bot:caller".into()),
            payload: Payload::Inline(json!({"parts":[{"text":"yes"}]})),
        };
        let d = task.reduce(reply.clone()).await;
        let [
            ActionIntent::ContinueDispatch { did, input },
            ActionIntent::SetStatus { status: TaskStatus::Working, .. },
        ] = d.actions.as_slice()
        else {
            panic!()
        };
        assert_eq!(did.0, "task.agent.1");
        assert_eq!(input.seq.0, seq);
        assert_eq!(input.input_id.0, format!("task.agent.1:in:{seq}"));
        assert!(task.reduce(reply).await.actions.is_empty());
    }
}

#[tokio::test]
async fn timeout_cancels_once_and_remote_error_finishes_immediately() {
    let mut task = Task::new().await;
    let timeout = task.start().await;
    let d = task.reduce(RunnerInput::Timeout(timeout)).await;
    assert!(matches!(
        d.actions.as_slice(),
        [
            ActionIntent::CancelDispatch { .. },
            ActionIntent::FinishTask { status: TerminalStatus::Failed, .. },
        ]
    ));
    assert!(d.next_deadlines.is_empty());
    let mut task = Task::new().await;
    task.start().await;
    let d = task
        .reduce(event(AgentEventKind::Error, json!({"state":"failed","code":"agent_failed"})))
        .await;
    assert!(matches!(
        d.actions.as_slice(),
        [ActionIntent::FinishTask { status: TerminalStatus::Failed, .. }]
    ));
}

#[tokio::test]
async fn thinking_is_ephemeral_and_tools_have_their_own_output_class() {
    let mut task = Task::new().await;
    task.start().await;
    let d = task
        .reduce(event(AgentEventKind::Thinking, json!({"message":{"parts":[{"text":"thinking"}]}})))
        .await;
    assert!(d.actions.is_empty());
    let tool = json!({"toolCallId":"id", "phase":"start", "name":"search", "args":{}});
    let d = task.reduce(event(AgentEventKind::Tool, json!({"tool":tool}))).await;
    assert!(matches!(d.actions.as_slice(), [ActionIntent::Show {
        class: OutputClass::Tool, update: ArtifactUpdate::Upsert {content: Payload::Inline(v)}, ..
    }] if v == &tool));
}

#[tokio::test]
async fn restored_tools_ignore_equal_phases_and_reject_conflicts() {
    async fn rejected(task: &Task, input: RunnerInput, expected: &str) {
        let decision = DirectA2aRunner.reduce_task(
            &task.spec, &task.config, &tid(), &Default::default(), &task.state, &[input], TimestampMillis(100),
        ).await;
        assert!(matches!(decision, Err(RunnerError::InvalidWorkflow { code }) if code == expected));
    }

    let mut task = Task::new().await;
    task.start().await;
    let start = json!({"toolCallId":"lookup","phase":"start","name":"search","args":{"query":"a"}});
    let result = json!({"toolCallId":"lookup","phase":"result","name":"search","isError":false});
    let tool = |record: &Value| event(AgentEventKind::Tool, json!({"tool":record}));
    task.reduce(tool(&start)).await;
    assert!(task.reduce(tool(&start)).await.actions.is_empty());
    let mut renamed = result.clone();
    renamed["name"] = json!("another-tool");
    let mut changed_start = start.clone();
    changed_start["args"]["query"] = json!("b");
    let mut changed_result = result.clone();
    changed_result["isError"] = json!(true);
    rejected(&task, tool(&renamed), "tool_name_changed").await;
    rejected(&task, tool(&changed_start), "conflicting_tool_record").await;
    assert_eq!(task.reduce(tool(&result)).await.actions.len(), 1);
    assert!(task.reduce(tool(&start)).await.actions.is_empty());
    assert!(task.reduce(tool(&result)).await.actions.is_empty());
    rejected(&task, tool(&changed_result), "conflicting_tool_record").await;

    let mut restored = Task::new().await;
    restored.start().await;
    assert_eq!(restored.reduce(tool(&result)).await.actions.len(), 1);
    rejected(&restored, tool(&start), "tool_start_after_result").await;
}

#[tokio::test]
async fn tool_replay_evidence_fits_the_checkpoint_at_capacity() {
    let mut task = Task::new().await;
    task.start().await;
    let limits = PHASE_ONE_OUTPUT_LIMITS;
    for index in 0..limits.max_artifacts {
        for phase in ["start", "result"] {
            let tool = json!({"toolCallId":index.to_string(),"name":"search","phase":phase});
            task.reduce(event(AgentEventKind::Tool, json!({"tool":tool}))).await;
        }
    }
    let checkpoint = serde_json::to_vec(&json!({"format_version":1,"value":task.state})).unwrap();
    assert!(checkpoint.len() <= limits.max_runner_state_bytes as usize);
}

#[tokio::test]
async fn tool_units_share_the_artifact_limit_without_silent_truncation() {
    use bcs_dist_projection::OutputProjectionService;
    use bcs_service_api::core::dist_projection::*;
    let mut task = Task::new().await;
    task.start().await;
    let limits = PHASE_ONE_OUTPUT_LIMITS;
    let mut display = DisplaySnapshot { format_version: DISPLAY_FORMAT_VERSION, units: vec![] };
    let mut usage = OutputUsage::default();
    // Exercise the real 128-unit boundary in the pure reducer/projection pair.
    // Worker persistence and final restore need only one tool in direct_a2a_chain.
    for index in 0..=limits.max_artifacts {
        let decision = if index == 0 {
            task.reduce(chunk("keep", false, true)).await
        } else {
            task.reduce(event(AgentEventKind::Tool,
                json!({"tool":{"toolCallId":index.to_string(),"phase":"result"}}))).await
        };
        let [ActionIntent::Show { source, artifact_id, class, completion, update, .. }] = decision.actions.as_slice() else { panic!() };
        let change = ArtifactChange { source: source.clone(), artifact_id: artifact_id.clone(), class: *class, completion: *completion, update: update.clone() };
        let result = OutputProjectionService.project_candidate(&display, usage, &[change], &limits);
        if index == limits.max_artifacts {
            assert_eq!(result, Err(ProjectionError::OutputQuotaExceeded { budget: OutputBudget::Artifacts }));
        } else {
            let projected = result.unwrap();
            display = projected.snapshot;
            usage = projected.usage;
        }
    }
    assert_eq!(display.units.len(), limits.max_artifacts as usize);
    assert_eq!(display.units[0].content, json!("keep"));
    assert_eq!(display.units[0].class, OutputClass::Output);
    assert!(display.units[1..].iter().all(|unit| unit.class == OutputClass::Tool));
}

#[test]
fn config_requires_the_selected_agent_to_be_authorized() {
    let spec = spec();
    let runner = DirectA2aRunner;
    assert!(runner.shares_session_downstream_context());
    assert!(
        runner
            .parse_and_validate_config(
                &json!({"agent":"other"}),
                &spec.authorized_agents,
                &spec.limits
            )
            .is_err()
    );
    assert!(runner.parse_and_validate_config(&json!({"agent":"bot"}), &[], &spec.limits).is_err());
}

#[tokio::test]
async fn start_uses_only_the_target_agents_assignment_or_frozen_caller_id() {
    let mut task = Task::new().await;
    let mut bindings = std::collections::BTreeMap::from([(AgentId("other".into()), "unrelated".into())]);
    let start = RunnerInput::Start {
        tid: tid(), deadline: TimestampMillis(850), payload: Payload::Inline(json!("hello")),
    };
    for (mode, caller, expected) in [
        (ContextMode::DownstreamAssigned, None, None),
        (ContextMode::DownstreamAssigned, None, Some("remote-a")),
        (ContextMode::CallerProvided, Some("caller/既有-id"), Some("caller/既有-id")),
    ] {
        task.spec.context_mode = mode;
        task.spec.external_context_id = caller.map(str::to_owned);
        let decision = DirectA2aRunner.reduce_task(
            &task.spec, &task.config, &tid(), &bindings, &task.state,
            std::slice::from_ref(&start), TimestampMillis(100),
        ).await.unwrap();
        let [ActionIntent::StartDispatch(call)] = &decision.actions[..] else { panic!() };
        assert_eq!(call.downstream_context.as_deref(), expected);
        bindings.insert(task.config.agent.clone(), "remote-a".into());
    }
    task.spec.external_context_id = None;
    assert!(DirectA2aRunner.reduce_task(
        &task.spec, &task.config, &tid(), &bindings, &task.state, &[start], TimestampMillis(100),
    ).await.is_err());
}

#[tokio::test]
async fn conformance_direct_a2a_replays_the_same_start() {
    let input = RunnerInput::Start { tid: tid(), deadline: TimestampMillis(850), payload: Payload::Inline(json!("hello")) };
    collaboration_mode_runner_service_contract_tests(&DirectA2aRunner, &spec(), &tid(), &[input])
        .await.unwrap();
}

#[tokio::test]
async fn a_working_snapshot_closes_an_out_of_band_question() {
    for auth in [false, true] {
        let mut task = Task::new().await;
        task.start().await;
        let id = InteractionId("question".into());
        let kind = if auth { AgentEventKind::AuthRequired { interaction: id.clone() } }
            else { AgentEventKind::InputRequired { interaction: id.clone() } };
        task.reduce(event(kind, json!({"message":{"parts":[{"text":"Confirm"}]}}))).await;
        for snapshot in [json!({"task":{"artifacts":[]}}),
            json!({"task":{"status":{"state":"TASK_STATE_UNSPECIFIED"}}})] {
            assert!(task.reduce(event(AgentEventKind::Snapshot, snapshot)).await.actions.is_empty());
            assert_eq!(serde_json::to_value(&task.state).unwrap()["awaiting"], "question");
        }
        let working = json!({"task":{"status":{"state":"TASK_STATE_WORKING"}}});
        let decision = task.reduce(event(AgentEventKind::Snapshot, working.clone())).await;
        assert!(matches!(decision.actions.as_slice(),
            [ActionIntent::SetStatus { status: TaskStatus::Working, interactions, .. }] if interactions.is_empty()));
        assert!(serde_json::to_value(&task.state).unwrap()["awaiting"].is_null());
        assert!(task.reduce(event(AgentEventKind::Snapshot, working)).await.actions.is_empty());
        let stale = RunnerInput::HumanReply { tid: tid(), interaction: id,
            responder: PrincipalId("caller".into()), payload: Payload::Inline(json!("late")) };
        assert!(task.reduce(stale).await.actions.is_empty());
    }
}

#[tokio::test]
async fn multiple_text_parts_keep_their_boundaries() {
    let parts = json!([{"text":"first"},{"text":"second"}]);
    for (kind, payload) in [
        (AgentEventKind::Delta, json!({"artifact":{"artifactId":"a","parts":parts},"append":false,"last_chunk":true})),
        (AgentEventKind::Snapshot, json!({"task":{"artifacts":[{"artifactId":"a","parts":parts}]}})),
        (AgentEventKind::Final, json!({"state":"completed","message":{"parts":parts}})),
    ] {
        let mut task = Task::new().await;
        task.start().await;
        let decision = task.reduce(event(kind, payload)).await;
        assert_show(&decision.actions[0], ArtifactUpdate::UpsertParts { content: Payload::Inline(parts.clone()) });
    }
}

#[tokio::test]
async fn format_switches_stay_consistent_with_projection_after_restore() {
    use bcs_dist_projection::OutputProjectionService;
    use bcs_service_api::core::dist_projection::OutputProjectionCoreService;
    let mut task = Task::new().await;
    task.start().await;
    let mut display = DisplaySnapshot { format_version: 1, units: vec![] };
    for (index, (parts, append, snapshot)) in [
        (json!([{"text":"start"}]), false, false),
        (json!([{"url":"https://example.com/file"}]), true, false),
        (json!([{"text":"caption"}]), true, false),
        (json!([{"text":"reset"}]), false, true),
        (json!([{"text":"tail"}]), true, false),
        (json!([{"data":{"n":1}}]), false, true),
        (json!([{"text":"end"}]), true, false),
    ].into_iter().enumerate() {
        let artifact = json!({"artifactId":"a","parts":parts});
        let (kind, payload) = if snapshot { (AgentEventKind::Snapshot, json!({"task":{"artifacts":[artifact]}})) }
            else { (AgentEventKind::Delta, json!({"artifact":artifact,"append":append,"last_chunk":index == 6})) };
        let decision = task.reduce(event(kind, payload)).await;
        for action in decision.actions {
            let ActionIntent::Show { source, artifact_id, class, completion, update, .. } = action else { panic!() };
            display = OutputProjectionService.fold_committed(&display,
                &[ArtifactChange { source, artifact_id, class, completion, update }], &PHASE_ONE_OUTPUT_LIMITS).unwrap();
        }
        let expected = if (3..=4).contains(&index) || index == 0 { DisplayContentFormat::Json }
            else { DisplayContentFormat::Parts };
        assert_eq!(display.units[0].content_format, expected);
    }
    assert_eq!(display.units[0].content, json!([{"data":{"n":1}},{"text":"end"}]));
}
