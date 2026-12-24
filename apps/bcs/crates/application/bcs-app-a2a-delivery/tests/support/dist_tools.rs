use super::*;
use bcs_a2a_binding_api::tools::EXTENSION as LEGACY_TOOLS;

fn legacy_tool() -> Value {
    json!({"messageId":"old", "role":"ROLE_AGENT", "metadata":{(LEGACY_TOOLS):{"version":"1"}},
        "parts":[{"data":{"phase":"start","toolCallId":"call","name":"search","args":{}}}]})
}

#[tokio::test]
async fn legacy_tools_are_never_offered_or_exposed_as_progress_on_send_or_recovery() {
    for (extensions, expected) in [
        (vec![LEGACY_TOOLS.to_owned()], None),
        (vec![LEGACY_TOOLS.to_owned(), TOOLS_V2.to_owned()], Some(TOOLS_V2)),
    ] {
        let (client, agent) = fixture_with(extensions).await;
        let mut mixed = legacy_tool();
        mixed["extensions"] = json!([TOOLS_V2]);
        let mut task = task("TASK_STATE_COMPLETED");
        task["status"]["message"] = legacy_tool();
        task["artifacts"] = json!([{"artifactId":"a","parts":[{"text":"answer"}]}]);
        agent.on("SendStreamingMessage", Answer::Sse(vec![
            status("TASK_STATE_WORKING", Some(agent_message("progress"))),
            status("TASK_STATE_WORKING", Some(legacy_tool())),
            status("TASK_STATE_WORKING", Some(mixed)),
            status("TASK_STATE_COMPLETED", Some(legacy_tool())),
        ]));
        let SendOutcome::Accepted { events: Some(stream), .. } = client.start(&target(), request("r")).await
            else { panic!("expected task") };
        let events = collect(stream).await;
        assert_eq!(kinds(&events), ["progress", "final"]);
        assert_eq!(payload(&events[0])["statusUpdate"]["status"]["message"], agent_message("progress"));
        assert!(payload(&events[1])["statusUpdate"]["status"].get("message").is_none());

        agent.on("GetTask", Answer::Result(task.clone()));
        let QueryOutcome::Found { status: TaskStatus::Completed, snapshot: Payload::Inline(snapshot), .. }
            = client.query(&target(), RemoteQuery::ByTask(remote())).await else { panic!("expected task") };
        assert!(snapshot["task"]["status"].get("message").is_none());
        assert_eq!(snapshot["task"]["artifacts"], task["artifacts"]);
        agent.on("SubscribeToTask", Answer::Sse(vec![json!({"task":task})]));
        let replay = collect(client.subscribe(&target(), &remote(), None).await.unwrap()).await;
        assert_eq!(kinds(&replay), ["final"]);
        assert_eq!(payload(&replay[0]), snapshot);
        assert!(agent.calls.lock().unwrap().iter().all(|(_, _, header)| header.as_deref() == expected));
    }
}

#[tokio::test]
async fn a_legacy_tool_record_cannot_become_a_standalone_answer() {
    let (client, agent) = fixture().await;
    agent.on("SendStreamingMessage", Answer::Sse(vec![json!({"message":legacy_tool()})]));
    assert_eq!(name(&client.start(&target(), request("r")).await), "unknown:invalid_agent_response");
}

#[tokio::test]
async fn required_legacy_tools_fail_before_dispatch_even_if_v2_is_available() {
    struct Required;
    #[async_trait]
    impl DistAgentResolver for Required {
        async fn resolve(&self, target: &AgentId) -> Result<ResolvedAgent, String> {
            let mut agent = Fixed {
                url: "http://127.0.0.1:9000/rpc".into(),
                extensions: vec![LEGACY_TOOLS.into(), TOOLS_V2.into()],
                failures: Mutex::new(0),
            }.resolve(target).await?;
            agent.required_extensions.push(LEGACY_TOOLS.into());
            Ok(agent)
        }
    }
    let agent = Arc::new(Agent::default());
    let peer = ScriptedPeer::new(agent.clone(), OutboundUrlGuard::new(false, true));
    let client = A2aDistAgentClient::new(Arc::new(Required), Arc::new(peer));
    assert_eq!(name(&client.start(&target(), request("r")).await), "rejected:EXTENSION_SUPPORT_REQUIRED");
    assert_eq!(agent.count(), 0);
}
