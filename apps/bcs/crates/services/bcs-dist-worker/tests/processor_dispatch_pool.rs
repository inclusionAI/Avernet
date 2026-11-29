#![allow(clippy::unwrap_used, reason = "dispatch routing assertions")]
mod lifecycle_support;
mod processor_support;
mod support;
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::dispatch::DispatchControlPort;
use lifecycle_support::*;
use processor_support::Fixture;

async fn pool_of(f: &Fixture, did: &Did) -> PoolId {
    f.dispatch.get(did).await.unwrap().unwrap().view.spec.pool
}

#[tokio::test(start_paused = true)]
async fn a_dispatch_keeps_its_pool_when_a_worker_with_another_pool_takes_over() {
    let runner = Runner::new(Mode::Wait);
    let f = Fixture::new(runner.clone()).await;
    let first = f.admit_for(session(), "first").await;
    f.warm().await;
    until_status(&f, &f.processor, &first, TaskStatus::Working).await;
    drive(&f, &f.processor, 20).await;
    assert_eq!(pool_of(&f, &dispatch_id(&first)).await, PoolId("pool".into()));

    // The Worker restarts with a different dispatch pool configuration.
    f.model.advance(std::time::Duration::from_secs(10));
    let (runtime, replacement) = f.replacement_in_pool(runner.clone(), PoolId("pool-2".into())).await;
    // Another session on the same shard (the shard is the sid's `s<digits>` prefix).
    let mut other = session();
    other.sid = Sid("s0001.other".into());
    let second = f.admit_for(other, "second").await;
    for _ in 0..200 {
        tokio::time::sleep(std::time::Duration::from_millis(50)).await;
        runtime.tick().await.unwrap();
        replacement.tick().await.unwrap();
        if f.dispatch.get(&dispatch_id(&second)).await.unwrap().is_some() {
            break;
        }
    }
    assert_eq!(pool_of(&f, &dispatch_id(&second)).await, PoolId("pool-2".into()));
    assert_eq!(
        pool_of(&f, &dispatch_id(&first)).await,
        PoolId("pool".into()),
        "a committed Dispatch is never re-routed by a later pool configuration"
    );
}
