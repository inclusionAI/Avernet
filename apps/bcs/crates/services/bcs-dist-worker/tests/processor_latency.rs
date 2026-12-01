#![allow(clippy::unwrap_used, reason = "controlled-latency processor diagnostic")]
mod processor_support;
mod support;

use async_trait::async_trait;
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::result::ResultStorePort;
use bcs_store_api::{document::DocumentStorePlugin, *};
use processor_support::{Fixture, FinishingRunner};
use std::{sync::{Arc, atomic::{AtomicUsize, Ordering}}, time::Duration};

struct Documents {
    inner: Arc<bcs_test_support::store_model::Model>,
    millis: Arc<AtomicUsize>,
    reads: Arc<AtomicUsize>,
    writes: Arc<AtomicUsize>,
}
impl StorePlugin for Documents {
    fn pool_observation(&self) -> Option<StorePoolObservation> { self.inner.pool_observation() }
    fn supports(&self, c: StoreCapability) -> bool { self.inner.supports(c) }
}
#[async_trait]
impl DocumentStorePlugin for Documents {
    async fn read_document(&self, key: &str) -> StoreResult<Option<Versioned<serde_json::Value>>> {
        self.reads.fetch_add(1, Ordering::SeqCst);
        let delay = self.millis.load(Ordering::SeqCst);
        if delay != 0 { tokio::time::sleep(Duration::from_millis(delay as u64)).await; }
        self.inner.read_document(key).await
    }
    async fn create_document(&self, key: &str, value: &serde_json::Value) -> StoreResult<WriteOutcome> {
        self.writes.fetch_add(1, Ordering::SeqCst);
        let delay = self.millis.load(Ordering::SeqCst);
        if delay != 0 { tokio::time::sleep(Duration::from_millis(delay as u64)).await; }
        self.inner.create_document(key, value).await
    }
    async fn replace_document(&self, key: &str, version: Version, value: &serde_json::Value) -> StoreResult<WriteOutcome> {
        self.writes.fetch_add(1, Ordering::SeqCst);
        let delay = self.millis.load(Ordering::SeqCst);
        if delay != 0 { tokio::time::sleep(Duration::from_millis(delay as u64)).await; }
        self.inner.replace_document(key, version, value).await
    }
}

// This isolates persisted ownership/control/checkpoint IO. Inbox/TaskFeed and
// archive remain fast; FinishingRunner has no network dispatch. These timings
// are NOT fixture-chain acceptance, nor an estimate of every native round trip.
#[tokio::test(start_paused = true)]
#[ignore = "run explicitly with --ignored --nocapture to measure processor IO"]
async fn measure_finalization_with_slow_coordination_documents() {
    for count in [1, 4, 16] {
        for millis in [0, 80, 110] {
            let delay = Arc::new(AtomicUsize::new(0));
            let reads = Arc::new(AtomicUsize::new(0));
            let writes = Arc::new(AtomicUsize::new(0));
            let runner = Arc::new(FinishingRunner::default());
            let f = Fixture::with_coordination_documents(
                runner, 128, 128, 256, (0..count).map(ShardId).collect(), {
                    let reads = reads.clone(); let writes = writes.clone(); let delay = delay.clone();
                    move |inner| Arc::new(Documents { inner, millis: delay, reads, writes })
                },
                Default::default(),
            ).await;
            let heartbeat = {
                let runtime = f.runtime.clone();
                tokio::spawn(async move {
                    loop {
                        tokio::time::sleep(Duration::from_millis(500)).await;
                        runtime.heartbeat().await.unwrap();
                    }
                })
            };
            let mut tasks = Vec::new();
            for shard in 0..count {
                let mut spec = processor_support::spec();
                spec.sid = Sid(format!("s{shard:04}.latency"));
                spec.shard = ShardId(shard);
                tasks.push(f.admit_for(spec, &format!("finish-{shard}")).await);
            }
            tokio::time::timeout(Duration::from_secs(120), async {
                while f.runtime.acquired_sessions().unwrap().len() != count as usize {
                    tokio::time::sleep(Duration::from_secs(1)).await;
                    f.runtime.tick().await.unwrap();
                }
            }).await.unwrap();
            delay.store(millis, Ordering::SeqCst);
            reads.store(0, Ordering::SeqCst);
            writes.store(0, Ordering::SeqCst);
            let start = tokio::time::Instant::now();
            let mut archived = vec![None; count as usize];
            let mut completed = vec![None; count as usize];
            let mut ticks = 0;
            let mut errors = std::collections::BTreeMap::<String, usize>::new();
            let finished = tokio::time::timeout(Duration::from_secs(300), async {
                loop {
                    if let Err(error) = f.processor.tick().await {
                        *errors.entry(error.code).or_default() += 1;
                    }
                    ticks += 1;
                    for (i, tid) in tasks.iter().enumerate() {
                        if archived[i].is_none() && f.archive.get_final(&processor_support::spec().scope, tid).await.unwrap().is_some() {
                            archived[i] = Some(start.elapsed().as_millis());
                        }
                        if completed[i].is_none() && f.snapshot(tid).await.content.status == TaskStatus::Completed {
                            completed[i] = Some(start.elapsed().as_millis());
                        }
                    }
                    if completed.iter().all(Option::is_some) { break; }
                    tokio::time::sleep(Duration::from_millis(50)).await;
                }
            }).await.is_ok();
            println!("finished={finished} errors={errors:?} sessions={count} document_ms={millis} ticks={ticks} reads={} writes={} completion_ms={} archives={archived:?} completions={completed:?}",
                reads.load(Ordering::SeqCst), writes.load(Ordering::SeqCst), start.elapsed().as_millis());
            heartbeat.abort();
            assert!(heartbeat.await.unwrap_err().is_cancelled());
            assert!(finished, "controlled processor diagnostic did not complete; see measurements above");
        }
    }
}
