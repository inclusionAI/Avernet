use super::*;
use bcs_app_dist_gateway::external::ExternalSessionRouter;
use bcs_dist_gateway_http::{GatewayEvent, GatewayObserver, GatewayOperation};
use bcs_dist_store::external_session::StoreExternalSessionDirectory;
use std::sync::atomic::{AtomicUsize, Ordering};

fn direct(method: &str, params: Value) -> Request<Body> {
    let mut request = rpc(method, params);
    *request.uri_mut() = "/a2a/agents/agent-a".parse().unwrap();
    request
}

#[tokio::test]
async fn unconfigured_http_router_refuses_explicit_mode_before_admission() {
    let app = app_over(Arc::new(Failing(GatewayError::NotFound)));
    let mut message = user_message("msg", "hello", Some("s0001.local"), None);
    message["metadata"] = json!({"contextMode": "business_data"});
    for method in ["SendMessage", "SendStreamingMessage"] {
        for mode in [json!("caller_provided"), json!("unknown"), Value::Null] {
            let request = direct(method, json!({
                "message": message, "metadata": {"contextMode": mode},
            }));
            let reply = json_of(&app, request).await;
            assert_eq!(reply["id"], "r1");
            assert_eq!(error_code(&reply), -32602);
        }
        let ordinary = direct(method, json!({
            "message": message, "metadata": {"other": "value"},
        }));
        assert_eq!(error_code(&json_of(&app, ordinary).await), -32001);
    }
}

#[tokio::test]
async fn external_task_context_is_projected_once_per_response_and_never_replaces_the_cursor_sid() {
    let p = ports();
    let targets = Arc::new(Groups);
    let sessions = ExternalSessionRouter::new(
        Arc::new(StoreExternalSessionDirectory::new("main", p.model.clone()).unwrap()),
        targets.clone(), 64, 0,
    );
    let gw = DistGateway::new(Arc::new(gateway_core(&p)), targets, DistGatewayConfig::new(64)).unwrap();
    let target = SessionTarget::DirectAgent { agent: AgentId("agent-a".into()) };
    let context = "customer:外部/42";
    let binding = sessions.claim(&caller(), &target, context, "cell-a", TimestampMillis(common::NOW))
        .await.unwrap();
    let receipt = gw.submit(&caller(), SubmitInput {
        target,
        session: Some(binding.sid.clone()),
        external_session: Some(binding),
        task: None,
        message_id: RequestId("initial".into()),
        content: Payload::Inline(json!({"text": "hello"})),
    }).await.unwrap();
    let tid = receipt.tid.0;
    let reads = Arc::new(AtomicUsize::new(0));
    let count = reads.clone();
    let app = app_over(Arc::new(gw)).layer(Extension(GatewayObserver::new(move |event| {
        if matches!(event, GatewayEvent::ServiceStarted(GatewayOperation::Get)) {
            count.fetch_add(1, Ordering::Relaxed);
        }
    })));
    let mut prompt = question("q1");
    prompt.update = Some(Payload::Inline(json!({"message":{
        "messageId":"ask", "role":"ROLE_AGENT", "parts":[{"text":"Continue?"}]
    }})));
    p.worker.append(&artifact_event(&tid, eid(1, 1), "progress")).await;
    let mut status = status_event(&tid, eid(2, 1), TaskStatus::InputRequired);
    if let OutputBody::Status { detail, .. } = &mut status.body {
        *detail = prompt.clone();
    }
    p.worker.append(&status).await;
    let subscribe = direct("SubscribeToTask", json!({"id": tid}));
    let frames = read_frames(app.clone().oneshot(subscribe).await.unwrap(), 3).await;
    assert_eq!(reads.load(Ordering::Relaxed), 1);
    for (index, field) in ["task", "artifactUpdate", "statusUpdate"].into_iter().enumerate() {
        assert_eq!(frames[index].data["result"][field]["contextId"], context);
    }
    assert_eq!(frames[2].data["result"]["statusUpdate"]["status"]["message"]["contextId"], context);
    let cursor = cursor::decode(frames[1].id.as_deref().unwrap()).unwrap();
    assert_eq!(cursor.sid, receipt.sid);
    assert_eq!(cursor.tid.0, tid);

    let mut task = snapshot(&tid, TaskStatus::InputRequired, Some(eid(2, 1)), common::NOW);
    task.sid = receipt.sid;
    task.scope = TaskScope { tenant: TenantId("t-ant".into()), principal: PrincipalId("bot:pa-001".into()) };
    task.content.detail = prompt;
    p.worker.publish(&task).await;
    let get = json_of(&app, direct("GetTask", json!({"id": tid}))).await;
    assert_eq!(get["result"]["contextId"], context);
    assert_eq!(get["result"]["status"]["message"]["contextId"], context);
    let reply = json!({
        "message": user_message("reply", "yes", Some(context), Some(&tid)),
        "configuration": {"returnImmediately": true},
    });
    let sent = json_of(&app, direct("SendMessage", reply.clone())).await;
    assert_eq!(sent["result"]["task"]["contextId"], context, "{sent}");
    let response = app.clone().oneshot(direct("SendStreamingMessage", reply)).await.unwrap();
    let frames = read_frames(response, 1).await;
    assert_eq!(frames[0].data["result"]["task"]["contextId"], context);
    let canceled = json_of(&app, direct("CancelTask", json!({"id": tid}))).await;
    assert_eq!(canceled["result"]["contextId"], context, "{canceled}");
}
