use std::{panic::{AssertUnwindSafe, catch_unwind}, sync::Arc};

use axum::http::StatusCode;
use bcs_cell_runtime::{CellDispatch, CellDispatcher, CellHint, CellUnavailable, Hop};
use bcs_dist_model::HopTiming;
use bcs_service_api::application::dist_gateway::{FormattedOutputBody, FormattedOutputEvent, GatewayError};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum GatewayMethod {
    SendMessage,
    SendStreamingMessage,
    GetTask,
    SubscribeToTask,
    CancelTask,
    ListTasks,
    AgentCard,
    Other,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum GatewayOperation {
    Submit,
    Subscribe,
    Get,
    Wait,
    Cancel,
    List,
}

pub enum GatewayEvent<'a> {
    Method(GatewayMethod),
    Agent(&'a str),
    Identity { session: Option<&'a str>, task: Option<&'a str> },
    Routing,
    Local { cell: &'a str },
    Remote { cell: &'a str, zone: &'a str },
    Unavailable,
    ServiceStarted(GatewayOperation),
    ServiceEnded(GatewayOperation),
    ServiceError(&'a GatewayError),
    RpcError(i32),
    RpcSuccess,
    StreamOpened,
    LiveOutput { timing: HopTiming, terminal: bool, trace_id: Option<&'a str> },
    Frame { content: bool },
    ForwardStarted,
    ForwardHeaders(StatusCode),
    ForwardError { timeout: bool },
}

type Callback = dyn Fn(GatewayEvent<'_>) + Send + Sync;

#[derive(Clone, Default)]
pub struct GatewayObserver(Option<Arc<Callback>>);

impl GatewayObserver {
    pub fn new(callback: impl Fn(GatewayEvent<'_>) + Send + Sync + 'static) -> Self {
        Self(Some(Arc::new(callback)))
    }

    pub(crate) fn enabled(&self) -> bool {
        self.0.is_some()
    }

    pub fn emit(&self, event: GatewayEvent<'_>) {
        if let Some(callback) = &self.0 {
            let _ = catch_unwind(AssertUnwindSafe(|| callback(event)));
        }
    }

    pub fn identity(&self, session: Option<&str>, task: Option<&str>) {
        self.emit(GatewayEvent::Identity { session, task });
    }

    pub fn output(&self, event: &FormattedOutputEvent) {
        if self.enabled() && let Some(read_at) = event.read_at_ms {
            self.emit(GatewayEvent::LiveOutput {
                timing: event.hop.timing_at(read_at),
                terminal: matches!(event.body, FormattedOutputBody::Terminal { .. }),
                trace_id: event.hop.trace_id.as_deref(),
            });
        }
    }

    pub async fn resolve(
        &self,
        dispatcher: &CellDispatcher,
        hint: &CellHint,
        hop: Hop,
    ) -> Result<CellDispatch, CellUnavailable> {
        self.emit(GatewayEvent::Routing);
        let result = dispatcher.resolve(hint, hop).await;
        self.emit(match &result {
            Ok(CellDispatch::Local(lease)) => GatewayEvent::Local { cell: lease.cell() },
            Ok(CellDispatch::Remote(remote)) => GatewayEvent::Remote {
                cell: &remote.cell,
                zone: &remote.zone,
            },
            Err(_) => GatewayEvent::Unavailable,
        });
        result
    }

    pub async fn service<Output>(
        &self,
        operation: GatewayOperation,
        future: impl Future<Output = Result<Output, GatewayError>>,
    ) -> Result<Output, GatewayError> {
        self.emit(GatewayEvent::ServiceStarted(operation));
        let result = future.await;
        self.emit(GatewayEvent::ServiceEnded(operation));
        if let Err(error) = &result {
            self.emit(GatewayEvent::ServiceError(error));
        }
        result
    }
}
