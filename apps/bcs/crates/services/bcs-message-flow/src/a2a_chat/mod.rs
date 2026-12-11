pub mod event_parser;
pub mod run_store;
mod queued;
mod queued_runtime;
mod frame;
use frame::build_chat_send_frame;
use crate::delivery_scene::direct_scene;

use std::sync::Arc;
use std::time::Duration;

use async_trait::async_trait;
use bcs_protocol::{
    BcsFrame, ChannelInfo, ChannelSource, ChatSendParams, ContentBlock, GroupContext,
    MessageContent, RequestFrame,
};
use bcs_service_api::{
    A2aChatCommand, A2aChatOutcome, A2aChatRunService, A2aChatService, A2aRunStatus,
    ActorStatus, AsyncA2aChatAccepted, AsyncA2aChatCommand,
    BotDeliveryCommand, BotDeliveryKind, BotDeliveryPort,
    BotRegistryCoreService, BotRunContext, BotRunContextPort, CallerContext,
    ChatRunCancelCommand, ChatRunCleanupPort,
    ChatRunEventPort, ChatRunQueryCommand,
    ChatRunMetricCount, DeliveryBlockContext, DeliveryBlockReason,
    DeliveryBlockSurface, DeliveryMetricKind, DeliveryMetricTarget,
    DirectChatA2aGrayPort,
    DirectChatClientKind, DirectChatRunEvent,
    DirectChatRunLifecycleHook, DirectChatRunReason, DirectChatRunSnapshotPort,
    MetricsResult, OrganizationCoreService,
    ProviderTransportPreference, RegisteredBot, ServiceError, ServiceResult,
};
use bcs_service_api::port::repo::EdgeGrantRepoPort;
use serde_json::Value;
use tokio::sync::mpsc;

const A2A_DOWNSTREAM_EXECUTION_TIMEOUT_MS: u64 = 2 * 60 * 60 * 1_000;

pub use event_parser::{
    DetachDeliveryCallback, DrainOutcome, classify_detach_delivery_callback,
    drain_chat_event, drain_chat_event_with_mode,
};
pub use run_store::{
    ChatRunCompletionPolicy, ChatRunRecord, ChatRunState, ChatRunStore, MAX_CONTENT_BYTES,
};

#[derive(Clone)]
pub struct A2aChat {
    bot_delivery: Arc<dyn BotDeliveryPort>,
    registry: Arc<dyn BotRegistryCoreService>,
    /// The ONLY friendship predicate for target reachability: a live
    /// active-default-profile edge in `env`, read fallibly. Queued and
    /// direct admission share the same guards — no separate re-judgment.
    edge_grants: Arc<dyn EdgeGrantRepoPort>,
    /// The environment the grants above are scoped to, fixed at
    /// construction by the composition root.
    env: String,
    run_store: Arc<ChatRunStore>,
    chat_run_events: Arc<dyn ChatRunEventPort>,
    chat_run_cleanup: Arc<dyn ChatRunCleanupPort>,
    run_lifecycle_hook: Arc<dyn DirectChatRunLifecycleHook>,
    /// Optional run-context registry. When wired (via `with_bot_run_context`),
    /// each blocking/async chat registers a `BotRunContext` so HTTP-based
    /// provider callbacks against `/bot/events` can authenticate the run.
    /// Left `None` for tests / minimal setups that only target WS bots.
    bot_run_context: Option<Arc<dyn BotRunContextPort>>,
    session_management: Option<Arc<dyn bcs_service_api::SessionManagementService>>,
    queue_owner: Arc<std::sync::OnceLock<std::sync::Weak<crate::BcsMessageFlow>>>,
    default_timeout_ms: u64,
    /// Outbound interceptor chain (security, audit, etc.). Default empty so
    /// existing callers/tests don't need to thread a chain. Bootstrap attaches
    /// the production chain via `with_interceptors`.
    interceptors: Arc<bcs_service_api::interceptor::InterceptorChain>,
    organization: Option<Arc<dyn OrganizationCoreService>>,
    /// Narrow bot-authority hook for the Human→Bot
    /// control judgment (bot-authority plan Task 6.5);
    /// unwired instances fail closed at that judgment.
    bot_authority: Option<Arc<dyn bcs_service_api::port::bot_authority::BotAuthorityPort>>,
    /// Pluggable A2A gray invoker supplied by the composition root.
    cli_chat_a2a_gray_invoker: Option<Arc<dyn DirectChatA2aGrayPort>>,
}

impl A2aChat {
    pub fn new(
        bot_delivery: Arc<dyn BotDeliveryPort>,
        run_store: Arc<ChatRunStore>,
        default_timeout_ms: u64,
        registry: Arc<dyn BotRegistryCoreService>,
        edge_grants: Arc<dyn EdgeGrantRepoPort>,
        env: String,
    ) -> Self {
        Self::new_with_run_ports(
            bot_delivery,
            run_store,
            default_timeout_ms,
            registry,
            edge_grants,
            env,
            Arc::new(NoopChatRunEventPort),
            Arc::new(NoopChatRunCleanupPort),
        )
    }

    pub fn new_with_run_ports(
        bot_delivery: Arc<dyn BotDeliveryPort>,
        run_store: Arc<ChatRunStore>,
        default_timeout_ms: u64,
        registry: Arc<dyn BotRegistryCoreService>,
        edge_grants: Arc<dyn EdgeGrantRepoPort>,
        env: String,
        chat_run_events: Arc<dyn ChatRunEventPort>,
        chat_run_cleanup: Arc<dyn ChatRunCleanupPort>,
    ) -> Self {
        Self {
            bot_delivery,
            registry,
            edge_grants,
            env,
            run_store,
            chat_run_events,
            chat_run_cleanup,
            run_lifecycle_hook: Arc::new(NoopDirectChatRunLifecycleHook),
            bot_run_context: None,
            default_timeout_ms,
            session_management: None, queue_owner: Arc::new(std::sync::OnceLock::new()),
            interceptors: Arc::new(bcs_service_api::interceptor::InterceptorChain::new()),
            organization: None,
            bot_authority: None,
            cli_chat_a2a_gray_invoker: None,
        }
    }

    /// Cancel an active SDK stream when its direct-chat run is cancelled.
    pub fn with_a2a_sdk_invoker(mut self, invoker: Option<Arc<dyn DirectChatA2aGrayPort>>) -> Self {
        self.cli_chat_a2a_gray_invoker = invoker;
        self
    }

    /// Wire the narrow bot-authority hook (Task 6.5).
    pub fn with_bot_authority_hook(
        mut self,
        hook: Option<Arc<dyn bcs_service_api::port::bot_authority::BotAuthorityPort>>,
    ) -> Self {
        self.bot_authority = hook;
        self
    }

    /// Attach the production outbound interceptor chain (security, audit, ...).
    /// Returns Self for builder-style use during bootstrap wiring.
    pub fn with_interceptors(
        mut self,
        interceptors: Arc<bcs_service_api::interceptor::InterceptorChain>,
    ) -> Self {
        self.interceptors = interceptors;
        self
    }

    pub fn run_store(&self) -> Arc<ChatRunStore> {
        self.run_store.clone()
    }

    pub fn with_organization(
        mut self,
        organization: Arc<dyn OrganizationCoreService>,
    ) -> Self {
        self.organization = Some(organization);
        self
    }

    pub fn with_run_lifecycle_hook(
        mut self,
        run_lifecycle_hook: Arc<dyn DirectChatRunLifecycleHook>,
    ) -> Self {
        self.run_lifecycle_hook = run_lifecycle_hook;
        self
    }

    /// Attach a `BotRunContextPort` so each blocking/async chat registers a
    /// run context. Required to make HTTP-based provider `/bot/events`
    /// callbacks work for direct A2A chats; without it the callback will
    /// fail with `run_not_found` and the caller will time out.
    pub fn with_bot_run_context(
        mut self,
        bot_run_context: Arc<dyn BotRunContextPort>,
    ) -> Self {
        self.bot_run_context = Some(bot_run_context);
        self
    }

    /// Register a `BotRunContext` for the upcoming delivery so HTTP-based
    /// provider callbacks (`/bot/events`) can authenticate this run by
    /// `run_id`. No-op when `bot_run_context` is not wired (test setups /
    /// WS-only deployments).
    async fn register_bot_run_context(
        &self,
        run_id: &str,
        target_bot_id: &str,
        session_key: &str,
        timeout_ms: u64,
    ) {
        let Some(ctx) = &self.bot_run_context else {
            return;
        };
        ctx.put_context(BotRunContext {
            run_id: run_id.to_string(),
            bot_id: target_bot_id.to_string(),
            // A2A direct chat has no group; leave empty so `relay_final_chat_event`
            // can short-circuit and we don't accidentally route into an unrelated group.
            group_id: String::new(),
            // `session_key` is always populated by `resolve_session_key` (either
            // caller-supplied or auto-generated like `chat:<run_id[..8]>`).
            // Carrying it through lets workbench subscribers see the final too.
            bcs_session_id: Some(session_key.to_string()),
            deadline_ms: now_ms().saturating_add(timeout_ms),
            terminal: false,
        })
        .await;
    }

    async fn emit_run_lifecycle(
        &self,
        event: DirectChatRunEvent,
        result: MetricsResult,
        client_kind: DirectChatClientKind,
        reason: DirectChatRunReason,
    ) {
        self.run_lifecycle_hook
            .event(event, result, client_kind, reason)
            .await;
    }

    async fn sdk_owns_run(&self, record: &ChatRunRecord) -> bool {
        if record.completion_policy == ChatRunCompletionPolicy::WaitForSdkFinal {
            return true;
        }
        // Older SDK runs used the ordinary wait policy but registered their stream binding.
        if direct_scene(record.client.as_deref()).is_some() && let Some(contexts) = &self.bot_run_context {
            return matches!(contexts.get_provider_transport(&record.run_id).await,
                Some(bcs_service_api::ProviderRunTransport::A2a { .. }));
        }
        false
    }

    async fn mark_run_cancelled(&self, record: &ChatRunRecord) -> bool {
        let cancelled = self.run_store.mark_cancelled(&record.run_id).await;
        if cancelled {
            self.emit_run_lifecycle(
                DirectChatRunEvent::Cancelled, MetricsResult::Success,
                direct_chat_client_kind(record.client.as_deref()), DirectChatRunReason::None,
            ).await;
        }
        cancelled
    }

    async fn fail_run_if_open_with_reason(
        &self,
        run_id: &str,
        error: &str,
        reason: DirectChatRunReason,
    ) -> ServiceResult<bool> {
        let Some(record) = self.run_store.get(run_id).await else {
            return Err(ServiceError::BotNotFound(format!("chat run {run_id}")));
        };
        if record.delivery_id.is_some() { return Ok(false); }
        if record.state.is_terminal() {
            return Ok(false);
        }
        let client_kind = direct_chat_client_kind(record.client.as_deref());
        if record.accumulated_content.is_empty() {
            let changed = self.run_store.mark_failed(run_id, error).await;
            if changed {
                self.emit_run_lifecycle(
                    DirectChatRunEvent::Failed,
                    MetricsResult::Error,
                    client_kind,
                    reason,
                )
                .await;
            }
            Ok(changed)
        } else {
            let changed = self.run_store.mark_completed(run_id, None).await;
            if changed {
                self.emit_run_lifecycle(
                    DirectChatRunEvent::Completed,
                    MetricsResult::Success,
                    client_kind,
                    DirectChatRunReason::None,
                )
                .await;
            }
            Ok(changed)
        }
    }
}

#[derive(Debug, Default)]
struct NoopChatRunEventPort;

#[async_trait]
impl ChatRunEventPort for NoopChatRunEventPort {
    async fn register(
        &self,
        _run_id: String,
        _session_key: String,
        _sender: mpsc::Sender<String>,
        _source: Option<String>,
        _from: Option<String>,
    ) {
    }

    async fn unregister(&self, _run_id: &str) {}
}

#[derive(Debug, Default)]
struct NoopChatRunCleanupPort;

#[async_trait]
impl ChatRunCleanupPort for NoopChatRunCleanupPort {
    async fn unregister(&self, _run_id: &str) {}
}

#[derive(Debug, Default)]
struct NoopDirectChatRunLifecycleHook;

#[async_trait]
impl DirectChatRunLifecycleHook for NoopDirectChatRunLifecycleHook {
    async fn event(
        &self,
        _event: DirectChatRunEvent,
        _result: MetricsResult,
        _client_kind: DirectChatClientKind,
        _reason: DirectChatRunReason,
    ) {
    }
}

#[async_trait]
impl DirectChatRunSnapshotPort for A2aChat {
    async fn direct_chat_run_counts(&self) -> ServiceResult<Vec<ChatRunMetricCount>> {
        Ok(self.run_store.metric_counts().await)
    }
}

#[async_trait]
impl A2aChatRunService for A2aChat {
    async fn start_async_chat(
        &self,
        cmd: AsyncA2aChatCommand,
    ) -> ServiceResult<AsyncA2aChatAccepted> {
        dispatch::validate_message(&cmd.message)?;
        let (response_tx, response_rx) = mpsc::channel::<String>(64);
        let queued = cmd.a2a_test_user.is_none() && self.queue_enabled(&cmd.target_bot_id).await;
        if let Some(selection) = &cmd.a2a_test_user {
            if !matches!(&cmd.caller, CallerContext::Bot(actor) if actor.bot_uuid == selection.caller_bot_id) {
                return Err(ServiceError::Forbidden("A2A test user selection denied".into()));
            }
        }
        if !queued {
        bcs_observability::observe_value("chat.channel.register", self.chat_run_events
            .register(
                cmd.run_id.clone(),
                cmd.session_key.clone(),
                response_tx,
                Some("http-chat-async".to_string()),
                cmd.run_channel_from.clone(),
            )).await;
        bcs_observability::observe_value("chat.context.register", self.register_bot_run_context(&cmd.run_id, &cmd.target_bot_id, &cmd.session_key, cmd.timeout_ms)).await;

        }
        let expires_at_ms = now_ms().saturating_add(cmd.timeout_ms);
        let chat_result = bcs_observability::observe_result("chat.prepare_and_deliver", self
            .chat_with_queue_mode(A2aChatCommand {
                a2a_test_user: cmd.a2a_test_user,
                caller: cmd.caller,
                target_bot_id: cmd.target_bot_id.clone(),
                message: cmd.message,
                from_actor_id: cmd.from_actor_id,
                authenticated_staff_id: cmd.authenticated_staff_id,
                run_id: Some(cmd.run_id.clone()),
                async_mode: true,
                session_key: Some(cmd.session_key.clone()),
                timeout_ms: Some(cmd.timeout_ms),
                client: cmd.client.or_else(|| Some("http-chat-async".to_string())),
                tags: cmd.tags,
                response_mode: cmd.response_mode,
                caller_wait_mode: cmd.caller_wait_mode,
                organization_code: cmd.organization_code,
                provider_bypass_headers: cmd.provider_bypass_headers,
            }, Some(queued))).await;

        let chat_outcome = match chat_result {
            Ok(outcome) => outcome,
            Err(err) => {
                self.chat_run_events.unregister(&cmd.run_id).await;
                return Err(err);
            }
        };

        let stored = self.run_store.try_get(&cmd.run_id).await?;
        let expires_at_ms = stored.as_ref().map_or(expires_at_ms, |r| r.expires_at_ms);
        let managed = stored.as_ref().is_some_and(|r| r.delivery_id.is_some());
        if managed || chat_outcome.status == "completed" {
            self.chat_run_events.unregister(&cmd.run_id).await;
        } else {
            let service = self.clone();
            let run_id = cmd.run_id.clone();
            let timeout_ms = cmd.timeout_ms;
            tokio::spawn(bcs_tracing_api::in_current_log_context(bcs_observability::in_current_context(async move {
                service.drain_async_run(run_id, response_rx, timeout_ms).await;
            })));
        }

        let delivery = if managed {
            let record = stored.ok_or_else(|| queued::invalid("direct run missing"))?;
            self.managed_status(record, None).await?.response.and_then(|v| v.get("delivery").cloned())
        } else { None };
        Ok(AsyncA2aChatAccepted {
            delivery,
            run_id: cmd.run_id,
            bot_uuid: cmd.target_bot_id,
            session_id: cmd.session_key,
            status: chat_outcome.status,
            expires_at_ms,
        })
    }

    async fn get_run(&self, cmd: ChatRunQueryCommand) -> ServiceResult<A2aRunStatus> {
        if cmd.wait_ms == 0 {
            A2aChatService::get_run(self, cmd.caller, &cmd.run_id).await
        } else {
            A2aChatService::wait_run(
                self,
                cmd.caller,
                &cmd.run_id,
                cmd.since_version,
                cmd.wait_ms,
            )
            .await
        }
    }

    async fn cancel_run(&self, cmd: ChatRunCancelCommand) -> ServiceResult<A2aRunStatus> {
        let status = A2aChatService::cancel_run(self, cmd.caller, &cmd.run_id).await?;
        if status.response.as_ref().is_some_and(|p| p["is_terminal"] == true) { self.chat_run_cleanup.unregister(&cmd.run_id).await; }
        Ok(status)
    }
}

#[async_trait]
impl A2aChatService for A2aChat {
    async fn chat(&self, cmd: A2aChatCommand) -> ServiceResult<A2aChatOutcome> {
        self.chat_with_queue_mode(cmd, None).await
    }

    async fn get_run(&self, caller: CallerContext, run_id: &str) -> ServiceResult<A2aRunStatus> {
        let from_bot_id = bot_caller_id(&caller)?;
        let record = self
            .run_store
            .try_get(run_id)
            .await?
            .ok_or_else(|| ServiceError::BotNotFound(format!("chat run {run_id}")))?;
        ensure_run_owner(&record, &from_bot_id)?;
        self.managed_status(record, None).await
    }

    async fn wait_run(
        &self,
        caller: CallerContext,
        run_id: &str,
        since_version: u64,
        wait_ms: u64,
    ) -> ServiceResult<A2aRunStatus> {
        let from_bot_id = bot_caller_id(&caller)?;
        let record = self
            .run_store
            .try_get(run_id)
            .await?
            .ok_or_else(|| ServiceError::BotNotFound(format!("chat run {run_id}")))?;
        ensure_run_owner(&record, &from_bot_id)?;

        if record.delivery_id.is_some() {
            let deadline = tokio::time::Instant::now() + Duration::from_millis(wait_ms.min(30_000));
            loop {
                let current = self.run_store.try_get(run_id).await?.ok_or_else(|| ServiceError::BotNotFound(run_id.into()))?;
                let status = self.managed_status(current, None).await?;
                let payload = status.response.as_ref().ok_or_else(|| ServiceError::InternalError("chat status missing".into()))?;
                if payload["version"].as_u64().unwrap_or(0) > since_version || payload["is_terminal"] == true || tokio::time::Instant::now() >= deadline { return Ok(status); }
                tokio::time::sleep(Duration::from_millis(1_000).min(deadline.saturating_duration_since(tokio::time::Instant::now()))).await;
            }
        }
        let record = if record.version > since_version || record.state.is_terminal() || wait_ms == 0
        {
            record
        } else {
            self.run_store
                .wait_update(run_id, since_version, Duration::from_millis(wait_ms))
                .await
                .ok_or_else(|| ServiceError::BotNotFound(format!("chat run {run_id}")))?
        };
        ensure_run_owner(&record, &from_bot_id)?;
        self.managed_status(record, None).await
    }

    async fn record_run_event(&self, run_id: &str, event_json: &str) -> ServiceResult<bool> {
        let mut record = self
            .run_store
            .get(run_id)
            .await
            .ok_or_else(|| ServiceError::BotNotFound(format!("chat run {run_id}")))?;
        if record.delivery_id.is_some() { return Err(queued::invalid("managed events require scoped delivery handling")); }
        if record.state.is_terminal() {
            return Ok(true);
        }

        let client_kind = direct_chat_client_kind(record.client.as_deref());
        if record.completion_policy == ChatRunCompletionPolicy::DetachDeliveryAck {
            match classify_detach_delivery_callback(event_json) {
                DetachDeliveryCallback::Success => {
                    if self
                        .run_store
                        .mark_detach_delivery_acknowledged(run_id)
                        .await
                    {
                        self.emit_run_lifecycle(
                            DirectChatRunEvent::Running,
                            MetricsResult::Success,
                            client_kind,
                            DirectChatRunReason::None,
                        )
                        .await;
                        // The ack CAS advanced the overlay/DB version. The
                        // local snapshot below is the append's frame base, and
                        // a stale version would make this first frame's delta
                        // be refused as a caller-behind base — re-fetch once.
                        if let Some(refreshed) = self.run_store.get(run_id).await {
                            record = refreshed;
                        }
                    }
                }
                DetachDeliveryCallback::Error(msg) => {
                    let reason = direct_chat_failure_reason(&msg);
                    if self.run_store.mark_failed(run_id, msg).await {
                        self.emit_run_lifecycle(
                            DirectChatRunEvent::Failed,
                            MetricsResult::Error,
                            client_kind,
                            reason,
                        )
                        .await;
                    }
                    return Ok(true);
                }
                DetachDeliveryCallback::Ignored => {}
            }
        }

        let mut accumulated = record.accumulated_content.clone();
        let before = accumulated.clone();
        let terminal = match drain_chat_event_with_mode(
            event_json,
            &mut accumulated,
            record.response_mode,
        ) {
            DrainOutcome::Continue => {
                if self
                    .apply_run_content_change(&record, &before, &accumulated)
                    .await
                    && record.state == ChatRunState::Pending
                {
                    self.emit_run_lifecycle(
                        DirectChatRunEvent::Running,
                        MetricsResult::Success,
                        client_kind,
                        DirectChatRunReason::None,
                    )
                    .await;
                }
                false
            }
            DrainOutcome::Final => {
                self.apply_run_content_change(&record, &before, &accumulated)
                    .await;
                if self.run_store.mark_completed(run_id, None).await {
                    self.emit_run_lifecycle(
                        DirectChatRunEvent::Completed,
                        MetricsResult::Success,
                        client_kind,
                        DirectChatRunReason::None,
                    )
                    .await;
                }
                true
            }
            // A scoped SDK stop can emit its terminal event before cancel_run wins the CAS.
            DrainOutcome::Error(_) if event_parser::is_aborted_event(event_json) && self.sdk_owns_run(&record).await => {
                self.mark_run_cancelled(&record).await;
                true
            }
            DrainOutcome::Error(msg) => {
                let reason = direct_chat_failure_reason(&msg);
                if self.run_store.mark_failed(run_id, msg).await {
                    self.emit_run_lifecycle(
                        DirectChatRunEvent::Failed,
                        MetricsResult::Error,
                        client_kind,
                        reason,
                    )
                    .await;
                }
                true
            }
        };
        Ok(terminal)
    }

    async fn fail_run_if_open(&self, run_id: &str, error: &str) -> ServiceResult<bool> {
        self.fail_run_if_open_with_reason(run_id, error, direct_chat_failure_reason(error))
            .await
    }

    async fn cancel_run(&self, caller: CallerContext, run_id: &str) -> ServiceResult<A2aRunStatus> {
        let from_bot_id = bot_caller_id(&caller)?;
        let record = self
            .run_store
            .try_get(run_id)
            .await?
            .ok_or_else(|| ServiceError::BotNotFound(format!("chat run {run_id}")))?;
        ensure_run_owner(&record, &from_bot_id)?;
        if record.delivery_id.is_some() { return self.cancel_managed(record, &from_bot_id).await; }
        if record.state.is_terminal() {
            return Ok(run_status(&record, Some(false)));
        }
        let sdk_owned = self.sdk_owns_run(&record).await;
        if sdk_owned {
            let scope = bcs_service_api::BotRunScope {
                group_id: String::new(),
                bot_id: record.bot_uuid.clone(),
                session_id: record.session_key.clone(),
            };
            let Some(invoker) = &self.cli_chat_a2a_gray_invoker else {
                return Ok(run_status(&record, Some(false)));
            };
            if !invoker.cancel_scoped(run_id, &scope).await {
                return Ok(run_status(&record, Some(false)));
            }
        }
        let cancelled = self.mark_run_cancelled(&record).await;
        let record = self
            .run_store
            .try_get(run_id)
            .await?
            .ok_or_else(|| ServiceError::BotNotFound(format!("chat run {run_id}")))?;
        let cancelled = cancelled || (sdk_owned && record.state == ChatRunState::Cancelled);
        Ok(run_status(&record, Some(cancelled)))
    }

    async fn cleanup_expired(
        &self,
        now_ms: u64,
        retention_ms: u64,
    ) -> ServiceResult<(Vec<String>, Vec<String>)> {
        // cleanup_expired returns (run_id, client_kind) pairs for both the
        // timed-out-expired and retention-dropped sets, attributed from the
        // records the engine already fetched (no full-table client-kind scan).
        self.recover_managed_runs().await?;
        let (expired, dropped) = self.run_store.cleanup_expired(now_ms, retention_ms).await;
        for (_, client_kind) in &expired {
            self.emit_run_lifecycle(
                DirectChatRunEvent::Expired,
                MetricsResult::Error,
                *client_kind,
                DirectChatRunReason::Timeout,
            )
            .await;
        }
        for (_, client_kind) in &dropped {
            self.emit_run_lifecycle(
                DirectChatRunEvent::Dropped,
                MetricsResult::Success,
                *client_kind,
                DirectChatRunReason::None,
            )
            .await;
        }
        Ok((
            expired.into_iter().map(|(id, _)| id).collect(),
            dropped.into_iter().map(|(id, _)| id).collect(),
        ))
    }
}

impl A2aChat {
    async fn drain_async_run(
        &self,
        run_id: String,
        mut response_rx: mpsc::Receiver<String>,
        timeout_ms: u64,
    ) {
        let timeout_duration = Duration::from_millis(timeout_ms);
        loop {
            match tokio::time::timeout(timeout_duration, response_rx.recv()).await {
                Ok(Some(event_str)) => match self.record_run_event(&run_id, &event_str).await {
                    Ok(true) => break,
                    Ok(false) => {}
                    Err(_) => break,
                },
                Ok(None) => {
                    let _ = self
                        .fail_run_if_open_with_reason(
                            &run_id,
                            "bot channel closed without response",
                            DirectChatRunReason::BotNotConnected,
                        )
                        .await;
                    break;
                }
                Err(_) => {
                    let _ = self
                        .fail_run_if_open_with_reason(
                            &run_id,
                            "timeout",
                            DirectChatRunReason::Timeout,
                        )
                        .await;
                    break;
                }
            }
        }
        self.chat_run_events.unregister(&run_id).await;
    }

    async fn apply_run_content_change(
        &self,
        record: &ChatRunRecord,
        before: &str,
        accumulated: &str,
    ) -> bool {
        // Frame-local merge: `record` is this frame's entry snapshot, so the
        // mutators take it as the append base instead of re-reading the repo
        // (one fetch per frame, not two).
        if let Some(delta) = new_suffix(before, accumulated) {
            self.run_store.append_delta_from_base(record, delta).await
        } else if accumulated != before {
            self.run_store.replace_content_from_base(record, accumulated).await
        } else {
            false
        }
    }

    /// Human→Bot control judgment for acting AS the
    /// source Bot (spec §8 / bot-authority plan Task 6.5).
    /// The legacy `created_by` comparison — including its
    /// `created_by: None → allow` auto-claim — is replaced
    /// by the live management edge: a Bot without an
    /// authorized manager controls nothing, and a failing
    /// authority read is an internal error, never a deny.
    async fn ensure_source_owner(
        &self,
        from_bot_id: &str,
        authenticated_staff_id: Option<&str>,
    ) -> ServiceResult<()> {
        let Some(staff_id) = authenticated_staff_id.filter(|id| !id.is_empty()) else {
            return Ok(());
        };
        let authority = self.bot_authority.as_deref().ok_or_else(|| {
            ServiceError::InternalError("bot authority hook is not wired".into())
        })?;
        match authority.can_manage(staff_id, from_bot_id).await {
            Ok(true) => Ok(()),
            Ok(false) => Err(ServiceError::Unauthorized(format!(
                "User {} does not control bot {}",
                staff_id, from_bot_id
            ))),
            Err(error) => Err(ServiceError::InternalError(format!(
                "bot authority lookup failed: {error}"
            ))),
        }
    }

    async fn ensure_target_reachable(
        &self,
        from_bot_id: &str,
        target_bot_id: &str,
    ) -> ServiceResult<RegisteredBot> {
        let target = self
            .registry
            .get(target_bot_id)
            .await
            .ok_or_else(|| ServiceError::BotNotFound(target_bot_id.to_string()))?;

        if self.registry.collaboration_owner(&[from_bot_id.into(), target_bot_id.into()]).await?.is_some() {
            if target.status == ActorStatus::Hidden {
                return Err(ServiceError::Forbidden("target Bot is hidden".into()));
            }
            return Ok(target);
        }

        if from_bot_id == target_bot_id {
            return Ok(target);
        }

        match target.capabilities.visibility.as_str() {
            "public" => Ok(target),
            // The friendship branch is the live default-profile edge pair
            // read ONLY — fallible, propagated; a storage failure is never
            // a swallow-as-false NotFriends.
            "protected" if self.edge_grants.has_friend_edge(from_bot_id, target_bot_id, &self.env).await? => Ok(target),
            "protected" => Err(ServiceError::NotFriends(vec![target_bot_id.to_string()])),
            // "private" or unknown: friends can still reach, strangers get 404
            _ if self.edge_grants.has_friend_edge(from_bot_id, target_bot_id, &self.env).await? => Ok(target),
            _ => Err(ServiceError::BotNotFound(target_bot_id.to_string())),
        }
    }

    async fn ensure_organization_target_reachable(
        &self,
        from_bot_id: &str,
        target_bot_id: &str,
    ) -> ServiceResult<RegisteredBot> {
        self.registry.collaboration_owner(&[from_bot_id.into(), target_bot_id.into()]).await?;
        let target = self
            .registry
            .get(target_bot_id)
            .await
            .ok_or_else(|| ServiceError::BotNotFound(target_bot_id.to_string()))?;

        match target.capabilities.visibility.as_str() {
            "public" | "protected" => Ok(target),
            _ if self.edge_grants.has_friend_edge(from_bot_id, target_bot_id, &self.env).await? => Ok(target),
            _ => Err(ServiceError::BotNotFound(target_bot_id.to_string())),
        }
    }

    async fn sender_display_name(&self, from_bot_id: &str) -> String {
        self.registry
            .get(from_bot_id)
            .await
            .and_then(|bot| bot.capabilities.name)
            .filter(|name| !name.trim().is_empty())
            .unwrap_or_else(|| from_bot_id.to_string())
    }
}

fn bot_caller_id(caller: &CallerContext) -> ServiceResult<String> {
    match caller {
        CallerContext::Bot(bot) => Ok(bot.bot_uuid.clone()),
        CallerContext::Integration(client) => Ok(client.client_id.clone()),
        _ => Err(ServiceError::Unauthorized(
            "A2A chat requires a bot or integration caller".to_string(),
        )),
    }
}

fn is_detached_wait_mode(mode: Option<&str>) -> bool {
    mode.map(str::trim)
        .is_some_and(|mode| mode.eq_ignore_ascii_case("detached"))
}

fn direct_chat_client_kind(client: Option<&str>) -> DirectChatClientKind {
    run_store::direct_chat_client_kind(client)
}

#[doc(hidden)]
fn direct_chat_failure_reason(error: &str) -> DirectChatRunReason {
    // This is intentionally limited to bot-emitted chat.event error text.
    // Store and transport paths pass typed DirectChatRunReason values.
    let normalized = error.to_ascii_lowercase();
    if is_timeout_text(&normalized) {
        DirectChatRunReason::Timeout
    } else if normalized.contains("bot_not_connected") || normalized.contains("not connected") {
        DirectChatRunReason::BotNotConnected
    } else if normalized.contains("blocked") {
        DirectChatRunReason::Blocked
    } else if normalized.contains("capacity") {
        DirectChatRunReason::StoreCapacity
    } else {
        DirectChatRunReason::InternalError
    }
}

fn direct_chat_service_error_reason(error: &ServiceError) -> DirectChatRunReason {
    match error {
        ServiceError::BotNotConnected(_) => DirectChatRunReason::BotNotConnected,
        ServiceError::Forbidden(message) if message.to_ascii_lowercase().contains("blocked") => {
            DirectChatRunReason::Blocked
        }
        ServiceError::MessageLimitReached(_) => DirectChatRunReason::StoreCapacity,
        ServiceError::InternalError(message) if is_timeout_text(&message.to_ascii_lowercase()) => {
            DirectChatRunReason::Timeout
        }
        _ => DirectChatRunReason::InternalError,
    }
}

fn is_timeout_text(normalized: &str) -> bool {
    normalized.contains("timeout")
        || normalized.contains("timed out")
        || normalized.contains("time out")
}

fn ensure_run_owner(record: &ChatRunRecord, from_bot_id: &str) -> ServiceResult<()> {
    if record.from_bot_id == from_bot_id {
        Ok(())
    } else {
        Err(ServiceError::Unauthorized(format!(
            "chat run {} does not belong to caller",
            record.run_id
        )))
    }
}

fn new_suffix<'a>(prev: &str, current: &'a str) -> Option<&'a str> {
    if current.len() > prev.len() && current.starts_with(prev) {
        Some(&current[prev.len()..])
    } else {
        None
    }
}

fn run_status(record: &ChatRunRecord, cancelled: Option<bool>) -> A2aRunStatus {
    let mut response = serde_json::json!({
        "content": record.accumulated_content,
        "run_id": record.run_id,
        "bot_uuid": record.bot_uuid,
        "from_bot_id": record.from_bot_id,
        "session_id": record.session_key,
        "state": record.state.as_str(),
        "error_message": record.error_message,
        "created_at_ms": record.created_at_ms,
        "updated_at_ms": record.updated_at_ms,
        "completed_at_ms": record.completed_at_ms,
        "expires_at_ms": record.expires_at_ms,
        "version": record.version,
        "content_truncated": record.content_truncated,
        "response_mode": record.response_mode,
        "is_terminal": record.state.is_terminal(),
        "client": record.client,
    });
    if let Some(cancelled) = cancelled {
        response["cancelled"] = Value::Bool(cancelled);
    }
    A2aRunStatus {
        run_id: record.run_id.clone(),
        status: record.state.as_str().to_string(),
        response: Some(response),
    }
}


fn now_ms() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as u64
}

#[cfg(test)]
mod tests;

#[path = "dispatch.rs"]
mod dispatch;
