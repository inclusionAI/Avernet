//! Shared dispatch for scoped runtime peer listeners.

use std::{collections::BTreeMap, sync::Arc};

use http::{Request, StatusCode};
use tokio::sync::RwLock;
use tracing::Instrument;

use crate::supervisor::{CellProcess, CellRequests, PeerScope};

type Mount<T> = (Arc<CellRequests>, T);

pub struct ScopedCellMounts<T> {
    entries: RwLock<BTreeMap<String, Mount<T>>>,
}

impl<T> Default for ScopedCellMounts<T> {
    fn default() -> Self {
        Self { entries: RwLock::default() }
    }
}

impl<T: Clone> ScopedCellMounts<T> {
    pub async fn mount(&self, process: CellProcess, service: T) {
        let cell = process.cell().to_owned();
        let requests = Arc::new(CellRequests::new(process));
        let replaced = self.entries.write().await.insert(cell, (requests, service));
        if let Some((requests, _)) = replaced {
            requests.close().await;
        }
    }

    pub async fn clear(&self, cell: &str) {
        let removed = self.entries.write().await.remove(cell);
        if let Some((requests, _)) = removed {
            requests.close().await;
        }
    }

    pub async fn get(&self, cell: &str) -> Option<Mount<T>> {
        self.entries.read().await.get(cell).cloned()
    }

    pub async fn dispatch<B, R, F: Future<Output = R>>(
        &self,
        mut request: Request<B>,
        handle: impl FnOnce(T, Request<B>) -> F,
    ) -> Result<R, StatusCode> {
        let (cell, zone, route) =
            PeerScope::split_path(request.uri().path()).ok_or(StatusCode::NOT_FOUND)?;
        let (requests, service) = self.get(cell).await.ok_or(StatusCode::SERVICE_UNAVAILABLE)?;
        if requests.scope().zone != zone {
            return Err(StatusCode::SERVICE_UNAVAILABLE);
        }
        *request.uri_mut() = route.parse().map_err(|_| StatusCode::NOT_FOUND)?;
        let span = tracing::info_span!("cell_peer", cell = %requests.scope().cell, zone = %requests.scope().zone);
        requests.run(handle(service, request).instrument(span)).await
            .ok_or(StatusCode::SERVICE_UNAVAILABLE)
    }
}
