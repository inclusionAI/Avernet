//! Group-only host resolution. An AgentId-only registry is not authority for a group operation.
use super::*;
use bcs_service_api::port::{
    dist_group_agent::*,
    repo::distributed::{group_round::RoundBudgetProfile, node_history::PinnedHistory},
};

pub const QUERY_BY_REQUEST_EXT: &str = "urn:avernet:a2a:query-by-request:1";
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum GroupOperation {
    Start,
    Query(RemoteQuery),
    Cancel(RemoteTaskRef),
}
#[async_trait]
pub trait GroupAgentResolver: Send + Sync {
    /// Confirm current grants, isolated memory, exact binding version and remote
    /// identity before returning a route. No fallback to an agent-only lookup.
    async fn resolve(
        &self,
        authority: &GroupCallAuthority,
        operation: &GroupOperation,
    ) -> Result<ResolvedAgent, String>;
}
pub struct A2aGroupAgentClient {
    resolver: Arc<dyn GroupAgentResolver>,
    guard: OutboundUrlGuard,
    grpc: Option<GrpcMeshConfig>,
}
impl A2aGroupAgentClient {
    pub fn new(
        resolver: Arc<dyn GroupAgentResolver>,
        guard: OutboundUrlGuard,
        grpc: Option<GrpcMeshConfig>,
    ) -> Self {
        Self {
            resolver,
            guard,
            grpc,
        }
    }
    async fn resolved(
        &self,
        authority: &GroupCallAuthority,
        op: &GroupOperation,
    ) -> Result<(BindingClient, (bool, bool), A2aUpdateMode), String> {
        let route = self.resolver.resolve(authority, op).await?;
        if matches!(op, GroupOperation::Query(RemoteQuery::ByRequest(_)))
            && !(route.interface.binding == A2aBinding::JsonRpc
                && route
                    .extensions
                    .iter()
                    .any(|uri| uri == QUERY_BY_REQUEST_EXT))
        {
            return Err("request_index_unsupported".into());
        }
        A2aDistAgentClient::build_client(&route, &self.guard, self.grpc.as_ref()).await
    }
    async fn lookup(&self, authority: &GroupCallAuthority, query: RemoteQuery) -> QueryOutcome {
        if !match &query {
            RemoteQuery::ByTask(_) => authority.binding.query_by_task,
            RemoteQuery::ByRequest(id) => {
                authority.binding.query_by_request
                    && id.0 == format!("{}:start", authority.dispatch.0)
            }
        } {
            return QueryOutcome::Unsupported;
        }
        let (client, _, _) = match self
            .resolved(authority, &GroupOperation::Query(query.clone()))
            .await
        {
            Ok(c) => c,
            Err(code) if code == "request_index_unsupported" => return QueryOutcome::Unsupported,
            Err(code) => return QueryOutcome::Unavailable { code },
        };
        match query {
            RemoteQuery::ByTask(remote) => {
                read_exact(&client, &remote.task_id, Some(&remote)).await
            }
            RemoteQuery::ByRequest(id) => {
                let BindingClient::JsonRpc(rpc) = client else {
                    return QueryOutcome::Unsupported;
                };
                let id = match rpc.task_id_by_request(&id.0).await {
                    Ok(id) => id,
                    Err(e) => return read_error(e),
                };
                // Fetching the indexed task is a distinct operation; re-resolve
                // with its exact identity before accessing a task's contents.
                let key = RemoteTaskRef {
                    task_id: id.clone(),
                    context_id: None,
                };
                match self
                    .resolved(authority, &GroupOperation::Query(RemoteQuery::ByTask(key)))
                    .await
                {
                    Ok((client, _, _)) => read_exact(&client, &id, None).await,
                    Err(code) => QueryOutcome::Unavailable { code },
                }
            }
        }
    }
}
fn read_error(error: A2AError) -> QueryOutcome {
    if error.code == a2a::error_code::TASK_NOT_FOUND {
        QueryOutcome::NotFound
    } else {
        QueryOutcome::Unavailable {
            code: code_of(&error),
        }
    }
}
async fn read_exact(
    client: &BindingClient,
    id: &str,
    expected: Option<&RemoteTaskRef>,
) -> QueryOutcome {
    match A2aDistAgentClient::task(client, id).await {
        Ok(task) => {
            let remote = events::remote_of(&task.id, &task.context_id);
            if remote.task_id != id || expected.is_some_and(|r| r != &remote) {
                return QueryOutcome::Unavailable {
                    code: "remote_task_mismatch".into(),
                };
            }
            QueryOutcome::Found {
                remote,
                status: events::status_of(&task.status.state),
                snapshot: Payload::Inline(events::task_event(&task).1),
            }
        }
        Err(e) => read_error(e),
    }
}
/// Serialize only user parts, predecessor products and this node's pinned history.
/// Never forward gateway metadata or the internal dispatch envelope.
fn normalize(
    authority: &GroupCallAuthority,
    request: &mut StableSendRequest,
    history: PinnedHistory,
) -> Result<(), &'static str> {
    if request.request_id.0 != format!("{}:start", authority.dispatch.0)
        || request.context_id != Some(format!("fsm-node:{}", request.request_id.0))
    {
        return Err("group_request_identity");
    }
    let Payload::Inline(value) = &request.payload else {
        return Err("request_by_reference");
    };
    if value["schema_version"] != 1
        || value["generation"] != authority.binding.round.generation.get()
        || value["attempt"] != authority.attempt
        || value["node"] != authority.binding.source.0
    {
        return Err("group_request_identity");
    }
    let input: Vec<RoundPart> =
        serde_json::from_value(value["parts"].clone()).map_err(|_| "group_parts_invalid")?;
    if input.is_empty() {
        return Err("group_parts_invalid");
    }
    let mut parts: Vec<Value> = input
        .into_iter()
        .map(|p| match p {
            RoundPart::Text { text } => json!({"text":text}),
            RoundPart::Data { data } => json!({"data":data}),
        })
        .collect();
    let mut products = serde_json::Map::new();
    for (node, data) in value["upstream"]
        .as_object()
        .ok_or("upstream_product_invalid")?
    {
        let Payload::Inline(content) =
            serde_json::from_value(data.clone()).map_err(|_| "upstream_product_invalid")?
        else {
            return Err("request_by_reference");
        };
        products.insert(
            node.clone(),
            predecessor_product(&content).ok_or("upstream_product_invalid")?,
        );
    }
    if !products.is_empty() {
        parts.push(json!({"data":{"upstream":products}}));
    }
    if history
        .entries
        .iter()
        .any(|entry| matches!(entry.entry.content, Payload::Ref(_)))
    {
        return Err("request_by_reference");
    }
    parts.push(json!({"data":{"nodeHistory":history}}));
    request.payload = Payload::Inline(json!({"parts":parts}));
    Ok(())
}
#[async_trait]
impl DistGroupAgentClientPort for A2aGroupAgentClient {
    async fn start(
        &self,
        authority: &GroupCallAuthority,
        mut request: StableSendRequest,
        history: PinnedHistory,
    ) -> SendOutcome {
        if let Err(code) = normalize(authority, &mut request, history) {
            return SendOutcome::Rejected { code: code.into() };
        }
        let (client, tools, mode) = match self.resolved(authority, &GroupOperation::Start).await {
            Ok(c) => c,
            Err(code) => return SendOutcome::NotSent { code },
        };
        let fits = build_message(None, &request, mode == A2aUpdateMode::Poll)
            .ok()
            .and_then(|m| serde_json::to_vec(&m).ok())
            .is_some_and(|wire| wire.len() <= RoundBudgetProfile::v1().inbound_bytes);
        if !fits {
            return SendOutcome::Rejected {
                code: "group_input_budget".into(),
            };
        }
        A2aDistAgentClient::send_resolved(client, tools, mode, None, &request, AcceptedEvents::InitialTask).await
    }
    async fn query(&self, authority: &GroupCallAuthority, query: RemoteQuery) -> QueryOutcome {
        self.lookup(authority, query).await
    }
    async fn cancel(
        &self,
        authority: &GroupCallAuthority,
        remote: &RemoteTaskRef,
        _: RequestId,
    ) -> CancelOutcome {
        let (client, _, _) = match self
            .resolved(authority, &GroupOperation::Cancel(remote.clone()))
            .await
        {
            Ok(c) => c,
            Err(code) => return CancelOutcome::OutcomeUnknown { code },
        };
        let Ok(req) = serde_json::from_value(json!({"id":remote.task_id})) else {
            return CancelOutcome::Rejected {
                code: "task_id_invalid".into(),
            };
        };
        match client.cancel_task(&req).await {
            Ok(task) if events::remote_of(&task.id, &task.context_id) != *remote => {
                CancelOutcome::OutcomeUnknown {
                    code: "remote_task_mismatch".into(),
                }
            }
            Ok(task) => match finished(&task.status.state) {
                Some(FinalDispatchOutcome::Canceled) => CancelOutcome::ConfirmedCanceled,
                Some(other) => CancelOutcome::AlreadyFinished(other),
                None => CancelOutcome::RequestAccepted,
            },
            Err(e) if e.code == a2a::error_code::TASK_NOT_CANCELABLE => match self
                .lookup(authority, RemoteQuery::ByTask(remote.clone()))
                .await
            {
                QueryOutcome::Found { status, .. } => match status {
                    TaskStatus::Canceled => CancelOutcome::ConfirmedCanceled,
                    TaskStatus::Failed | TaskStatus::Rejected => {
                        CancelOutcome::AlreadyFinished(FinalDispatchOutcome::Failed)
                    }
                    TaskStatus::Completed => {
                        CancelOutcome::AlreadyFinished(FinalDispatchOutcome::Completed)
                    }
                    _ => CancelOutcome::Rejected {
                        code: "task_not_cancelable".into(),
                    },
                },
                _ => CancelOutcome::OutcomeUnknown {
                    code: "cancel_not_confirmed".into(),
                },
            },
            Err(e) => match classify(&e) {
                SendFailure::Rejected(code) => CancelOutcome::Rejected { code },
                SendFailure::NotSent(code) | SendFailure::Unknown(code) => {
                    CancelOutcome::OutcomeUnknown { code }
                }
            },
        }
    }
}
