use super::{StoreError, invalid, unavailable};
use std::sync::{Arc, atomic::{AtomicU64, Ordering::Relaxed}};
use tokio::sync::{OwnedSemaphorePermit, Semaphore};

#[test]
fn sampling_active_preserves_window_counters() -> Result<(), StoreError> {
    let budget = FollowBudget::new(1)?;
    let permit = budget.acquire()?;
    assert!(budget.acquire().is_err());
    assert_eq!(budget.active(), 1);
    drop(permit);
    assert_eq!(budget.active(), 0);
    assert_eq!(budget.take_stats().rejected, 1);
    assert_eq!(budget.take_stats().rejected, 0);
    Ok(())
}

pub const MAX_FOLLOWERS: usize = 8192;

#[derive(Clone, Debug)]
pub struct FollowBudget {
    limit: usize,
    permits: Arc<Semaphore>,
    counts: Arc<Counts>,
}

#[derive(Debug, Default)]
struct Counts {
    rejected: AtomicU64,
    pages: AtomicU64,
    entries: AtomicU64,
    empty: AtomicU64,
    failures: AtomicU64,
    cancelled: AtomicU64,
    gaps: AtomicU64,
}

#[derive(Debug)]
pub struct FollowStats {
    pub active: usize,
    pub rejected: u64,
    pub pages: u64,
    pub entries: u64,
    pub empty: u64,
    pub failures: u64,
    pub cancelled: u64,
    pub gaps: u64,
}

impl FollowBudget {
    pub fn new(limit: usize) -> Result<Self, StoreError> {
        if !(1..=MAX_FOLLOWERS).contains(&limit) {
            return Err(invalid("task_feed_config"));
        }
        Ok(Self { limit, permits: Arc::new(Semaphore::new(limit)), counts: Arc::default() })
    }

    pub fn limit(&self) -> usize {
        self.limit
    }

    /// Sample the live gauge without rotating page and rejection counters.
    pub fn active(&self) -> usize {
        self.limit - self.permits.available_permits()
    }

    pub fn take_stats(&self) -> FollowStats {
        FollowStats {
            active: self.active(),
            rejected: self.counts.rejected.swap(0, Relaxed),
            pages: self.counts.pages.swap(0, Relaxed),
            entries: self.counts.entries.swap(0, Relaxed),
            empty: self.counts.empty.swap(0, Relaxed),
            failures: self.counts.failures.swap(0, Relaxed),
            cancelled: self.counts.cancelled.swap(0, Relaxed),
            gaps: self.counts.gaps.swap(0, Relaxed),
        }
    }

    pub(super) fn acquire(&self) -> Result<OwnedSemaphorePermit, StoreError> {
        self.permits.clone().try_acquire_owned().map_err(|_| {
            self.counts.rejected.fetch_add(1, Relaxed);
            unavailable("follow_capacity")
        })
    }

    pub(super) fn gap(&self) {
        self.counts.gaps.fetch_add(1, Relaxed);
    }

    pub(super) async fn observe_page<Event>(
        &self,
        read: impl Future<Output = Result<Vec<Event>, StoreError>>,
    ) -> Result<Vec<Event>, StoreError> {
        struct ReadGuard<'a>(Option<&'a Counts>);
        impl Drop for ReadGuard<'_> {
            fn drop(&mut self) {
                if let Some(counts) = self.0 {
                    counts.cancelled.fetch_add(1, Relaxed);
                }
            }
        }
        let mut guard = ReadGuard(Some(&self.counts));
        let result = read.await;
        guard.0 = None;
        match &result {
            Ok(events) if events.is_empty() => self.counts.empty.fetch_add(1, Relaxed),
            Ok(events) => {
                self.counts.entries.fetch_add(events.len() as u64, Relaxed);
                self.counts.pages.fetch_add(1, Relaxed)
            }
            Err(_) => self.counts.failures.fetch_add(1, Relaxed),
        };
        result
    }
}
