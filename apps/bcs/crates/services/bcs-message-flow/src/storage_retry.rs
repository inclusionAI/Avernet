//! Retry persistence only, never transport I/O or an entire event pipeline.
use std::time::Duration;
use bcs_service_api::ManagedDeliveryError;
use bcs_service_api::port::repo::message_delivery::MessageDeliveryRepoError;

pub(crate) fn managed_storage(error: &ManagedDeliveryError) -> bool {
    matches!(error, ManagedDeliveryError::Repository(MessageDeliveryRepoError::Storage(_)))
}

/// Admission replays only a lost Session-sequence CAS (`Contention`), which
/// the transaction rolled back atomically. `Storage` is never replayed: a lost
/// COMMIT acknowledgement may hide an already-committed admission, and the
/// idempotency-key-less `session_chat` caller would insert a duplicate.
/// Semantic `Conflict`/`Invalid` repeat on every attempt.
pub(crate) fn retryable_admission(error: &ManagedDeliveryError) -> bool {
    matches!(error, ManagedDeliveryError::Repository(MessageDeliveryRepoError::Contention))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::sync::Mutex;

    #[tokio::test]
    async fn non_storage_errors_are_not_retried() {
        let count = AtomicUsize::new(0);
        let result: Result<(), ManagedDeliveryError> = retry(None, "test", managed_storage, || async {
            count.fetch_add(1, Ordering::SeqCst);
            Err(ManagedDeliveryError::Conflict)
        }).await;
        assert!(matches!(result, Err(ManagedDeliveryError::Conflict)));
        assert_eq!(count.load(Ordering::SeqCst), 1);
    }

    #[tokio::test(start_paused = true)]
    async fn bounded_retry_gives_up_after_the_limit() {
        let count = AtomicUsize::new(0);
        let result: Result<(), ManagedDeliveryError> = retry_bounded(None, "test", 3, retryable_admission, || {
            count.fetch_add(1, Ordering::SeqCst);
            async { Err(ManagedDeliveryError::Repository(MessageDeliveryRepoError::Contention)) }
        }).await;
        assert!(matches!(
            result,
            Err(ManagedDeliveryError::Repository(MessageDeliveryRepoError::Contention))
        ));
        assert_eq!(count.load(Ordering::SeqCst), 4, "one attempt plus three retries");
    }

    #[tokio::test(start_paused = true)]
    async fn bounded_retry_backs_off_exponentially() {
        let start = tokio::time::Instant::now();
        let attempts = Mutex::new(Vec::new());
        let result: Result<(), ManagedDeliveryError> = retry_bounded(None, "test", 3, retryable_admission, || {
            attempts.lock().unwrap().push(start.elapsed());
            async { Err(ManagedDeliveryError::Repository(MessageDeliveryRepoError::Contention)) }
        }).await;
        assert!(result.is_err());
        let attempts = attempts.into_inner().unwrap();
        assert_eq!(attempts.len(), 4);
        let gaps: Vec<_> = attempts.windows(2).map(|w| w[1] - w[0]).collect();
        assert_eq!(gaps, vec![
            Duration::from_millis(100),
            Duration::from_millis(200),
            Duration::from_millis(400),
        ]);
    }
}

pub(crate) fn shutdown(flow: &crate::BcsMessageFlow) -> Option<tokio::sync::watch::Receiver<bool>> {
    flow.delivery_shutdown.get().map(|(sender, _)| sender.subscribe())
}

/// The caller retains its input/result across attempts. CAS writes must keep
/// their expected version; an ambiguous commit is not permission to send again.
/// Persistent storage failures remain paused until recovery or shutdown.
pub(crate) async fn retry<T, E, F, Fut>(
    shutdown: Option<tokio::sync::watch::Receiver<bool>>,
    operation: &'static str,
    retryable: impl Fn(&E) -> bool,
    work: F,
) -> Result<T, E>
where
    F: FnMut() -> Fut,
    Fut: Future<Output = Result<T, E>>,
{
    retry_with_limit(shutdown, operation, None, retryable, work).await
}

/// Bounded variant of [`retry`] for callers that hold a scarce slot (an
/// admission slot) and must not pin it indefinitely: after `max_retries`
/// retryable failures the last error is returned. Shares the shutdown watch
/// and throttled warning of [`retry`].
pub(crate) async fn retry_bounded<T, E, F, Fut>(
    shutdown: Option<tokio::sync::watch::Receiver<bool>>,
    operation: &'static str,
    max_retries: u32,
    retryable: impl Fn(&E) -> bool,
    work: F,
) -> Result<T, E>
where
    F: FnMut() -> Fut,
    Fut: Future<Output = Result<T, E>>,
{
    retry_with_limit(shutdown, operation, Some(max_retries), retryable, work).await
}

async fn retry_with_limit<T, E, F, Fut>(
    mut shutdown: Option<tokio::sync::watch::Receiver<bool>>,
    operation: &'static str,
    max_retries: Option<u32>,
    retryable: impl Fn(&E) -> bool,
    mut work: F,
) -> Result<T, E>
where
    F: FnMut() -> Fut,
    Fut: Future<Output = Result<T, E>>,
{
    let mut attempts = 0u64;
    let mut delay = Duration::from_millis(100);
    let mut last_warning = tokio::time::Instant::now();
    loop {
        match work().await {
            Ok(value) => {
                if attempts > 0 { tracing::info!(operation, attempts, "queue persistence recovered"); }
                return Ok(value);
            }
            Err(error)
                if retryable(&error)
                    && max_retries.map_or(true, |max| attempts < u64::from(max)) =>
            {
                attempts = attempts.saturating_add(1);
                if attempts == 1 || last_warning.elapsed() >= Duration::from_secs(30) {
                    tracing::warn!(operation, attempts, retry_ms = delay.as_millis() as u64,
                        "queue persistence unavailable; retaining work and backing off");
                    last_warning = tokio::time::Instant::now();
                }
                if let Some(stop) = shutdown.as_mut() {
                    if *stop.borrow() || stop.has_changed().is_err() { return Err(error); }
                    tokio::select! {
                        _ = stop.changed() => return Err(error),
                        _ = tokio::time::sleep(delay) => {}
                    }
                } else {
                    tokio::time::sleep(delay).await;
                }
                delay = (delay * 2).min(Duration::from_secs(5));
            }
            Err(error) => return Err(error),
        }
    }
}
