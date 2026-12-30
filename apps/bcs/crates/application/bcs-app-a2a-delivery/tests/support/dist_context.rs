use super::*;

#[tokio::test]
async fn a_stateless_request_can_receive_a_direct_message_context() {
    let (client, agent) = fixture().await;
    let mut message = agent_message("42");
    message["contextId"] = json!("remote-session");
    agent.on("SendStreamingMessage", Answer::Sse(vec![json!({"message": message})]));
    let SendOutcome::Completed { context_id, result: Payload::Inline(value) } =
        client.start(&target(), request("first")).await else { panic!("expected a direct message") };
    assert!(agent.call(0)["params"]["message"].get("contextId").is_none());
    assert_eq!(context_id.as_deref(), Some("remote-session"));
    assert!(value["message"].get("contextId").is_none());
    assert_eq!(value["message"]["parts"][0]["text"], "42");
}

#[tokio::test]
async fn task_status_and_artifact_bindings_are_available_before_stream_consumption() {
    let (client, agent) = fixture().await;
    let frames = [
        json!({"task": task("TASK_STATE_WORKING")}),
        status("TASK_STATE_WORKING", None),
        json!({"artifactUpdate":{"taskId":"rt-1","contextId":"ctx-1",
            "artifact":{"artifactId":"a-1","parts":[{"text":"answer"}]}}}),
    ];
    for (n, frame) in frames.into_iter().enumerate() {
        agent.on("SendStreamingMessage", Answer::Sse(vec![frame]));
        let SendOutcome::Accepted { remote: accepted, events: Some(stream) } =
            client.start(&target(), request(&format!("first-{n}"))).await else { panic!("expected Task") };
        assert_eq!(accepted, remote());
        assert!(agent.call(n)["params"]["message"].get("contextId").is_none());
        for event in collect(stream).await {
            assert!(!payload(&event).to_string().contains("ctx-1"));
        }
    }
}

#[tokio::test]
async fn late_empty_status_and_query_surface_context_on_recovery() {
    let (client, agent) = fixture().await;
    let absent = RemoteTaskRef { context_id: None, ..remote() };
    agent.on("SubscribeToTask", Answer::Sse(vec![
        status("TASK_STATE_WORKING", None),
        status("TASK_STATE_WORKING", None),
        status("TASK_STATE_COMPLETED", None),
    ]));
    let events = collect(client.subscribe(&target(), &absent, None).await.unwrap()).await;
    assert_eq!(kinds(&events), ["progress", "progress", "final"]);
    assert_eq!(events[0].as_ref().unwrap().remote, remote());
    agent.on("GetTask", Answer::Result(task("TASK_STATE_WORKING")));
    let QueryOutcome::Found { remote: returned, snapshot: Payload::Inline(snapshot), .. } =
        client.query(&target(), RemoteQuery::ByTask(absent)).await else { panic!("expected Task") };
    assert_eq!(returned, remote());
    assert!(snapshot["task"].get("contextId").is_none());
}

#[tokio::test]
async fn cancel_and_not_cancelable_recheck_preserve_the_actual_returned_task_identity() {
    let (client, agent) = fixture().await;
    let absent = RemoteTaskRef { context_id: None, ..remote() };
    for recheck in [false, true] {
        let mut replies = Vec::new();
        for (id, context) in [("rt-1", "ctx-1"), ("rt-1", "different"), ("wrong", "ctx-1")] {
            let mut canceled = task("TASK_STATE_CANCELED");
            canceled["id"] = json!(id);
            canceled["contextId"] = json!(context);
            if recheck {
                agent.on("CancelTask", Answer::Rpc(-32002));
                agent.on("GetTask", Answer::Result(canceled));
            } else {
                agent.on("CancelTask", Answer::Result(canceled));
            }
            replies.push(client.cancel(&target(), &absent, RequestId("cancel".into())).await);
        }
        assert_ne!(replies[0], replies[1], "lost context from recheck={recheck}");
        assert_ne!(replies[0], replies[2], "lost Task from recheck={recheck}");
    }
}
