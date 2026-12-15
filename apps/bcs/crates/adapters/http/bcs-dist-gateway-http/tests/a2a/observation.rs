use super::*;
use bcs_dist_gateway_http::{GatewayEvent, GatewayMethod, GatewayObserver, GatewayOperation};
use std::sync::Mutex;

fn stable_error(mut response: Value) -> Value {
    response["error"]["data"][0]["metadata"].as_object_mut().unwrap().remove("timestamp");
    response
}

#[tokio::test]
async fn retains_error_class_and_rpc_status_without_logging_arbitrary_methods() {
    let app = app_over(Arc::new(Failing(GatewayError::NotFound)));
    let seen = Arc::new(Mutex::new(Vec::new()));
    let events = seen.clone();
    let observer = GatewayObserver::new(move |event| {
        let label = match event {
            GatewayEvent::Method(GatewayMethod::GetTask) => "get",
            GatewayEvent::Method(GatewayMethod::Other) => "other",
            GatewayEvent::ServiceStarted(GatewayOperation::Get) => "started",
            GatewayEvent::ServiceEnded(GatewayOperation::Get) => "ended",
            GatewayEvent::ServiceError(GatewayError::NotFound) => "missing",
            GatewayEvent::RpcError(-32001) => "rpc-missing",
            GatewayEvent::RpcError(-32601) => "unknown-method",
            GatewayEvent::RpcSuccess => "success",
            _ => return,
        };
        events.lock().unwrap().push(label);
    });
    let observed = app.clone().layer(Extension(observer));
    let params = json!({"id":"s0001.a.b"});
    for method in ["GetTask", "any-unregistered-method"] {
        let plain = json_of(&app, rpc(method, params.clone())).await;
        let reply = json_of(&observed, rpc(method, params.clone())).await;
        assert_eq!(stable_error(reply), stable_error(plain));
    }
    assert_eq!(*seen.lock().unwrap(), [
        "get", "started", "ended", "missing", "rpc-missing", "other", "unknown-method",
    ]);
}

#[tokio::test]
async fn optional_callback_failure_preserves_the_reply() {
    let app = app_over(Arc::new(Failing(GatewayError::AccessDenied)));
    let params = json!({"id":"s0001.a.b"});
    let plain = json_of(&app, rpc("GetTask", params.clone())).await;
    let observed = app.layer(Extension(GatewayObserver::new(|_| panic!("observer failed"))));
    let reply = json_of(&observed, rpc("GetTask", params)).await;
    assert_eq!(stable_error(reply), stable_error(plain));
}

#[tokio::test]
async fn observes_frames_only_as_the_body_is_read() {
    let ports = ports();
    let app = app(&ports);
    let sent = json_of(&app, send("msg-1", "hello", None, None, true)).await;
    let tid = sent["result"]["task"]["id"].as_str().unwrap();
    let frames = Arc::new(Mutex::new(Vec::new()));
    let observed = frames.clone();
    let observer = GatewayObserver::new(move |event| {
        if let GatewayEvent::Frame { content } = event {
            observed.lock().unwrap().push(content);
        }
    });
    let request = rpc("SendStreamingMessage", json!({ "message": user_message("msg-1", "hello", None, None) }));
    let response = app.layer(Extension(observer)).oneshot(request).await.unwrap();
    assert!(frames.lock().unwrap().is_empty());
    let mut stream = response.into_body().into_data_stream();
    stream.next().await.unwrap().unwrap();
    assert_eq!(*frames.lock().unwrap(), [false]);
    ports.worker.append(&status_event(tid, eid(1, 1), TaskStatus::Working)).await;
    let mut thought = artifact_event(tid, eid(2, 1), "thinking");
    if let OutputBody::Artifact { class, .. } = &mut thought.body {
        *class = OutputClass::Thinking;
    }
    ports.worker.append(&thought).await;
    ports.worker.append(&artifact_event(tid, eid(3, 1), "answer")).await;
    for _ in 0..3 {
        tokio::time::timeout(Duration::from_secs(2), stream.next()).await.unwrap().unwrap().unwrap();
    }
    assert_eq!(*frames.lock().unwrap(), [false, false, false, true]);
}
