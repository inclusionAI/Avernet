use super::*;
use bcs_app_dist_gateway::external::{ExternalSessionRouter, parse_context_mode};
use bcs_dist_store::external_session::StoreExternalSessionDirectory;
use serde_json::json;

#[tokio::test]
async fn reserved_deadline_survives_delayed_admission_and_expires_with_the_spec() {
    use bcs_dist_store::{budget::SharedScanBudget, inbox::{InboxProducerConfig, StoreInboxProducer}};
    use bcs_service_api::port::repo::distributed::session::SessionStorePort;
    let p = ports();
    let now = TimestampMillis(common::NOW);
    p.model.advance(Duration::from_millis(now.0 as u64));
    let directory = Arc::new(Groups::default());
    let bindings = Arc::new(StoreExternalSessionDirectory::new("main", p.model.clone()).unwrap());
    let router = ExternalSessionRouter::new(bindings, directory.clone(), 64, 3600);
    let target = SessionTarget::DirectAgent { agent: AgentId("agent".into()) };
    let user = me();
    let first = router.claim(&user, &target, "chat", "gz00a", now).await.unwrap();
    p.model.advance(Duration::from_secs(5));
    let inbox = StoreInboxProducer::new(
        Arc::new(SharedScanBudget::new(Default::default()).unwrap()),
        Arc::new(bcs_dist_projection::OutputProjectionService),
        p.model.clone(), p.model.clone(), p.model.clone(), common::layout(),
        Arc::new(common::FixedClock(now.0 + 5000)),
        InboxProducerConfig::new(BackendId("tbase".into())),
    ).unwrap();
    let gw = gateway_with(&p, Arc::new(inbox), directory)
        .with_clock(Arc::new(move || TimestampMillis(now.0 + 5000)));
    let request = |id| SubmitInput {
        target: target.clone(), external_session: Some(first.clone()), session: Some(first.sid.clone()),
        ..message(id, "test")
    };
    let (a, b) = tokio::join!(gw.submit(&user, request("a")), gw.submit(&user, request("b")));
    assert_eq!(a.unwrap().sid, b.unwrap().sid);
    let spec = p.sessions.get_spec(&first.sid).await.unwrap().unwrap();
    assert_eq!(spec.created_at, now);
    assert_eq!(spec.expires_at_ms, TimestampMillis(now.0 + 3_600_000));
    assert_eq!(spec.expires_at_ms, first.expires_at_ms);
    assert_eq!(spec.context_mode, ContextMode::CallerProvided);
    assert_eq!(spec.public_context_id(), "chat");
    p.model.advance(Duration::from_secs(3595));
    assert!(router.lookup(&user, &target, "chat").await.unwrap().is_none());
    assert!(p.sessions.get_spec(&first.sid).await.unwrap().is_none());
    let next = router.claim(&user, &target, "chat", "gz00a", spec.expires_at_ms).await.unwrap();
    assert_ne!(next.sid, first.sid);
}

#[test]
fn passthrough_is_explicit_and_requires_an_opaque_context() {
    let mode = json!("caller_provided");
    assert_eq!(parse_context_mode(None, None), Ok(ContextMode::DownstreamAssigned));
    assert_eq!(parse_context_mode(Some(&mode), Some("s0001.looks_local")), Ok(ContextMode::CallerProvided));
    for bad in [json!(null), json!("unknown"), json!(1)] {
        assert!(parse_context_mode(Some(&bad), Some("E1")).is_err());
    }
    for missing in [None, Some(""), Some("  "), Some("\n")] {
        assert!(parse_context_mode(Some(&mode), missing).is_err());
    }
}

#[tokio::test]
async fn reservation_survives_interrupted_admission_and_projects_context_for_later_tasks() {
    let p = ports();
    let directory = Arc::new(Groups::default());
    let gw = gateway_with(&p, p.inbox.clone(), directory.clone());
    let router = ExternalSessionRouter::new(
        Arc::new(StoreExternalSessionDirectory::new("main", p.model.clone()).unwrap()),
        directory.clone(), 64, 0,
    );
    let a = SessionTarget::DirectAgent { agent: AgentId("a".into()) };
    let b = SessionTarget::DirectAgent { agent: AgentId("b".into()) };
    let now = TimestampMillis(common::NOW);
    let external = "s0023.not_the_cell";
    let user = me();
    assert!(router.lookup(&user, &a, external).await.unwrap().is_none());
    let first = router.claim(&user, &a, external, "gz00a", now).await.unwrap();
    assert!(first.sid.0.contains(".gz00a_"));
    assert_ne!(router.claim(&user, &b, external, "gz00a", now).await.unwrap().sid, first.sid);
    assert_eq!(router.claim(&user, &a, external, "sh00b", now).await.unwrap(), first);
    assert_eq!(router.lookup(&caller("other"), &a, external).await, Err(GatewayError::NotFound));
    let reserved = router.lookup(&user, &a, external).await.unwrap().unwrap();
    let send = |id| SubmitInput {
        target: a.clone(), external_session: Some(reserved.clone()), session: Some(first.sid.clone()),
        ..message(id, "hello")
    };
    let initial = gw.submit(&user, send("m1")).await.unwrap();
    assert_eq!(initial.sid, first.sid);
    assert_eq!(gw.submit(&user, send("m1")).await.unwrap(), initial);
    let next = gw.submit(&user, send("m2")).await.unwrap();
    assert_ne!(next.tid, initial.tid);
    assert_eq!(next.sid, first.sid);
    assert_eq!(gw.public_context_id(&user, &a, &next.sid).await.unwrap(), external);
    assert_eq!(gw.public_context_id(&user, &b, &next.sid).await, Err(GatewayError::NotFound));
    let unmarked = SubmitInput { external_session: None, ..send("m3") };
    assert_eq!(gw.submit(&user, unmarked).await, Err(GatewayError::NotFound));
    let mut wrong = send("m4");
    wrong.external_session.as_mut().unwrap().external_context_id = "other".into();
    assert!(gw.submit(&user, wrong).await.is_err());
    // Replies recover the mode by task ID and check the public identity.
    p.worker.append(&status_event(&initial.tid.0, eid(7, 1), TaskStatus::InputRequired)).await;
    publish(&p.worker, &initial.tid, TaskStatus::InputRequired, Some(eid(7, 1)), &["question"]).await;
    let mut answer = SubmitInput {
        task: Some(initial.tid.clone()), session: Some(first.sid.clone()), target: a.clone(),
        ..message("answer", "yes")
    };
    assert!(matches!(gw.submit(&user, answer.clone()).await, Err(GatewayError::Invalid { .. })));
    answer.session = Some(Sid(external.into()));
    let receipt = gw.submit(&user, answer).await.unwrap();
    assert_eq!(receipt.tid, initial.tid);
    assert_eq!(receipt.sid, first.sid);
    directory.revoked.store(true, Ordering::SeqCst);
    assert_eq!(router.lookup(&user, &a, external).await, Err(GatewayError::AccessDenied));
}
