//! Request-level metadata: a gateway host stores it in the inline payload
//! under `requestMetadata`, and the client sends it as `params.metadata`.
use super::*;

fn business() -> Value {
    json!({
        "orderId": "order-7781",
        "attempt": 3,
        "urgent": true,
        "note": null,
        "route": {"region": "north", "stops": ["a", {"dock": 4}]},
        "https://example.com/ext/v1": {"tier": "gold"}
    })
}

fn request_with(id: &str, extra: Value) -> StableSendRequest {
    let mut payload = json!({"parts": [{"text": "compare the quarters"}]});
    for (key, value) in extra.as_object().unwrap() {
        payload[key.as_str()] = value.clone();
    }
    StableSendRequest { request_id: RequestId(id.into()), context_id: None, payload: Payload::Inline(payload) }
}

fn unary_client(agent: &Arc<Agent>) -> A2aDistAgentClient {
    let resolver = Arc::new(Unary { url: "http://127.0.0.1:9000/rpc".into(), bearer: Mutex::new(None) });
    A2aDistAgentClient::new(resolver, Arc::new(ScriptedPeer::new(agent.clone(), OutboundUrlGuard::new(false, true))))
}

fn direct_answer() -> Answer {
    Answer::Sse(vec![json!({"message": agent_message("42")})])
}

#[tokio::test]
async fn business_fields_reach_the_agent_unchanged_on_a_streaming_start_and_its_resend() {
    let (client, agent) = fixture().await;
    for index in 0..2 {
        agent.on("SendStreamingMessage", direct_answer());
        let send = request_with("s0042.d1:start", json!({"requestMetadata": business()}));
        assert_eq!(name(&client.start(&target(), send).await), "completed");
        let sent = agent.call(index);
        assert_eq!(sent["method"], "SendStreamingMessage");
        assert_eq!(sent["params"]["metadata"], business());
        assert_eq!(sent["params"]["message"]["messageId"], "s0042.d1:start");
        assert!(sent["params"]["message"].get("metadata").is_none());
        assert!(sent["params"]["message"].get("requestMetadata").is_none());
        assert!(sent["params"].get("requestMetadata").is_none());
    }
}

#[tokio::test]
async fn a_unary_start_and_its_resend_carry_the_same_request_metadata() {
    let agent = Arc::new(Agent::default());
    let client = unary_client(&agent);
    for index in 0..2 {
        agent.on("SendMessage", Answer::Result(json!({"task": task("TASK_STATE_WORKING")})));
        let send = request_with("s0042.d1:start", json!({"requestMetadata": business()}));
        assert_eq!(name(&client.start(&target(), send).await), "accepted");
        let sent = agent.call(index);
        assert_eq!(sent["method"], "SendMessage");
        assert_eq!(sent["params"]["metadata"], business());
        assert_eq!(sent["params"]["configuration"], json!({"returnImmediately": true}));
    }
}

#[tokio::test]
async fn a_reply_and_its_resend_carry_their_own_request_metadata() {
    let reply = json!({"requestMetadata": {"step": "confirm", "detail": {"seq": 2}}});
    let (client, agent) = fixture().await;
    let unary_agent = Arc::new(Agent::default());
    let unary = unary_client(&unary_agent);
    for index in 0..2 {
        agent.on("SendStreamingMessage", Answer::Sse(vec![status("TASK_STATE_COMPLETED", None)]));
        let outcome = client.send_input(&target(), &remote(), request_with("s0042.d1:in:1", reply.clone())).await;
        assert_eq!(name(&outcome), "accepted");
        unary_agent.on("SendMessage", Answer::Result(json!({"message": agent_message("42")})));
        let outcome = unary.send_input(&target(), &remote(), request_with("s0042.d1:in:1", reply.clone())).await;
        assert_eq!(name(&outcome), "completed");
        for sent in [agent.call(index), unary_agent.call(index)] {
            assert_eq!(sent["params"]["metadata"], reply["requestMetadata"]);
            assert_eq!(sent["params"]["message"]["taskId"], "rt-1");
            assert_eq!(sent["params"]["message"]["messageId"], "s0042.d1:in:1");
        }
    }
}

#[tokio::test]
async fn absent_or_empty_request_metadata_leaves_the_request_as_before() {
    let (client, agent) = fixture().await;
    let unary_agent = Arc::new(Agent::default());
    let unary = unary_client(&unary_agent);
    let cases = [json!({}), json!({"requestMetadata": {}})];
    for (index, extra) in cases.into_iter().enumerate() {
        agent.on("SendStreamingMessage", direct_answer());
        assert_eq!(name(&client.start(&target(), request_with("r", extra.clone())).await), "completed");
        assert_eq!(agent.call(index)["params"], json!({
            "message": {"messageId": "r", "role": "ROLE_USER", "parts": [{"text": "compare the quarters"}]},
            "configuration": {}
        }));
        unary_agent.on("SendMessage", Answer::Result(json!({"message": agent_message("42")})));
        assert_eq!(name(&unary.send_input(&target(), &remote(), request_with("r", extra)).await), "completed");
        assert!(unary_agent.call(index)["params"].get("metadata").is_none());
    }
    // A plain text payload has no place for it.
    let mut text = request("r");
    text.payload = Payload::Inline(json!("hello"));
    agent.on("SendStreamingMessage", direct_answer());
    assert_eq!(name(&client.start(&target(), text).await), "completed");
    assert!(agent.call(2)["params"].get("metadata").is_none());
}

#[tokio::test]
async fn request_and_message_metadata_stay_apart() {
    let (client, agent) = fixture().await;
    let extra = json!({
        "metadata": {"tags": ["test"], "private": {"key": "internal"}},
        "requestMetadata": {"tags": ["request-level"], "orderId": "order-7781"}
    });
    agent.on("SendStreamingMessage", direct_answer());
    assert_eq!(name(&client.start(&target(), request_with("default", extra.clone())).await), "completed");
    let sent = agent.call(0);
    assert_eq!(sent["params"]["metadata"], extra["requestMetadata"]);
    assert!(sent["params"]["message"].get("metadata").is_none(), "message metadata is still omitted by default");

    let client = client.with_message_tag_forwarding();
    agent.on("SendStreamingMessage", direct_answer());
    assert_eq!(name(&client.start(&target(), request_with("tagged", extra.clone())).await), "completed");
    let sent = agent.call(1);
    assert_eq!(sent["params"]["metadata"], extra["requestMetadata"]);
    assert_eq!(sent["params"]["message"]["metadata"], json!({"tags": ["test"]}));

    // Message metadata alone never becomes request metadata.
    agent.on("SendStreamingMessage", direct_answer());
    let only_message = json!({"metadata": extra["metadata"]});
    assert_eq!(name(&client.start(&target(), request_with("message-only", only_message)).await), "completed");
    assert!(agent.call(2)["params"].get("metadata").is_none());
}

#[tokio::test]
async fn request_metadata_that_is_not_an_object_or_has_a_reserved_key_is_rejected_without_a_call() {
    let (client, agent) = fixture().await;
    let unary_agent = Arc::new(Agent::default());
    let unary = unary_client(&unary_agent);
    let cases = [
        json!(null),
        json!("orderId=order-7781"),
        json!(7),
        json!(true),
        json!([{"orderId": "order-7781"}]),
        json!({"bcn": {"caller": "someone"}}),
        json!({"orderId": "order-7781", "bcn": true}),
        json!({"bcn_caller": "someone"}),
        json!({"orderId": "order-7781", "bcn_": 1}),
    ];
    for (index, metadata) in cases.into_iter().enumerate() {
        let extra = json!({"requestMetadata": metadata});
        let outcome = client.start(&target(), request_with("r", extra.clone())).await;
        assert_eq!(name(&outcome), "rejected:request_invalid", "start case {index}");
        let outcome = client.send_input(&target(), &remote(), request_with("r", extra.clone())).await;
        assert_eq!(name(&outcome), "rejected:request_invalid", "reply case {index}");
        let outcome = unary.start(&target(), request_with("r", extra)).await;
        assert_eq!(name(&outcome), "rejected:request_invalid", "unary case {index}");
    }
    assert_eq!(agent.count() + unary_agent.count(), 0);

    // Only the top level is reserved, and only the exact name or prefix.
    let allowed = json!({"BCN": 1, "bcnx": 2, "x_bcn_y": 3, "nested": {"bcn": 4, "bcn_caller": 5}});
    agent.on("SendStreamingMessage", direct_answer());
    let send = request_with("r", json!({"requestMetadata": allowed.clone()}));
    assert_eq!(name(&client.start(&target(), send).await), "completed");
    assert_eq!(agent.call(0)["params"]["metadata"], allowed);
}

#[tokio::test]
async fn request_metadata_is_not_logged_when_sent_or_rejected() {
    let Some(logs) = Logs::isolated() else { return };
    let (client, agent) = fixture().await;
    agent.on("SendStreamingMessage", direct_answer());
    let send = request_with("d-meta:start", json!({"requestMetadata": {"orderId": "order-7781"}}));
    assert_eq!(name(&client.start(&target(), send).await), "completed");
    let refused = request_with("d-bad:start", json!({"requestMetadata": {"bcn_caller": "someone-7781"}}));
    // The refusal is the fixed code alone: it names no key and no value.
    let outcome = client.start(&target(), refused).await;
    assert!(matches!(&outcome, SendOutcome::Rejected { code } if code == "request_invalid"), "{}", name(&outcome));

    let lines = logs.lines();
    assert_eq!(lines.len(), 3, "two lines for the send, one for the refusal");
    assert!(lines[2].contains("A2A send not attempted") && lines[2].contains("request_invalid"), "{}", lines[2]);
    for line in &lines {
        for (n, forbidden) in ["orderId", "order-7781", "bcn_caller", "someone-7781", "requestMetadata", "metadata"].iter().enumerate() {
            assert!(!line.contains(forbidden), "forbidden text #{n} in a log line");
        }
    }
    assert_safe(&lines);
}
