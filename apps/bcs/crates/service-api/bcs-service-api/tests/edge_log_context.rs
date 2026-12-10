use bcs_service_api::types::edge_log::*;

fn context(id: &str, subject: EdgeLogSubject) -> EdgeLogContext {
    EdgeLogContext { request_id: Some(id.into()), trace_id: Some(format!("trace-{id}")), subject: Some(subject) }
}

#[tokio::test]
async fn concurrent_requests_are_isolated_and_background_has_no_fabricated_identity() {
    let mut tasks = Vec::new();
    let barrier = std::sync::Arc::new(tokio::sync::Barrier::new(12));
    for n in 0..12 {
        let barrier = barrier.clone();
        tasks.push(tokio::spawn(async move {
            let expected = context(&format!("request-{n}"), EdgeLogSubject::Bot(format!("bot-{n}")));
            with_edge_log_context(expected.clone(), async {
                barrier.wait().await;
                tokio::task::yield_now().await;
                assert_eq!(current_edge_log_context(), expected);
                assert_eq!(current_edge_log_context().provider_id(), "missing");
                let background = tokio::spawn(async { current_edge_log_context() }).await.expect("join");
                assert_eq!(background, EdgeLogContext::default());
            }).await;
            assert_eq!(current_edge_log_context(), EdgeLogContext::default());
        }));
    }
    for task in tasks { task.await.expect("join"); }
    let absent = current_edge_log_context();
    assert_eq!(absent.request_id(), "missing");
    assert_eq!(absent.trace_id, None);
    assert_eq!(absent.actor_id(), "missing");
    assert_eq!(absent.caller_type(), "missing");
}

#[tokio::test]
async fn nested_failure_and_cancellation_restore_outer_context() {
    let outer = context("outer", EdgeLogSubject::User("user-1".into()));
    with_edge_log_context(outer.clone(), async {
        assert_eq!(current_edge_log_context().actor_id(), "human_user-1");
        let result: Result<(), ()> = with_edge_log_context(EdgeLogContext::default(), async {
            assert_eq!(current_edge_log_context().caller_type(), "missing");
            Err(())
        }).await;
        assert!(result.is_err());
        assert_eq!(current_edge_log_context(), outer);
        let pending = with_edge_log_context(context("cancelled", EdgeLogSubject::Provider("P".into())), async {
            assert_eq!(current_edge_log_context().provider_id(), "P");
            assert_eq!(current_edge_log_context().trace_id.as_deref(), Some("trace-cancelled"));
            std::future::pending::<()>().await;
        });
        let mut pending = Box::pin(pending);
        tokio::select! { biased; _ = &mut pending => panic!("unexpected completion"), _ = tokio::task::yield_now() => {} }
        drop(pending); // Drop the polled future, not only a Pin reference.
        assert_eq!(current_edge_log_context(), outer);
    }).await;
    assert_eq!(current_edge_log_context(), EdgeLogContext::default());
}
