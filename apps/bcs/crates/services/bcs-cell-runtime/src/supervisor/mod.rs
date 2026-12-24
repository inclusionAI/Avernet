//! Standalone role supervision for Cell-owned stores and peer listeners.

use std::{
    collections::{BTreeMap, BTreeSet},
    future::pending,
    time::Duration,
};

use crate::{CellGrant, RoutingSnapshot};
use anyhow::Result;
use bcs_service_api::application::dist_runtime::{DrainOutcome, RuntimeError};
use futures::{StreamExt, stream::FuturesUnordered};
use http::Uri;
use tokio::{
    sync::{RwLock, watch},
    time::{Instant, sleep_until},
};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Exit {
    Run,
    Roll,
    Retire,
    Cancel,
}

#[derive(Clone)]
pub struct CellProcess {
    pub scope: PeerScope,
    grant: CellGrant,
    route: watch::Receiver<RoutingSnapshot>,
    mode: watch::Receiver<Exit>,
}

impl CellProcess {
    pub fn cell(&self) -> &str {
        &self.scope.cell
    }

    pub fn grant(&self) -> &CellGrant {
        &self.grant
    }

    pub fn routing_revision(&self) -> Option<u64> {
        self.route.borrow().revision()
    }

    pub fn writable(&self) -> bool {
        *self.mode.borrow() == Exit::Run
            && self.route.has_changed().is_ok()
            && self
                .route
                .borrow()
                .write_grant(self.cell(), &self.scope.zone)
                .as_ref()
                == Some(self.grant())
    }

    pub async fn wait_for(&self, predicate: impl FnMut(&Exit) -> bool) -> Exit {
        self.mode
            .clone()
            .wait_for(predicate)
            .await
            .map_or(Exit::Cancel, |mode| *mode)
    }

    pub async fn exiting(&self) -> Exit {
        self.wait_for(|mode| *mode != Exit::Run).await
    }

    async fn cancelled(&self) {
        self.wait_for(|mode| *mode == Exit::Cancel).await;
    }

    pub async fn run(
        &self,
        run: impl Future<Output = Result<()>>,
        roll: impl Future<Output = Result<DrainOutcome, RuntimeError>>,
        retire: impl Future<Output = Result<DrainOutcome, RuntimeError>>,
    ) -> Result<Option<DrainOutcome>> {
        tokio::pin!(run);
        let exit = tokio::select! {
            biased;
            exit = self.exiting() => exit,
            result = &mut run => return result.map(|()| None),
        };
        let drain = async {
            match exit {
                Exit::Roll => roll.await,
                Exit::Retire => retire.await,
                Exit::Cancel | Exit::Run => unreachable!(),
            }
        };
        if exit == Exit::Cancel {
            return Ok(None);
        }
        tokio::pin!(drain);
        // A retirement closes admission, but the runtime still has to be
        // polled while its currently executing work settles.
        tokio::select! {
            biased;
            () = self.cancelled() => Ok(None),
            outcome = &mut drain => outcome.map(Some).map_err(Into::into),
            _ = &mut run => tokio::select! {
                biased;
                () = self.cancelled() => Ok(None),
                outcome = drain => outcome.map(Some).map_err(Into::into),
            },
        }
    }
}

pub struct CellRequests {
    process: CellProcess,
    closing: watch::Sender<bool>,
    in_flight: RwLock<()>,
}

impl CellRequests {
    pub fn new(process: CellProcess) -> Self {
        Self {
            process,
            closing: watch::channel(false).0,
            in_flight: RwLock::default(),
        }
    }

    pub fn scope(&self) -> &PeerScope {
        &self.process.scope
    }

    pub async fn run<T>(&self, operation: impl Future<Output = T>) -> Option<T> {
        let _request = self.in_flight.read().await;
        let mut closing = self.closing.subscribe();
        if *closing.borrow() || !self.process.writable() {
            return None;
        }
        tokio::select! {
            biased;
            _ = closing.wait_for(|closed| *closed) => None,
            _ = self.process.exiting() => None,
            value = operation => Some(value),
        }
    }

    pub async fn close(&self) {
        // Probe and peer operations can issue store commands. Wait for their
        // futures to drop before reporting this Cell stopped.
        self.closing.send_replace(true);
        let _settled = self.in_flight.write().await;
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PeerScope {
    pub cell: String,
    pub zone: String,
}

impl PeerScope {
    pub fn new(cell: &str, zone: &str) -> Self {
        Self {
            cell: cell.into(),
            zone: zone.into(),
        }
    }

    pub fn address(&self, base: &str) -> String {
        format!("{base}/cells/{}/zones/{}", self.cell, self.zone)
    }

    pub fn matches_address(&self, address: &str) -> bool {
        let Ok(uri) = address.parse::<Uri>() else {
            return false;
        };
        matches!(uri.scheme_str(), Some("http" | "https"))
            && uri.authority().is_some()
            && uri.query().is_none()
            && uri.path() == self.address("")
    }

    pub fn split_path(path: &str) -> Option<(&str, &str, &str)> {
        let (cell, suffix) = path.strip_prefix("/cells/")?.split_once("/zones/")?;
        let slash = suffix.find('/')?;
        Some((cell, &suffix[..slash], &suffix[slash..]))
    }
}

const RETRY_INTERVAL: Duration = Duration::from_secs(1);

/// Start each writable Cell independently. Revocation is delivered while
/// another Cell is still initializing or draining. Unknown, stale and skipped
/// draining states revoke immediately. A retirement grant applies only while
/// this snapshot still names the zone as the draining source.
pub async fn supervise<Fut: Future<Output = Result<Option<DrainOutcome>>>>(
    zone: &str,
    mut route: watch::Receiver<RoutingSnapshot>,
    mut shutdown: watch::Receiver<bool>,
    start: impl Fn(CellProcess) -> Fut,
) -> Result<Option<DrainOutcome>> {
    let mut jobs = FuturesUnordered::new();
    let mut running = BTreeMap::<String, (CellGrant, watch::Sender<Exit>)>::new();
    let mut retry = BTreeMap::new();
    let mut shutdown_error = None;
    let mut pending_work = None;
    let mut applied = None;
    let mut route_closed = false;
    loop {
        let snapshot = route.borrow_and_update().clone();
        let stopping = *shutdown.borrow_and_update() || shutdown.has_changed().is_err();
        let expires_at = snapshot
            .expires_at()
            .filter(|_| snapshot.fresh() && !route_closed);
        let (writable, draining) = if route_closed {
            (BTreeSet::new(), BTreeSet::new())
        } else {
            (snapshot.writable_cells(zone), snapshot.draining_cells(zone))
        };
        let revision = snapshot.revision();
        let desired = (revision, writable.clone(), draining.clone());
        if applied.as_ref() != Some(&desired) {
            tracing::info!(?revision, %zone, ?writable, ?draining, "Cell routing applied");
            applied = Some(desired);
        }
        for (cell, (grant, mode)) in &running {
            let owns = !route_closed && snapshot.write_grant(cell, zone).as_ref() == Some(grant);
            let may_retire = draining.contains(cell) && snapshot.may_finish_write(cell, grant);
            let current = *mode.borrow();
            let next = match current {
                Exit::Run if owns && stopping => Exit::Roll,
                Exit::Run if owns => Exit::Run,
                Exit::Run if may_retire => Exit::Retire,
                Exit::Roll if owns => Exit::Roll,
                Exit::Retire if may_retire => Exit::Retire,
                _ => Exit::Cancel,
            };
            if next != current {
                mode.send_replace(next);
            }
        }
        if stopping && jobs.is_empty() {
            if let Some(error) = shutdown_error {
                return Err(error);
            }
            return Ok(Some(match pending_work {
                Some(remaining) => DrainOutcome::DeadlineReached { remaining },
                None => DrainOutcome::Drained,
            }));
        }
        let now = Instant::now();
        retry.retain(|cell, at| writable.contains(cell) && *at > now);
        if !stopping {
            for cell in &writable {
                if running.contains_key(cell) || retry.contains_key(cell) {
                    continue;
                }
                let Some(grant) = snapshot.write_grant(cell, zone) else {
                    continue;
                };
                let (tx, mode) = watch::channel(Exit::Run);
                let process = CellProcess {
                    scope: PeerScope::new(cell, zone),
                    grant: grant.clone(),
                    route: route.clone(),
                    mode,
                };
                let job = start(process);
                let key = cell.clone();
                jobs.push(async move { (key, job.await) });
                running.insert(cell.clone(), (grant, tx));
            }
        }
        let next_wakeup = expires_at.into_iter().chain(retry.values().copied()).min();
        tokio::select! {
            biased;
            changed = route.changed(), if !route_closed => route_closed = changed.is_err(),
            _ = shutdown.wait_for(|stopping| *stopping), if !stopping => {}
            () = async {
                if let Some(at) = next_wakeup { sleep_until(at).await } else { pending().await }
            } => {}
            Some((cell, result)) = jobs.next() => {
                let Some((_, mode)) = running.remove(&cell) else {
                    anyhow::bail!("completed Cell runtime {cell} was not registered");
                };
                let mode = *mode.borrow();
                tracing::info!(?revision, %zone, %cell, ?mode, "Cell runtime stopped");
                if mode == Exit::Run {
                    if let Err(error) = &result {
                        tracing::warn!(%zone, %cell, %error, "Cell runtime failed; will retry");
                    }
                    retry.insert(cell, Instant::now() + RETRY_INTERVAL);
                } else {
                    match result {
                        Ok(Some(DrainOutcome::DeadlineReached { remaining })) => {
                            tracing::warn!(?revision, %zone, %cell, remaining, "Cell drain reached its deadline");
                            if stopping {
                                pending_work = Some(pending_work.unwrap_or(0u64).saturating_add(remaining));
                            }
                        }
                        Err(error) => {
                            tracing::warn!(?revision, %zone, %cell, %error, "Cell shutdown failed");
                            if stopping { shutdown_error = Some(error); }
                        }
                        _ => {}
                    }
                }
            }
        }
    }
}

#[cfg(test)]
mod tests;
