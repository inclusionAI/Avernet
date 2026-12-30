//! Caller context: a gateway host stores it in the inline payload under
//! `caller`, and the client sends it as `params.metadata.bcn_caller`.
use super::dist_request_metadata::{direct_answer, request_with, unary_client};
use super::*;

/// The payload key of the stored request metadata, named here only.
const STORED_METADATA: &str = "requestMetadata";

fn caller() -> Value {
    json!({"userId": "user-5512", "agentId": "agent-0931", "extra": {"scopes": ["a", 2, null]}})
}

#[tokio::test]
async fn the_caller_reaches_the_agent_unchanged_on_a_streaming_start_and_its_resend() {
    let (client, agent) = fixture().await;
    for index in 0..2 {
        agent.on("SendStreamingMessage", direct_answer());
        let send = request_with("s0042.d1:start", json!({"caller": caller()}));
        assert_eq!(name(&client.start(&target(), send).await), "completed");
        let sent = agent.call(index);
        assert_eq!(sent["method"], "SendStreamingMessage");
        assert_eq!(sent["params"]["metadata"], json!({"bcn_caller": caller()}));
        assert_eq!(sent["params"]["message"]["messageId"], "s0042.d1:start");
        assert!(sent["params"]["message"].get("metadata").is_none());
        assert!(sent["params"]["message"].get("caller").is_none());
        assert!(sent["params"].get("caller").is_none());
    }
}

#[tokio::test]
async fn a_unary_start_and_its_resend_carry_the_caller_with_the_business_fields() {
    let agent = Arc::new(Agent::default());
    let client = unary_client(&agent);
    let business = json!({"orderId": "order-7781", "route": {"stops": ["a", {"dock": 4}]}});
    for index in 0..2 {
        agent.on("SendMessage", Answer::Result(json!({"task": task("TASK_STATE_WORKING")})));
        let send = request_with("s0042.d1:start", json!({STORED_METADATA: business.clone(), "caller": caller()}));
        assert_eq!(name(&client.start(&target(), send).await), "accepted");
        let sent = agent.call(index);
        assert_eq!(sent["method"], "SendMessage");
        assert_eq!(sent["params"]["metadata"], json!({
            "orderId": "order-7781",
            "route": {"stops": ["a", {"dock": 4}]},
            "bcn_caller": caller()
        }));
        assert_eq!(sent["params"]["configuration"], json!({"returnImmediately": true}));
    }
}

#[tokio::test]
async fn a_reply_and_its_resend_carry_their_own_caller() {
    let reply = json!({STORED_METADATA: {"step": "confirm"}, "caller": {"userId": "user-5512"}});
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
            assert_eq!(sent["params"]["metadata"], json!({"step": "confirm", "bcn_caller": {"userId": "user-5512"}}));
            assert_eq!(sent["params"]["message"]["taskId"], "rt-1");
            assert_eq!(sent["params"]["message"]["messageId"], "s0042.d1:in:1");
        }
    }
}

#[tokio::test]
async fn an_absent_or_empty_caller_leaves_the_request_as_with_request_metadata_alone() {
    let (client, agent) = fixture().await;
    let unary_agent = Arc::new(Agent::default());
    let unary = unary_client(&unary_agent);
    // Without request metadata there is no `params.metadata` at all.
    agent.on("SendStreamingMessage", direct_answer());
    assert_eq!(name(&client.start(&target(), request_with("r", json!({"caller": {}}))).await), "completed");
    assert_eq!(agent.call(0)["params"], json!({
        "message": {"messageId": "r", "role": "ROLE_USER", "parts": [{"text": "compare the quarters"}]},
        "configuration": {}
    }));
    // With it, the request is the same whether `caller` is absent or empty,
    // and a `bcn_caller` key inside the request metadata still passes through.
    let stored = json!({"orderId": "order-7781", "bcn_caller": "from-request-metadata"});
    let cases = [json!({STORED_METADATA: stored.clone()}), json!({STORED_METADATA: stored.clone(), "caller": {}})];
    for (index, extra) in cases.into_iter().enumerate() {
        agent.on("SendStreamingMessage", direct_answer());
        assert_eq!(name(&client.start(&target(), request_with("r", extra.clone())).await), "completed");
        assert_eq!(agent.call(index + 1)["params"]["metadata"], stored);
        unary_agent.on("SendMessage", Answer::Result(json!({"message": agent_message("42")})));
        assert_eq!(name(&unary.send_input(&target(), &remote(), request_with("r", extra)).await), "completed");
        assert_eq!(unary_agent.call(index)["params"]["metadata"], stored);
    }
}

#[tokio::test]
async fn the_top_level_caller_replaces_a_bcn_caller_key_in_request_metadata() {
    let (client, agent) = fixture().await;
    let unary_agent = Arc::new(Agent::default());
    let unary = unary_client(&unary_agent);
    let extra = json!({
        STORED_METADATA: {"bcn_caller": {"userId": "other-user", "role": "admin"}, "orderId": "order-7781"},
        "caller": caller()
    });
    let expected = json!({"bcn_caller": caller(), "orderId": "order-7781"});
    agent.on("SendStreamingMessage", direct_answer());
    assert_eq!(name(&client.start(&target(), request_with("r", extra.clone())).await), "completed");
    assert_eq!(agent.call(0)["params"]["metadata"], expected);
    unary_agent.on("SendMessage", Answer::Result(json!({"message": agent_message("42")})));
    assert_eq!(name(&unary.send_input(&target(), &remote(), request_with("r", extra)).await), "completed");
    assert_eq!(unary_agent.call(0)["params"]["metadata"], expected);
}

#[tokio::test]
async fn the_caller_does_not_change_message_metadata() {
    let (client, agent) = fixture().await;
    let client = client.with_message_tag_forwarding();
    let extra = json!({"metadata": {"tags": ["test"], "caller": {"userId": "in-message"}}, "caller": caller()});
    agent.on("SendStreamingMessage", direct_answer());
    assert_eq!(name(&client.start(&target(), request_with("r", extra)).await), "completed");
    let sent = agent.call(0);
    assert_eq!(sent["params"]["metadata"], json!({"bcn_caller": caller()}));
    assert_eq!(sent["params"]["message"]["metadata"], json!({"tags": ["test"]}));
}

#[tokio::test]
async fn a_caller_that_is_not_an_object_is_rejected_without_a_call() {
    let (client, agent) = fixture().await;
    let unary_agent = Arc::new(Agent::default());
    let unary = unary_client(&unary_agent);
    let cases = [json!(null), json!("user-5512"), json!(7), json!(true), json!([{"userId": "user-5512"}])];
    for (index, value) in cases.into_iter().enumerate() {
        // Valid request metadata does not rescue it.
        let extra = json!({STORED_METADATA: {"orderId": "order-7781"}, "caller": value});
        let outcome = client.start(&target(), request_with("r", extra.clone())).await;
        assert_eq!(name(&outcome), "rejected:request_invalid", "start case {index}");
        let outcome = client.send_input(&target(), &remote(), request_with("r", extra.clone())).await;
        assert_eq!(name(&outcome), "rejected:request_invalid", "reply case {index}");
        let outcome = unary.start(&target(), request_with("r", extra.clone())).await;
        assert_eq!(name(&outcome), "rejected:request_invalid", "unary start case {index}");
        let outcome = unary.send_input(&target(), &remote(), request_with("r", extra)).await;
        assert_eq!(name(&outcome), "rejected:request_invalid", "unary reply case {index}");
    }
    assert_eq!(agent.count() + unary_agent.count(), 0);
}

#[tokio::test]
async fn the_caller_is_not_logged_when_sent_or_rejected() {
    let Some(logs) = Logs::isolated() else { return };
    let (client, agent) = fixture().await;
    agent.on("SendStreamingMessage", direct_answer());
    let send = request_with("d-ctx:start", json!({"caller": {"userId": "user-5512", "agentId": "peer-0931"}}));
    assert_eq!(name(&client.start(&target(), send).await), "completed");
    let refused = request_with("d-bad:start", json!({"caller": "user-5512"}));
    // The refusal is the fixed code alone: it carries no part of the value.
    let outcome = client.start(&target(), refused).await;
    assert!(matches!(&outcome, SendOutcome::Rejected { code } if code == "request_invalid"), "{}", name(&outcome));

    let lines = logs.lines();
    assert_eq!(lines.len(), 3, "two lines for the send, one for the refusal");
    assert!(lines[2].contains("A2A send not attempted") && lines[2].contains("request_invalid"), "{}", lines[2]);
    for line in &lines {
        for (n, forbidden) in ["userId", "user-5512", "agentId", "peer-0931", "caller", "metadata"].iter().enumerate() {
            assert!(!line.contains(forbidden), "forbidden text #{n} in a log line");
        }
    }
    assert_safe(&lines);
}
