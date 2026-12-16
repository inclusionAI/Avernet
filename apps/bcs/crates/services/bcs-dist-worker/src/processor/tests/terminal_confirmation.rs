use super::*;

#[test]
fn direct_terminal_reconciliation_keeps_real_changes_without_republishing_confirmations() {
    let mut direct = spec();
    direct.mode_envelope.mode = CollaborationMode::DirectA2a;
    direct.target = SessionTarget::DirectAgent {
        agent: AgentId("agent".into()),
    };
    let display = DisplaySnapshot {
        format_version: 1,
        units: vec![],
    };
    let finish = || ActionIntent::FinishTask {
        tid: task().tid,
        status: TerminalStatus::Completed,
        result: Payload::Inline(serde_json::json!({"state":"completed"})),
    };
    let validate = |spec: &SessionSpec, actions| {
        validate_decision(
            DecisionContext {
                enqueued_at_ms: 10,
                spec,
                task: &task(),
                display: &display,
                dispatches: &BTreeMap::new(),
                deadline_history: &BTreeMap::new(),
                registered_deadlines: &[],
                dispatch_pool: &PoolId("pool".into()),
            },
            decision(actions),
            &OutputProjectionService,
        )
    };
    let start = || {
        let mut action = show("hi".into());
        let ActionIntent::Show { completion, .. } = &mut action else { unreachable!() };
        *completion = ArtifactCompletion::InProgress;
        action
    };
    let append = |completion| ActionIntent::Show {
        tid: task().tid,
        source: CorrelationKey("source".into()),
        artifact_id: ArtifactId("answer".into()),
        class: OutputClass::Output,
        completion,
        update: ArtifactUpdate::AppendText {
            delta: Payload::Inline(serde_json::json!("!")),
        },
    };
    let streamed = || vec![start(), append(ArtifactCompletion::Completed), show("hi!".into())];
    let mut actions = streamed();
    actions.push(finish());
    let result = validate(&direct, actions.clone()).unwrap();
    assert_eq!(
        result.events.len(),
        2,
        "full final confirmation is not another output update"
    );
    assert_eq!(result.display.units[0].content, serde_json::json!("hi!"));
    assert_eq!(
        result.usage.cumulative_bytes, 12,
        "all three inputs still count"
    );
    assert!(matches!(
        result.finish,
        Some((TerminalStatus::Completed, _))
    ));
    assert!(validate(&spec(), actions).is_err());
    assert!(validate(&direct, streamed()).is_err());
    assert!(validate(&direct, vec![start(), finish()]).is_err());
    assert!(validate(&direct, vec![start(), append(ArtifactCompletion::Completed),
        show("changed".into()), finish()]).is_err());
    let closed = validate(&direct, vec![start(), show("hi".into()), finish()]).unwrap();
    assert_eq!(closed.events.len(), 2);
    assert!(matches!(closed.events[1], OutputBody::Artifact { completion: ArtifactCompletion::Completed, .. }));
    let first = validate(&direct, vec![append(ArtifactCompletion::Completed), finish()]).unwrap();
    assert!(matches!(first.events[0], OutputBody::Artifact { update: ArtifactUpdate::Upsert { .. }, .. }));
    let corrected = validate(
        &direct,
        vec![
            start(),
            append(ArtifactCompletion::InProgress),
            show("corrected".into()),
            finish(),
        ],
    ).unwrap();
    assert_eq!(corrected.events.len(), 3);
    assert_eq!(
        corrected.display.units[0].content,
        serde_json::json!("corrected")
    );
}

#[test]
fn terminal_reconciliation_never_conflates_formats_identities_or_status() {
    let mut direct = spec();
    direct.mode_envelope.mode = CollaborationMode::DirectA2a;
    direct.target = SessionTarget::DirectAgent {
        agent: AgentId("agent".into()),
    };
    let parts = serde_json::json!([{"text":"old","metadata":{"lang":"en"}}]);
    let committed = DisplaySnapshot {
        format_version: 1,
        units: vec![DisplayUnit {
            source: CorrelationKey("agent".into()),
            artifact_id: ArtifactId("a".into()),
            class: OutputClass::Output,
            completion: ArtifactCompletion::InProgress,
            content_format: DisplayContentFormat::Parts,
            content: parts.clone(),
        }],
    };
    let change = |id: &str, completion, update| ActionIntent::Show {
        tid: task().tid,
        source: CorrelationKey("agent".into()),
        artifact_id: ArtifactId(id.into()),
        class: OutputClass::Output,
        completion,
        update,
    };
    let mut actions = vec![
        change(
            "a",
            ArtifactCompletion::InProgress,
            ArtifactUpdate::UpsertParts {
                content: Payload::Inline(parts.clone()),
            },
        ),
        change(
            "b",
            ArtifactCompletion::Completed,
            ArtifactUpdate::UpsertParts {
                content: Payload::Inline(parts.clone()),
            },
        ),
        change(
            "a",
            ArtifactCompletion::InProgress,
            ArtifactUpdate::Upsert {
                content: Payload::Inline(parts.clone()),
            },
        ),
        change(
            "a",
            ArtifactCompletion::Completed,
            ArtifactUpdate::UpsertParts {
                content: Payload::Inline(parts),
            },
        ),
    ];
    actions.push(ActionIntent::FinishTask {
        tid: task().tid,
        status: TerminalStatus::Completed,
        result: Payload::Inline(serde_json::json!("authoritative")),
    });
    let result = validate_decision(
        DecisionContext {
            enqueued_at_ms: 10,
            spec: &direct,
            task: &task(),
            display: &committed,
            dispatches: &BTreeMap::new(),
            deadline_history: &BTreeMap::new(),
            registered_deadlines: &[],
            dispatch_pool: &PoolId("pool".into()),
        },
        decision(actions),
        &OutputProjectionService,
    )
    .unwrap();
    assert_eq!(result.events.len(), 4);
    assert!(
        matches!(&result.events[1], OutputBody::Artifact { artifact_id, .. } if artifact_id.0 == "b")
    );
    assert_eq!(result.display.units.len(), 2);
    assert_eq!(result.display.units[0].content, committed.units[0].content);
    assert_eq!(result.display.units[0].content_format, DisplayContentFormat::Parts);
    assert_eq!(result.display.units[0].completion, ArtifactCompletion::Completed);
    assert_eq!(
        result.finish.unwrap().1,
        Payload::Inline(serde_json::json!("authoritative"))
    );
}
