use std::{collections::BTreeSet, sync::Arc, time::Duration};

use anyhow::Result;
use tokio::{
    sync::watch,
    time::{Instant, MissedTickBehavior},
};

use crate::{CellGrant, Phase, RoutingPolicy, RoutingState};

const POLL_PERIOD: Duration = Duration::from_secs(1);
const QUERY_LIMIT: Duration = Duration::from_secs(2);

#[derive(Debug, Clone)]
pub struct RoutingSnapshot {
    policy: RoutingPolicy,
    state: Option<Arc<RoutingState>>,
    expires_at: Option<Instant>,
}

impl RoutingSnapshot {
    pub fn cold(policy: RoutingPolicy) -> Self {
        Self {
            policy,
            state: None,
            expires_at: None,
        }
    }

    pub fn loaded(
        policy: RoutingPolicy,
        state: RoutingState,
        observed_at: Instant,
        max_age: Duration,
    ) -> Self {
        Self {
            policy,
            state: Some(Arc::new(state)),
            expires_at: Some(observed_at + max_age),
        }
    }

    pub fn revision(&self) -> Option<u64> {
        Some(self.state.as_ref()?.revision)
    }

    pub fn expires_at(&self) -> Option<Instant> {
        self.expires_at
    }

    pub fn fresh(&self) -> bool {
        self.expires_at
            .is_some_and(|expiry| Instant::now() < expiry)
    }

    pub fn target(&self, cell: &str) -> Option<&str> {
        if !self.fresh() {
            return None;
        }
        self.policy.target(self.state.as_ref()?, cell)
    }

    pub fn can_write(&self, cell: &str, zone: &str) -> bool {
        self.fresh()
            && self
                .state
                .as_ref()
                .is_some_and(|state| self.policy.can_write(state, cell, zone))
    }

    /// Grants a new runtime or operation only while this Cell is active and owned here.
    pub fn write_grant(&self, cell: &str, zone: &str) -> Option<CellGrant> {
        if !self.can_write(cell, zone) {
            return None;
        }
        self.policy
            .retained_grant(self.state.as_ref()?, cell)
            .map(std::borrow::Cow::into_owned)
    }

    /// Checks whether already admitted work may finish under the same grant.
    pub fn may_finish_write(&self, cell: &str, grant: &CellGrant) -> bool {
        let Some(state) = self.state.as_ref().filter(|_| self.fresh()) else {
            return false;
        };
        if self.policy.retained_grant(state, cell).as_deref() != Some(grant) {
            return false;
        }
        self.policy.can_write(state, cell, &grant.owner)
            || state
                .overrides
                .get(cell)
                .is_some_and(|change| change.phase == Phase::Draining && change.from == grant.owner)
    }

    pub fn writable_cells(&self, zone: &str) -> BTreeSet<String> {
        if !self.fresh() {
            return BTreeSet::new();
        }
        self.state.as_ref().map_or_else(BTreeSet::new, |state| {
            self.policy.writable_cells(state, zone)
        })
    }

    pub fn draining_cells(&self, zone: &str) -> BTreeSet<String> {
        if !self.fresh() {
            return BTreeSet::new();
        }
        self.state
            .iter()
            .flat_map(|state| state.overrides.iter())
            .filter(|(_, change)| change.phase == Phase::Draining && change.from == zone)
            .map(|(cell, _)| cell.clone())
            .collect()
    }
}

/// Reads the authoritative desired routing state.
#[async_trait::async_trait]
pub trait CellRoutingSource: Send + Sync {
    async fn read(&self) -> Result<RoutingState>;
}

/// Polls the source until all subscribers disconnect. The receiver starts cold.
pub fn subscribe(
    source: Arc<dyn CellRoutingSource>,
    policy: RoutingPolicy,
    max_age: Duration,
) -> watch::Receiver<RoutingSnapshot> {
    let (sender, receiver) = watch::channel(RoutingSnapshot::cold(policy.clone()));
    tokio::spawn(poll(source, policy, max_age, sender));
    receiver
}

async fn poll(
    store: Arc<dyn CellRoutingSource>,
    policy: RoutingPolicy,
    max_age: Duration,
    sender: watch::Sender<RoutingSnapshot>,
) {
    let mut ticker = tokio::time::interval(POLL_PERIOD);
    ticker.set_missed_tick_behavior(MissedTickBehavior::Skip);
    let mut latest: Option<RoutingState> = None;
    loop {
        tokio::select! {
            _ = sender.closed() => return,
            _ = ticker.tick() => {}
        }
        let requested_at = Instant::now();
        let result = tokio::time::timeout(QUERY_LIMIT, store.read()).await;
        match result {
            Ok(Ok(state))
                if policy.validate(&state).is_ok()
                    && latest
                        .as_ref()
                        .is_none_or(|last| *last == state || newer_than(&state, last)) =>
            {
                if latest.as_ref() != Some(&state) {
                    tracing::info!(revision = state.revision, "Cell routing revision observed");
                }
                latest = Some(state.clone());
                sender.send_replace(RoutingSnapshot::loaded(
                    policy.clone(),
                    state,
                    requested_at,
                    max_age,
                ));
            }
            _ => {
                tracing::warn!("Cell routing poll failed or returned an invalid revision");
                sender.send_if_modified(|snapshot| {
                    if snapshot.expires_at.is_some() && !snapshot.fresh() {
                        snapshot.expires_at = None;
                        true
                    } else {
                        false
                    }
                });
            }
        }
    }
}

fn newer_than(state: &RoutingState, previous: &RoutingState) -> bool {
    state.revision > previous.revision
        && previous.grants.iter().all(|(cell, old)| {
            state.grants.get(cell).is_some_and(|new| {
                new == old || (new.revision > old.revision && new.min_gen > old.min_gen)
            })
        })
}

#[cfg(test)]
#[allow(clippy::expect_used, reason = "test assertions")]
mod tests {
    use super::*;
    use tokio::sync::mpsc;

    struct NotifyingSource {
        current: watch::Receiver<RoutingState>,
        read: mpsc::UnboundedSender<()>,
    }

    #[async_trait::async_trait]
    impl CellRoutingSource for NotifyingSource {
        async fn read(&self) -> Result<RoutingState> {
            self.read.send(())?;
            Ok(self.current.borrow().clone())
        }
    }

    #[tokio::test(start_paused = true)]
    async fn changed_grant_at_identical_revision_never_renews_expiry() -> Result<()> {
        let policy = RoutingPolicy::new(["local"])?;
        let mut initial = RoutingState::initial();
        initial.revision = 4;
        initial.grants.insert(
            "local".into(),
            CellGrant {
                owner: "local".into(),
                revision: 4,
                min_gen: 2,
            },
        );
        let mut changed = initial.clone();
        changed
            .grants
            .get_mut("local")
            .expect("fixture grant")
            .min_gen = 3;
        let (current, version) = watch::channel(initial);
        let (read, mut reads) = mpsc::unbounded_channel();
        let mut view = subscribe(
            Arc::new(NotifyingSource {
                current: version,
                read,
            }),
            policy,
            Duration::from_millis(1_500),
        );
        let expiry = view.wait_for(|view| view.fresh()).await?.expires_at();
        assert_eq!(reads.recv().await, Some(()));

        current.send_replace(changed);
        tokio::time::advance(POLL_PERIOD).await;
        assert_eq!(reads.recv().await, Some(()));
        assert_eq!(view.borrow().expires_at(), expiry);
        assert_eq!(
            view.borrow()
                .write_grant("local", "local")
                .expect("valid earlier grant")
                .min_gen,
            2
        );

        tokio::time::advance(POLL_PERIOD).await;
        assert_eq!(reads.recv().await, Some(()));
        assert!(!view.borrow().fresh());
        assert_eq!(view.borrow().write_grant("local", "local"), None);
        Ok(())
    }
}
