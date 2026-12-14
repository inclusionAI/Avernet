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
        .unwrap()
    };
    let append = || ActionIntent::Show {
        tid: task().tid,
        source: CorrelationKey("source".into()),
        artifact_id: ArtifactId("answer".into()),
        class: OutputClass::Output,
        update: ArtifactUpdate::AppendText {
            delta: Payload::Inline(serde_json::json!("!")),
        },
    };
    let streamed = || vec![show("hi".into()), append(), show("hi!".into())];
    let mut actions = streamed();
    actions.push(finish());
    let result = validate(&direct, actions.clone());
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
    assert_eq!(
        validate(&spec(), actions).events.len(),
        3,
        "other modes retain their events"
    );
    assert_eq!(
        validate(&direct, streamed()).events.len(),
        3,
        "nonterminal replacements are retained"
    );
    let corrected = validate(
        &direct,
        vec![
            show("hi".into()),
            append(),
            show("corrected".into()),
            finish(),
        ],
    );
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
            content_format: DisplayContentFormat::Parts,
            content: parts.clone(),
        }],
    };
    let change = |id: &str, update| ActionIntent::Show {
        tid: task().tid,
        source: CorrelationKey("agent".into()),
        artifact_id: ArtifactId(id.into()),
        class: OutputClass::Output,
        update,
    };
    let mut actions = vec![
        change(
            "a",
            ArtifactUpdate::UpsertParts {
                content: Payload::Inline(parts.clone()),
            },
        ),
        change(
            "b",
            ArtifactUpdate::UpsertParts {
                content: Payload::Inline(parts.clone()),
            },
        ),
        change(
            "a",
            ArtifactUpdate::Upsert {
                content: Payload::Inline(parts.clone()),
            },
        ),
        change(
            "a",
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
    assert_eq!(result.events.len(), 3);
    assert!(
        matches!(&result.events[0], OutputBody::Artifact { artifact_id, .. } if artifact_id.0 == "b")
    );
    assert_eq!(result.display.units.len(), 2);
    assert_eq!(result.display.units[0], committed.units[0]);
    assert_eq!(
        result.finish.unwrap().1,
        Payload::Inline(serde_json::json!("authoritative"))
    );
}
