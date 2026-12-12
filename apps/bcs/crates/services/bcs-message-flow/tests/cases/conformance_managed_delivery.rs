use bcs_domain::message_delivery::PersistedMessageDelivery;
use bcs_message_flow::managed_delivery::ManagedMessageDelivery;
use bcs_message_store::MemoryMessageRepo;
use bcs_service_api::port::repo::message_delivery::{
    AdmitMessageDeliveries, BoundDeliveryContexts, DeliveryAdmissionResult, DeliveryCompareAndSet,
    DeliveryLookup, DeliveryQueueStatistic, DeliveryWorkBatch, MessageDeliveryRepoError,
    MessageDeliveryRepoPort,
};
use bcs_service_api::{ManagedDeliveryError, ManagedMessageDeliveryService};
use std::sync::atomic::{AtomicU8, AtomicUsize, Ordering};
use std::sync::Arc;

#[tokio::test]
async fn conformance_managed_message_delivery_service() -> Result<(), Box<dyn std::error::Error>> {
    let service = ManagedMessageDelivery::new(Arc::new(MemoryMessageRepo::new()));
    bcs_test_support::contract::application::message_delivery::managed_message_delivery_service_contract_tests(&service).await?;
    Ok(())
}

const STORAGE: u8 = 0;
const CONTENTION: u8 = 1;
const CONFLICT: u8 = 2;

/// Programs the first `fail_first` admissions to fail with `kind`, then
/// succeeds. Only `admit_batch` is exercised; every other port call is
/// unreachable for empty admission batches.
struct FlakyAdmitRepo {
    attempts: AtomicUsize,
    fail_first: usize,
    kind: AtomicU8,
}

impl FlakyAdmitRepo {
    fn new(kind: u8, fail_first: usize) -> Arc<Self> {
        Arc::new(Self {
            attempts: AtomicUsize::new(0),
            fail_first,
            kind: AtomicU8::new(kind),
        })
    }
    fn attempts(&self) -> usize {
        self.attempts.load(Ordering::SeqCst)
    }
}

#[async_trait::async_trait]
impl MessageDeliveryRepoPort for FlakyAdmitRepo {
    async fn admit_batch(
        &self,
        _commands: Vec<AdmitMessageDeliveries>,
    ) -> Result<Vec<DeliveryAdmissionResult>, MessageDeliveryRepoError> {
        let attempt = self.attempts.fetch_add(1, Ordering::SeqCst);
        if attempt < self.fail_first {
            return Err(match self.kind.load(Ordering::SeqCst) {
                STORAGE => MessageDeliveryRepoError::Storage("injected storage outage".into()),
                CONTENTION => MessageDeliveryRepoError::Contention,
                _ => MessageDeliveryRepoError::Conflict,
            });
        }
        Ok(Vec::new())
    }
    async fn admit(&self, _command: AdmitMessageDeliveries) -> Result<DeliveryAdmissionResult, MessageDeliveryRepoError> { unreachable!() }
    async fn bounded_contexts(&self, _carrier: &str, _limit: usize) -> Result<BoundDeliveryContexts, MessageDeliveryRepoError> { unreachable!() }
    async fn lookup(&self, _scope: DeliveryLookup) -> Result<Vec<PersistedMessageDelivery>, MessageDeliveryRepoError> { unreachable!() }
    async fn queued_bots(&self, _after: &str, _limit: usize) -> Result<Vec<String>, MessageDeliveryRepoError> { unreachable!() }
    async fn active_count(&self, _bot: &str) -> Result<u64, MessageDeliveryRepoError> { unreachable!() }
    async fn lane_blocked(&self, _row: &PersistedMessageDelivery) -> Result<bool, MessageDeliveryRepoError> { unreachable!() }
    async fn queued_heads(&self, _bot: &str, _after: &str, _limit: usize) -> Result<Vec<bcs_service_api::core::message_delivery::DeliveryScheduleEntry>, MessageDeliveryRepoError> { unreachable!() }
    async fn work_batch(&self, _kind: DeliveryWorkBatch, _now_ms: i64, _after: &str, _limit: usize) -> Result<Vec<PersistedMessageDelivery>, MessageDeliveryRepoError> { unreachable!() }
    async fn queue_statistics(&self) -> Result<Vec<DeliveryQueueStatistic>, MessageDeliveryRepoError> { unreachable!() }
    async fn list_deliveries(&self, _session: Option<&str>) -> Result<Vec<PersistedMessageDelivery>, MessageDeliveryRepoError> { unreachable!() }
    async fn commit_transition(&self, _changes: Vec<DeliveryCompareAndSet>, _reply: Option<AdmitMessageDeliveries>) -> Result<Option<DeliveryAdmissionResult>, MessageDeliveryRepoError> { unreachable!() }
}

fn flaky(kind: u8, fail_first: usize) -> (ManagedMessageDelivery, Arc<FlakyAdmitRepo>) {
    let repo = FlakyAdmitRepo::new(kind, fail_first);
    (ManagedMessageDelivery::new(repo.clone()), repo)
}

#[tokio::test]
async fn admission_never_replays_a_storage_outage() {
    // A lost COMMIT ack may hide an already-committed admission; replaying it
    // without an idempotency key would insert a duplicate, so Storage is
    // surfaced to the caller instead of retried.
    let (service, repo) = flaky(STORAGE, usize::MAX);
    assert!(matches!(
        service.admit_batch(Vec::new()).await,
        Err(ManagedDeliveryError::Repository(MessageDeliveryRepoError::Storage(_)))
    ));
    assert_eq!(repo.attempts(), 1);
}

#[tokio::test(start_paused = true)]
async fn admission_retries_a_lost_sequence_cas_then_succeeds() {
    let (service, repo) = flaky(CONTENTION, 1);
    assert!(service.admit_batch(Vec::new()).await.is_ok());
    assert_eq!(repo.attempts(), 2);
}

#[tokio::test(start_paused = true)]
async fn admission_does_not_retry_a_semantic_conflict() {
    let (service, repo) = flaky(CONFLICT, usize::MAX);
    assert!(matches!(
        service.admit_batch(Vec::new()).await,
        Err(ManagedDeliveryError::Repository(MessageDeliveryRepoError::Conflict))
    ));
    assert_eq!(repo.attempts(), 1);
}

#[tokio::test(start_paused = true)]
async fn admission_contention_retries_are_bounded() {
    let (service, repo) = flaky(CONTENTION, usize::MAX);
    assert!(matches!(
        service.admit_batch(Vec::new()).await,
        Err(ManagedDeliveryError::Repository(MessageDeliveryRepoError::Contention))
    ));
    assert_eq!(repo.attempts(), 4, "one attempt plus three bounded retries");
}

#[tokio::test]
async fn closed_admission_does_not_reach_the_repository() {
    let (service, repo) = flaky(STORAGE, usize::MAX);
    service.set_admission_available(false);
    assert!(matches!(
        service.admit_batch(Vec::new()).await,
        Err(ManagedDeliveryError::Conflict)
    ));
    assert_eq!(repo.attempts(), 0);
}
