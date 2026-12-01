//! Strict group operations over dev's target-aware core and frozen mode directory.
use crate::{
    DistGateway,
    error::{admit_error, core_error},
    identity::*,
    invalid, scope_of, submit, subscribe, wait,
};
use async_trait::async_trait;
use bcs_dist_model::*;
use bcs_service_api::{
    application::dist_gateway::*,
    core::dist_gateway::*,
    port::repo::distributed::{
        group_listing::*,
        group_round::{GroupRoundOperation, RoundBudgetProfile},
    },
};
use futures::StreamExt;
use std::{sync::Arc, time::Duration};

pub struct GroupGateway {
    gateway: Arc<DistGateway>,
    policy: Arc<dyn GroupGrantService>,
    listing: Arc<dyn GroupListingPort>,
    shard: ShardId,
}
impl GroupGateway {
    pub fn new(
        gateway: Arc<DistGateway>,
        policy: Arc<dyn GroupGrantService>,
        listing: Arc<dyn GroupListingPort>,
        shard: ShardId,
    ) -> Self {
        Self {
            gateway,
            policy,
            listing,
            shard,
        }
    }
    async fn guard(
        &self,
        caller: &GatewayCaller,
        target: &SessionTarget,
        tid: &Tid,
        op: GroupRoundOperation,
    ) -> Result<TaskScope, GatewayError> {
        let scope = scope_of(caller)?;
        let group = group_of(target)?;
        let sid = session_of_task(tid)?;
        strict_sid(&sid)?;
        self.gateway.check_target(&scope, &sid, target).await?;
        if self.policy.grants(caller, group).await.allows(op) {
            Ok(scope)
        } else {
            Err(GatewayError::AccessDenied)
        }
    }
}
fn group_of(target: &SessionTarget) -> Result<&GroupId, GatewayError> {
    match target {
        SessionTarget::Group { group } if !group.0.is_empty() => Ok(group),
        _ => Err(GatewayError::NotFound),
    }
}
fn strict_sid(sid: &Sid) -> Result<(), GatewayError> {
    if CreationSource::of_sid(sid) == Some(CreationSource::GroupA2a) {
        Ok(())
    } else {
        Err(GatewayError::NotFound)
    }
}
#[async_trait]
impl GroupGatewayService for GroupGateway {
    async fn group_send(
        &self,
        caller: &GatewayCaller,
        mut request: SubmitInput,
        wait: Duration,
    ) -> Result<GroupSendReceipt, GatewayError> {
        let received_at = (self.gateway.now)();
        let scope = scope_of(caller)?;
        let group = group_of(&request.target)?;
        check_request_id(&request.message_id)?;
        let grants = self.policy.grants(caller, group).await;
        let new = grants.allows(GroupRoundOperation::New);
        if !new && !grants.read {
            return Err(GatewayError::AccessDenied);
        }
        if request.task.is_some() || request.interaction.is_some() {
            return Err(invalid("group_interaction_unsupported"));
        }
        let sid = match &request.session {
            Some(sid) => {
                strict_sid(sid)?;
                self.gateway
                    .check_target(&scope, sid, &request.target)
                    .await?;
                sid.clone()
            }
            None => group_session_id(&scope, group, &request.message_id, self.shard.0),
        };
        let tid = group_task_id(&sid, &request.message_id);
        let input_id = group_user_input_id(&scope, group, &request.message_id);
        let business_digest = content_digest(
            &serde_json::json!({"kind":"group_start:v2","context":request.session,"content":request.content}),
        );
        let original = self
            .gateway
            .core
            .lookup_group_start(&scope, group, &input_id)
            .await
            .map_err(core_error)?;
        let mut create_session = None;
        let mut first_wait = None;
        match original {
            GroupStartLookup::Accepted(receipt, millis) => {
                if !grants.read {
                    return Err(GatewayError::AccessDenied);
                }
                if receipt.sid != sid
                    || receipt.tid != tid
                    || receipt.business_digest != business_digest
                    || receipt.input_id != input_id
                {
                    return Err(GatewayError::Conflict);
                }
                let original_wait = millis.map(Duration::from_millis).unwrap_or(wait);
                if !new {
                    return Ok(GroupSendReceipt { receipt, wait: original_wait });
                }
                first_wait = Some(original_wait);
            }
            GroupStartLookup::Expired if grants.read => return Err(invalid("group_round_expired")),
            GroupStartLookup::Expired => return Err(GatewayError::AccessDenied),
            GroupStartLookup::Prepared | GroupStartLookup::Absent => {
                if !new {
                    return Err(GatewayError::AccessDenied);
                }
                self.gateway
                    .directory
                    .authorize(&scope, &request.target)
                    .await
                    .map_err(submit::directory_error)?;
                if request.session.is_none() {
                    match self.gateway.core.session_target(&scope, &sid).await {
                        Ok(frozen) if frozen == request.target => {}
                        Ok(_) => return Err(GatewayError::NotFound),
                        Err(DistGatewayCoreError::NotFound) => {
                            create_session = Some(
                                submit::new_spec(&self.gateway, &scope, &request.target).await?,
                            );
                        }
                        Err(e) => return Err(core_error(e)),
                    }
                }
            }
        }
        // Only client semantics affect the request fingerprint. Store the
        // server's resolved default separately in the first bound row.
        if let Payload::Inline(serde_json::Value::Object(fields)) = &mut request.content {
            fields.insert("effective_wait_ms".into(), u64::try_from(wait.as_millis()).unwrap_or(u64::MAX).into());
        }
        let command = AdmitTaskCommand {
            received_at: Some(received_at),
            input: InputEnvelope {
                schema_version: 1,
                sid,
                tid,
                input_id,
                business_digest,
                body: InputBody::User {
                    payload: request.content,
                },
            },
            create_session,
            start_task: true,
        };
        let receipt = self.gateway
            .core
            .admit(&scope, command)
            .await
            .map(|r| r.0)
            .map_err(|e| admit_error(e, &request.message_id))?;
        // A concurrent winner can have frozen another default between
        // lookup and bind. Only the accepted row can answer that race.
        let wait = match first_wait {
            Some(original) => original,
            None => match self.gateway.core.lookup_group_start(&scope, group, &receipt.input_id).await.map_err(core_error)? {
                GroupStartLookup::Accepted(original, millis) if original == receipt => millis.map(Duration::from_millis).unwrap_or(wait),
                _ => return Err(GatewayError::OutcomeUnknown { request_id: request.message_id }),
            },
        };
        Ok(GroupSendReceipt { receipt, wait })
    }
    async fn get_task(
        &self,
        caller: &GatewayCaller,
        group: &GroupId,
        tid: &Tid,
    ) -> Result<TaskView, GatewayError> {
        let scope = self
            .guard(
                caller,
                &SessionTarget::Group {
                    group: group.clone(),
                },
                tid,
                GroupRoundOperation::Read,
            )
            .await?;
        self.gateway
            .core
            .restore_task(&scope, tid)
            .await
            .map(|cut| cut.view)
            .map_err(core_error)
    }
    async fn subscribe(
        &self,
        caller: &GatewayCaller,
        request: SubscribeTask,
    ) -> Result<TaskSubscription, GatewayError> {
        self.guard(
            caller,
            &request.target,
            &request.tid,
            GroupRoundOperation::Subscribe,
        )
        .await?;
        let group = group_of(&request.target)?.clone();
        let items = subscribe::subscribe(&self.gateway, caller, request).await?;
        Ok(futures::stream::unfold(
            Guarded {
                items,
                group,
                caller: caller.clone(),
                policy: self.policy.clone(),
                recheck: Duration::from_secs(1),
                closed: false,
            },
            guard_step,
        )
        .boxed())
    }
    async fn cancel(
        &self,
        caller: &GatewayCaller,
        request: CancelTask,
    ) -> Result<AdmissionReceipt, GatewayError> {
        self.guard(
            caller,
            &request.target,
            &request.tid,
            GroupRoundOperation::Cancel,
        )
        .await?;
        submit::cancel(&self.gateway, caller, request).await
    }
    async fn group_wait_task(
        &self,
        caller: &GatewayCaller,
        request: WaitTask,
    ) -> Result<(TaskView, bool), GatewayError> {
        let target = request.target.clone();
        let tid = request.tid.clone();
        let scope = self
            .guard(caller, &target, &tid, GroupRoundOperation::Read)
            .await?;
        let result = wait::wait_view(&self.gateway, &scope, request).await?;
        self.guard(caller, &target, &tid, GroupRoundOperation::Read)
            .await?;
        Ok(result)
    }
    async fn group_list_tasks(
        &self,
        caller: &GatewayCaller,
        request: GroupTaskList,
    ) -> Result<GroupIndexPage, GatewayError> {
        let scope = scope_of(caller)?;
        if !self.policy.grants(caller, &request.group).await.read {
            return Err(GatewayError::AccessDenied);
        }
        // The candidate profile bound is a maximum, never silently raised or
        // shrunk-to-fit: a page above it is refused as invalid input.
        if request.limit.get() > RoundBudgetProfile::v1().max_page_rows {
            return Err(invalid("page_size_budget"));
        }
        let limit = request.limit;
        let query = GroupIndexQuery {
            statuses: request.statuses.clone(),
            limit,
            load_rows: request.include_artifacts,
        };
        let page = match &request.cursor {
            None => {
                self.listing
                    .first_page(&scope, &request.group, &query)
                    .await
            }
            Some(token) => {
                self.listing
                    .continue_page(
                        &scope,
                        &request.group,
                        token,
                        &request.statuses,
                        request.include_artifacts,
                    )
                    .await
            }
        }
        .map_err(group_listing_error)?;
        Ok(page)
    }
}
/// The revalidating wrapper of a group subscription: between items, and at
/// bounded intervals while no item arrives, the current grants are re-checked.
/// A revoked grant transitions the stream to closed: it emits exactly one
/// terminal error item and never polls the guarded feed again — the inner
/// subscription is dropped with the state, and no stopped feed can hold a
/// revoked subscription open.
struct Guarded {
    items: TaskSubscription,
    policy: Arc<dyn GroupGrantService>,
    caller: GatewayCaller,
    group: GroupId,
    recheck: Duration,
    closed: bool,
}

/// The fresh grant check of an open group subscription: owns its borrow of
/// nothing guarded, so a stopped feed can never hold a revoked subscription.
async fn revoked(
    policy: Arc<dyn GroupGrantService>,
    caller: &GatewayCaller,
    group: &GroupId,
) -> bool {
    let grants = policy.grants(caller, group).await;
    !grants.allows(GroupRoundOperation::Subscribe)
}

type GuardedStep = Option<(Result<TaskStreamItem, GatewayError>, Guarded)>;

async fn guard_step(mut guarded: Guarded) -> GuardedStep {
    // Closed after the terminal refusal: exactly one error item, then this
    // unfold ends and the guarded subscription drops.
    if guarded.closed {
        return None;
    }
    loop {
        let policy = guarded.policy.clone();
        let caller = guarded.caller.clone();
        let group = guarded.group.clone();
        // Every wait is bounded: a feed that stopped delivering can never
        // hold a revoked subscription open.
        match tokio::time::timeout(guarded.recheck, guarded.items.next()).await {
            Err(_) => {
                if revoked(policy, &caller, &group).await {
                    guarded.closed = true;
                    return Some((Err(GatewayError::AccessDenied), guarded));
                }
            }
            Ok(Some(item)) => {
                if revoked(policy, &caller, &group).await {
                    guarded.closed = true;
                    return Some((Err(GatewayError::AccessDenied), guarded));
                }
                return Some((item, guarded));
            }
            // The inner stream ended: the whole subscription ends.
            Ok(None) => return None,
        }
    }
}

/// Read errors of the group public index: invalid cursor discipline answers
/// as invalid input, a released or unavailable cut as a named dependency the
/// caller may retry from a fresh first page; the codes stay machine-stable
/// for the adapter's HTTP mapping.
pub(crate) fn group_listing_error(
    error: bcs_service_api::port::repo::distributed::common::StoreError,
) -> GatewayError {
    use bcs_service_api::port::repo::distributed::common::StoreError;
    match error {
        StoreError::Invalid { code } => invalid(&code),
        StoreError::NotApplied { code } => GatewayError::Unavailable { code },
        StoreError::OutcomeUnknown { .. } => GatewayError::Unavailable {
            code: "group_listing_outcome_unknown".to_owned(),
        },
        StoreError::UnsupportedFormat { format } => {
            invalid(&format!("unsupported_cut_format_{format}"))
        }
    }
}
