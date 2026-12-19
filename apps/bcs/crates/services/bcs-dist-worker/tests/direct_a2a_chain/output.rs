use super::*;
use bcs_service_api::{
    core::dist_connector::{DistConnectorCoreService, Report, ReportCursor},
    port::{dist_output::*, repo::distributed::{dispatch::DispatchControlPort, inbox::InboxProducerPort, result::BlobStorePort, task_feed::*}},
};

pub(super) async fn assert_chain_hops(fixture: &Fixture, sid: &Sid, tid: &Tid) {
    use bcs_dist_store::{codec::decode_inbox_entry, dispatch::DispatchConfig};
    use bcs_store_api::stream::{StreamEntry, StreamStorePlugin};
    use std::{num::NonZeroU32, ops::Bound};

    async fn rows(fixture: &Fixture, key: String) -> Vec<StreamEntry> {
        fixture.model.range(&key, Bound::Unbounded, Bound::Unbounded, NonZeroU32::new(32).unwrap(), false)
            .await.unwrap().entries
    }

    let trace = Some("trace-first".to_owned());
    let forwarded = HopMetadata::new(1010, trace.clone());
    let inputs = rows(fixture, fixture.layout.inbox(sid).unwrap()).await;
    let start = decode_inbox_entry(sid, &inputs[0].fields).unwrap();
    assert_eq!(start.hop, HopMetadata::new(1000, trace));
    let did = Did(format!("{}.agent.1", tid.0));
    let spec = fixture.dispatch.get(&did).await.unwrap().unwrap().view.spec;
    assert_eq!(spec.hop, forwarded);
    let partition = DispatchConfig::default().command_streams.partition_of(&did);
    let commands = rows(fixture, fixture.layout.command(&spec.pool, partition).unwrap()).await;
    assert_eq!(bcs_dist_store::codec::decode_hop(&commands[0].fields).unwrap(), forwarded);
    assert!(inputs.len() > 2);
    for row in &inputs[1..] {
        let callback = decode_inbox_entry(sid, &row.fields).unwrap();
        assert!(matches!(callback.body, InputBody::Agent { .. }));
        assert_eq!(callback.hop, forwarded);
    }
    let outputs = rows(fixture, fixture.layout.ev(sid).unwrap()).await;
    let events: Vec<OutputEvent> = outputs.iter()
        .map(|row| serde_json::from_slice(&row.fields["event"]).unwrap()).collect();
    assert!(matches!(events.last().unwrap().body, OutputBody::Terminal { .. }));
    assert!(events.iter().all(|event| event.hop == forwarded));
}

async fn setup() -> (Fixture, Router, Tid) {
    let f = Fixture::with_shards(Arc::new(RunnerRegistry::new(DirectA2aRunner)), 64, 128, 256, vec![ShardId(0)]).await;
    let app = gateway(&f, Arc::new(Directory(AtomicBool::new(true))));
    let receipt = send(&app, "output", None, None).await;
    let tid = Tid(receipt["result"]["task"]["id"].as_str().unwrap().into());
    f.warm().await;
    wait_for(&app, &f, &tid.0, "TASK_STATE_WORKING").await;
    (f, app, tid)
}

async fn report(f: &Fixture, tid: &Tid, seq: u64, kind: AgentEventKind, value: Value) {
    report_from(f, tid, HolderEpoch(1), seq, kind, value).await;
}

pub(super) async fn report_from(f: &Fixture, tid: &Tid, holder_epoch: HolderEpoch, seq: u64, kind: AgentEventKind, value: Value) {
    let dispatch = f.dispatch.get(&Did(format!("{}.agent.1", tid.0))).await.unwrap().unwrap();
    let mut report = DistConnectorRules.report(&dispatch.view,
        &mut ReportCursor { enqueued_at_ms: 3000, holder_epoch, last_seq: InputSeq(seq - 1) },
        kind, None, Payload::Inline(value));
    let payload = match &mut report {
        Report::Stream(input) => &mut input.event.payload,
        Report::Key(input) => {
            let InputBody::Agent { event } = &mut input.input.body else { panic!() };
            &mut event.payload
        }
    };
    let Payload::Inline(value) = payload else { panic!() };
    let bytes = serde_json::to_vec(value).unwrap();
    if bytes.len() > 65_536 {
        let reference = bcs_dist_encoding::blob_reference(&format!("review/{}/{seq}", tid.0), &bytes);
        f.archive.put_immutable(reference.clone(), bytes).await.unwrap();
        *payload = Payload::Ref(reference);
    }
    match report {
        Report::Key(input) => { f.inbox.admit_connector(input).await.unwrap(); }
        Report::Stream(input) => { f.inbox.append_stream(input).await.unwrap(); }
    }
}

async fn terminal(f: &Fixture, app: &Router, tid: &Tid) -> Value {
    let mut last = Value::Null;
    for _ in 0..3000 {
        f.step().await.unwrap();
        let result = rpc(app, "GetTask", json!({"id":tid.0})).await;
        let state = result["result"]["status"]["state"].as_str().unwrap();
        if ["TASK_STATE_COMPLETED", "TASK_STATE_FAILED"].contains(&state) { return result["result"].clone(); }
        last = result;
        tokio::time::sleep(Duration::from_millis(5)).await;
    }
    panic!("task did not finish: {last}");
}

#[tokio::test(start_paused = true)]
async fn working_snapshot_clears_waiting_state_in_get_task_and_follow() {
    for auth in [false, true] {
        let (f, app, tid) = setup().await;
        let kind = if auth { AgentEventKind::AuthRequired { interaction: InteractionId("q".into()) } }
            else { AgentEventKind::InputRequired { interaction: InteractionId("q".into()) } };
        report(&f, &tid, 1, kind, json!({"state":if auth {"auth_required"} else {"input_required"},
            "message":{"parts":[{"text":"Confirm"}]}})).await;
        let waiting = if auth { "TASK_STATE_AUTH_REQUIRED" } else { "TASK_STATE_INPUT_REQUIRED" };
        let task = wait_for(&app, &f, &tid.0, waiting).await;
        let sid = task["contextId"].as_str().unwrap();
        let scope = TaskScope { tenant: TenantId("t".into()), principal: PrincipalId("bot:caller".into()) };
        let reader = WorkerOutputReader::new(f.feed.clone(), f.archive.clone(), Arc::new(bcs_dist_a2a_output::A2aOutputAdapter));
        let Some(RestoredTask::Live { cursor, .. }) = reader.restore(&scope, &tid).await.unwrap() else { panic!() };
        report(&f, &tid, 2, AgentEventKind::Snapshot,
            json!({"task":{"status":{"state":"TASK_STATE_WORKING"},"artifacts":[]}})).await;
        let working = wait_for(&app, &f, &tid.0, "TASK_STATE_WORKING").await;
        assert!(working["status"].get("message").is_none());
        let Some(RestoredTask::Live { view, .. }) = reader.restore(&scope, &tid).await.unwrap() else { panic!() };
        assert!(view.content.interactions.is_empty());
        let mut follow = reader.follow(scope, cursor);
        tokio::time::timeout(Duration::from_secs(5), async {
            loop {
                let item = follow.next().await.unwrap().unwrap();
                let FormattedFollowItem::Events { events, .. } = item else { panic!("unexpected gap") };
                if events.iter().any(|event| matches!(&event.body,
                    FormattedOutputBody::Status { status: TaskStatus::Working, interactions } if interactions.is_empty())) { break; }
            }
        }).await.unwrap();
        let stale = send(&app, "late reply", Some(sid), Some(&tid.0)).await;
        assert!(stale.get("error").is_some(), "stale interaction was accepted: {stale}");
    }
}

#[tokio::test(start_paused = true)]
async fn snapshot_only_output_closes_but_a_snapshot_cannot_hide_a_missing_last_chunk() {
    for explicit_delta in [false, true] {
        let (fixture, app, tid) = setup().await;
        let artifact = json!({"artifactId":"answer","parts":[{"text":"你好"}]});
        let mut seq = 1;
        if explicit_delta {
            report(&fixture, &tid, seq, AgentEventKind::Delta,
                json!({"artifact":artifact, "append":false, "last_chunk":false})).await;
            seq += 1;
        }
        report(&fixture, &tid, seq, AgentEventKind::Snapshot,
            json!({"task":{"artifacts":[artifact]}})).await;
        report(&fixture, &tid, seq + 1, AgentEventKind::Final, json!({"state":"completed"})).await;
        let task = terminal(&fixture, &app, &tid).await;
        let expected = if explicit_delta { "TASK_STATE_FAILED" } else { "TASK_STATE_COMPLETED" };
        assert_eq!(task["status"]["state"], expected);
        assert_eq!(task["artifacts"][0]["parts"], artifact["parts"]);
        let requests = fixture.publisher.append_requests.lock().unwrap();
        let completed = requests.iter().flat_map(|request| &request.events).filter(|event| {
            matches!(event.body, OutputBody::Artifact { completion: ArtifactCompletion::Completed, .. })
        }).count();
        assert_eq!(completed, usize::from(!explicit_delta));
    }
}

#[tokio::test(start_paused = true)]
async fn reattachment_confirms_a_completed_artifact_without_republishing_it() {
    for (epoch, seq, snapshot) in [(HolderEpoch(2), 1, true), (HolderEpoch(1), 3, true), (HolderEpoch(2), 1, false)] {
        let (fixture, app, tid) = setup().await;
        let artifact = json!({"artifactId":"answer","parts":[{"text":"你好"}]});
        for (index, text) in ["你", "好"].iter().enumerate() {
            report(&fixture, &tid, index as u64 + 1, AgentEventKind::Delta, json!({
                "artifact":{"artifactId":"answer","parts":[{"text":text}]},
                "append":index == 1,"last_chunk":index == 1
            })).await;
        }
        if snapshot {
            report_from(&fixture, &tid, epoch, seq, AgentEventKind::Snapshot,
                json!({"task":{"status":{"state":"TASK_STATE_WORKING"},"artifacts":[artifact]}})).await;
        }
        let replay = seq + u64::from(snapshot);
        report_from(&fixture, &tid, epoch, replay, AgentEventKind::Delta,
            json!({"artifact":artifact,"append":false,"last_chunk":true})).await;
        report_from(&fixture, &tid, epoch, replay + 1, AgentEventKind::Final, json!({"state":"completed"})).await;
        let task = terminal(&fixture, &app, &tid).await;
        assert_eq!(task["status"]["state"], "TASK_STATE_COMPLETED", "{task}");
        assert_eq!(task["artifacts"][0]["parts"], artifact["parts"]);
        let requests = fixture.publisher.append_requests.lock().unwrap();
        assert_eq!(requests.iter().flat_map(|request| &request.events).filter(|event| {
            matches!(event.body, OutputBody::Artifact { .. })
        }).count(), 2);
    }
}

#[tokio::test(start_paused = true)]
async fn reattachment_cannot_change_a_completed_artifact() {
    for parts in [json!([{"text":"changed"}]), json!([{"text":"hello","metadata":{"lang":"en"}}])] {
        let (fixture, app, tid) = setup().await;
        report(&fixture, &tid, 1, AgentEventKind::Delta, json!({
            "artifact":{"artifactId":"a","parts":[{"text":"hello"}]},"append":false,"last_chunk":true
        })).await;
        report_from(&fixture, &tid, HolderEpoch(2), 1, AgentEventKind::Delta, json!({
            "artifact":{"artifactId":"a","parts":parts},"append":false,"last_chunk":true
        })).await;
        report_from(&fixture, &tid, HolderEpoch(2), 2, AgentEventKind::Final, json!({"state":"completed"})).await;
        let task = terminal(&fixture, &app, &tid).await;
        assert_eq!(task["status"]["state"], "TASK_STATE_FAILED");
        assert_eq!(task["artifacts"][0]["parts"], json!([{"text":"hello"}]));
    }
}

#[tokio::test(start_paused = true)]
async fn independent_artifacts_normalize_first_append_and_keep_final_confirmation_idempotent() {
    let (fixture, app, tid) = setup().await;
    for (index, (id, part, append, last)) in [
        ("text", json!({"text":"你"}), true, false),
        ("file", json!({"data":{"value":42}}), true, true),
        ("text", json!({"text":"好"}), true, true),
    ].into_iter().enumerate() {
        report(&fixture, &tid, index as u64 + 1, AgentEventKind::Delta,
            json!({"artifact":{"artifactId":id,"parts":[part]},"append":append,"last_chunk":last})).await;
    }
    let artifacts = json!([{"artifactId":"text","parts":[{"text":"你好"}]},
        {"artifactId":"file","parts":[{"data":{"value":42}}]}]);
    report(&fixture, &tid, 4, AgentEventKind::Snapshot, json!({"task":{"artifacts":artifacts}})).await;
    report(&fixture, &tid, 5, AgentEventKind::Final, json!({"state":"completed","artifacts":artifacts})).await;
    let task = terminal(&fixture, &app, &tid).await;
    assert_eq!(task["status"]["state"], "TASK_STATE_COMPLETED");
    assert_eq!(task["artifacts"][0]["parts"], artifacts[0]["parts"]);
    assert_eq!(task["artifacts"][1]["parts"], artifacts[1]["parts"]);
    let requests = fixture.publisher.append_requests.lock().unwrap();
    let emitted: Vec<_> = requests.iter().flat_map(|request| &request.events).filter_map(|event| {
        let OutputBody::Artifact { update, completion, .. } = &event.body else { return None };
        Some((update, *completion))
    }).collect();
    assert!(matches!(emitted.as_slice(), [
        (ArtifactUpdate::Upsert { .. }, ArtifactCompletion::InProgress),
        (ArtifactUpdate::UpsertParts { .. }, ArtifactCompletion::Completed),
        (ArtifactUpdate::AppendText { .. }, ArtifactCompletion::Completed),
    ]));
}

#[tokio::test(start_paused = true)]
async fn mixed_output_survives_blob_storage_follow_and_final_restore() {
    let (f, app, tid) = setup().await;
    let scope = TaskScope { tenant: TenantId("t".into()), principal: PrincipalId("bot:caller".into()) };
    let reader = WorkerOutputReader::new(f.feed.clone(), f.archive.clone(), Arc::new(bcs_dist_a2a_output::A2aOutputAdapter));
    let Some(RestoredTask::Live { cursor, .. }) = reader.restore(&scope, &tid).await.unwrap() else { panic!() };
    let parts = vec![json!({"text":"before"}), json!({"data":{"large":"x".repeat(70_000)}}),
        json!({"url":"https://example.com/report.pdf", "mediaType":"application/pdf", "metadata":{"label":"report"}}),
        json!({"text":"after"})];
    for (index, part) in parts.iter().enumerate() {
        report(&f, &tid, index as u64 + 1, AgentEventKind::Delta,
            json!({"artifact":{"artifactId":"answer", "parts":[part]},"append":index != 0,"last_chunk":index + 1 == parts.len()})).await;
    }
    report(&f, &tid, 5, AgentEventKind::Final, json!({"state":"completed","message":{"parts":[{"text":"Done"}]}})).await;
    let final_task = terminal(&f, &app, &tid).await;
    assert_eq!(final_task["status"]["state"], "TASK_STATE_COMPLETED");
    assert_eq!(final_task["artifacts"][0]["parts"], json!(parts));
    let mut follow = reader.follow(scope, cursor);
    let mut observed = vec![];
    while observed.len() < parts.len() {
        let item = tokio::time::timeout(Duration::from_secs(5), follow.next()).await.unwrap().unwrap().unwrap();
        let FormattedFollowItem::Events { events, .. } = item else { panic!("unexpected gap") };
        for event in events {
            if let FormattedOutputBody::Artifact { content } = event.body {
                assert_eq!(content["last_chunk"], observed.len() + 1 == parts.len());
                assert_eq!(content["append"], !observed.is_empty());
                observed.extend(content["artifact"]["parts"].as_array().unwrap().iter().cloned());
            }
        }
    }
    assert_eq!(observed, parts);
}

#[tokio::test(start_paused = true)]
async fn direct_a2a_stream_completes_at_and_above_the_legacy_step_limit() {
    for count in [100, 120] {
        let (f, app, tid) = setup().await;
        let request = Request::post("/a2a/agents/analyst")
            .header("content-type", "application/json")
            .body(Body::from(json!({
                "jsonrpc":"2.0", "id":"stream", "method":"SubscribeToTask", "params":{"id":tid.0},
            }).to_string()))
            .unwrap();
        let response = app.clone().oneshot(request).await.unwrap();
        assert_eq!(response.headers()["content-type"], "text/event-stream");

        report(&f, &tid, 1, AgentEventKind::Snapshot,
            json!({"task":{"status":{"state":"TASK_STATE_WORKING"},"artifacts":[]}})).await;
        let expected: Vec<_> = (0..count).map(|index| format!("delta-{index:010}")).collect();
        for (index, text) in expected.iter().enumerate() {
            report(&f, &tid, index as u64 + 2, AgentEventKind::Delta,
                json!({"artifact":{"artifactId":"answer","parts":[{"text":text}]},"append":index != 0,"last_chunk":index+1==count})).await;
        }
        // No final artifact replacement: a missed Delta cannot be hidden by Final.
        report(&f, &tid, count as u64 + 2, AgentEventKind::Final, json!({"state":"completed"})).await;

        let (task, body) = tokio::join!(
            terminal(&f, &app, &tid),
            tokio::time::timeout(Duration::from_secs(15), axum::body::to_bytes(response.into_body(), 1 << 20)),
        );
        assert_eq!(task["status"]["state"], "TASK_STATE_COMPLETED", "{count} Deltas");
        let full_text = expected.concat();
        assert_eq!(full_text.len(), count * 16);
        assert_eq!(task["artifacts"][0]["parts"], json!([{"text":full_text}]));
        let frames: Vec<Value> = std::str::from_utf8(&body.unwrap().unwrap()).unwrap().lines()
            .filter_map(|line| line.strip_prefix("data: "))
            .map(|line| serde_json::from_str(line).unwrap())
            .collect();
        assert_eq!(frames.last().unwrap()["result"]["statusUpdate"]["status"]["state"], "TASK_STATE_COMPLETED");
        let streamed: Vec<_> = frames.iter()
            .filter_map(|frame| frame["result"]["artifactUpdate"]["artifact"]["parts"].as_array())
            .flatten().map(|part| part["text"].as_str().unwrap()).collect();
        assert_eq!(streamed, expected);
        for (index, update) in frames.iter().filter_map(|frame| frame["result"].get("artifactUpdate")).enumerate() {
            assert_eq!(update["lastChunk"], index + 1 == count);
            assert_eq!(update["append"], index != 0);
        }
        let dispatch = f.dispatch.get(&Did(format!("{}.agent.1", tid.0))).await.unwrap().unwrap();
        assert!(dispatch.view.control.cancel.is_none(), "successful streaming must not request cancel");
    }
}

#[tokio::test(start_paused = true)]
async fn final_artifact_action_limit_counts_the_finish_action() {
    for (count, expected) in [(31, "TASK_STATE_COMPLETED"), (32, "TASK_STATE_FAILED")] {
        let (f, app, tid) = setup().await;
        let artifacts: Vec<_> = (0..count).map(|i| json!({"artifactId":i.to_string(),"parts":[{"text":"result"}]})).collect();
        report(&f, &tid, 1, AgentEventKind::Final, json!({"state":"completed", "artifacts":artifacts})).await;
        let result = terminal(&f, &app, &tid).await;
        assert_eq!(result["status"]["state"], expected);
        assert!(f.dispatch.get(&Did(format!("{}.agent.1", tid.0))).await.unwrap().unwrap().view.control.cancel.is_none(),
            "a terminal dispatch must not receive an extra cancel on quota failure");
        assert_eq!(result["artifacts"].as_array().map_or(0, Vec::len), if count == 31 {31} else {0});
    }
}

#[tokio::test(start_paused = true)]
async fn reattached_tool_records_do_not_reopen_or_republish_the_call() {
    for observed_start in [false, true] {
        let (fixture, app, tid) = setup().await;
        let start = json!({"tool":{"toolCallId":"lookup","name":"search","phase":"start","args":{"key":"x"}}});
        let result = json!({"tool":{"toolCallId":"lookup","name":"search","phase":"result",
            "isError":false,"result":{"content":[{"type":"text","text":"found"}]}}});
        for epoch in [HolderEpoch(1), HolderEpoch(2)] {
            if observed_start {
                report_from(&fixture, &tid, epoch, 1, AgentEventKind::Tool, start.clone()).await;
            }
            report_from(&fixture, &tid, epoch, 1 + u64::from(observed_start), AgentEventKind::Tool, result.clone()).await;
        }
        report_from(&fixture, &tid, HolderEpoch(2), 2 + u64::from(observed_start),
            AgentEventKind::Final, json!({"state":"completed"})).await;
        let task = terminal(&fixture, &app, &tid).await;
        assert_eq!(task["status"]["state"], "TASK_STATE_COMPLETED", "{task}");
        assert_eq!(task["artifacts"][0]["parts"][0]["data"], result["tool"]);
        let requests = fixture.publisher.append_requests.lock().unwrap();
        let updates = requests.iter().flat_map(|request| &request.events).filter(|event| {
            matches!(event.body, OutputBody::Artifact { class: OutputClass::Tool, .. })
        }).count();
        assert_eq!(updates, 1 + usize::from(observed_start));
    }
}

#[tokio::test(start_paused = true)]
async fn tool_and_answer_survive_worker_publication_and_final_restore() {
    let (f, app, tid) = setup().await;
    let tool = json!({"toolCallId":"search", "phase":"result"});
    report(&f, &tid, 1, AgentEventKind::Delta, json!({"artifact":{"artifactId":"answer","parts":[{"text":"keep"}]},"append":false,"last_chunk":true})).await;
    report(&f, &tid, 2, AgentEventKind::Tool, json!({"tool":{"toolCallId":"search", "phase":"start"}})).await;
    report(&f, &tid, 3, AgentEventKind::Tool, json!({"tool":tool})).await;
    report(&f, &tid, 4, AgentEventKind::Final, json!({"state":"completed"})).await;
    let result = terminal(&f, &app, &tid).await;
    assert_eq!(result["status"]["state"], "TASK_STATE_COMPLETED");
    assert_eq!(result["artifacts"].as_array().unwrap().len(), 2);
    assert_eq!(result["artifacts"][0]["parts"][0]["text"], "keep");
    assert_eq!(result["artifacts"][1]["parts"][0]["data"], tool);
    assert_eq!(result["artifacts"][1]["metadata"]["class"], "tool");
}
