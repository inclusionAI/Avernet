//! `BotDeliveryPort` decorator unifying `bcs-cli chat` A2A gray delivery for
//! BOTH non-queued direct chat and queued (`direct_a2a`) managed deliveries.
//!
//! - Group chats, system messages, tasks, and non-gray direct chats call
//!   [`BotDeliveryPort::deliver`] / [`BotDeliveryPort::deliver_on_connection`],
//!   which pass straight through to `inner` untouched.
//! - ONLY `A2aChat` (direct and queued `prepare_direct`) invokes
//!   [`BotDeliveryPort::deliver_cli_chat_a2a_gray`].
//! - Holds a [`Weak`] reference to [`ProviderEventIngestService`] to avoid
//!   creating an `Arc` cycle (`BotDeliveryPort -> ProviderBotEvents ->
//!   BcsMessageFlow -> BotDeliveryPort`).

use std::sync::{Arc, OnceLock, Weak};

use async_trait::async_trait;
use bcs_service_api::{
    BotAbortDeliveryCommand, BotAbortDeliveryResult, BotDeliveryCommand, BotDeliveryPort,
    BotDeliveryResult, BotDeliveryTarget, BotRunContextPort, DirectChatA2aGrayDelivery,
    DirectChatA2aGrayDispatchCommand, DirectChatA2aGrayPort, ProviderEventIngestService,
    ServiceError, ServiceResult,
};

#[derive(Clone)]
pub struct CliChatA2aGrayDeliveryDecorator {
    inner: Arc<dyn BotDeliveryPort>,
    invoker: Arc<dyn DirectChatA2aGrayPort>,
    bot_run_context: Option<Arc<dyn BotRunContextPort>>,
    event_ingest: Arc<OnceLock<Weak<dyn ProviderEventIngestService>>>,
}

impl CliChatA2aGrayDeliveryDecorator {
    pub fn new(
        inner: Arc<dyn BotDeliveryPort>,
        invoker: Arc<dyn DirectChatA2aGrayPort>,
        bot_run_context: Option<Arc<dyn BotRunContextPort>>,
    ) -> Self {
        Self {
            inner,
            invoker,
            bot_run_context,
            event_ingest: Arc::new(OnceLock::new()),
        }
    }

    /// Late-bind the `ProviderEventIngestService` as a `Weak` reference so
    /// service teardown cleanly drops the graph without reference cycles.
    pub fn set_provider_event_ingest(&self, ingest: &Arc<dyn ProviderEventIngestService>) {
        let _ = self.event_ingest.set(Arc::downgrade(ingest));
    }
}

#[async_trait]
impl BotDeliveryPort for CliChatA2aGrayDeliveryDecorator {
    async fn is_available(&self, target: &BotDeliveryTarget) -> bool {
        self.inner.is_available(target).await
    }

    async fn deliver(&self, cmd: BotDeliveryCommand) -> ServiceResult<BotDeliveryResult> {
        self.inner.deliver(cmd).await
    }

    async fn connection_identity(&self, target: &BotDeliveryTarget) -> Option<String> {
        self.inner.connection_identity(target).await
    }

    async fn deliver_on_connection(
        &self,
        cmd: BotDeliveryCommand,
        connection_id: &str,
    ) -> ServiceResult<BotDeliveryResult> {
        self.inner.deliver_on_connection(cmd, connection_id).await
    }

    async fn abort_on_connection(
        &self,
        cmd: BotAbortDeliveryCommand,
        connection_id: &str,
    ) -> ServiceResult<BotAbortDeliveryResult> {
        if let Some(run_id) = cmd.run_id.as_deref() {
            if self.invoker.is_active(run_id).await {
                self.invoker.cancel(run_id).await;
                return Ok(BotAbortDeliveryResult {
                    target_bot_id: cmd.target_bot_id().to_string(),
                    aborted_run_ids: vec![run_id.to_string()],
                });
            }
        }
        self.inner.abort_on_connection(cmd, connection_id).await
    }

    async fn abort(&self, cmd: BotAbortDeliveryCommand) -> ServiceResult<BotAbortDeliveryResult> {
        if let Some(run_id) = cmd.run_id.as_deref() {
            if self.invoker.is_active(run_id).await {
                self.invoker.cancel(run_id).await;
                return Ok(BotAbortDeliveryResult {
                    target_bot_id: cmd.target_bot_id().to_string(),
                    aborted_run_ids: vec![run_id.to_string()],
                });
            }
        }
        self.inner.abort(cmd).await
    }

    async fn deliver_cli_chat_a2a_gray(
        &self,
        cmd: DirectChatA2aGrayDelivery,
    ) -> ServiceResult<BotDeliveryResult> {
        let Some(event_sink) = self.event_ingest.get().and_then(Weak::upgrade) else {
            return Err(ServiceError::InternalError(
                "cli chat A2A gray event ingest is unavailable".to_string(),
            ));
        };
        let target_bot_id = cmd.target_bot_id.clone();
        self.invoker
            .dispatch(DirectChatA2aGrayDispatchCommand {
                run_id: cmd.run_id,
                session_key: cmd.session_key,
                from_bot_id: cmd.from_bot_id,
                target_bot_id: cmd.target_bot_id,
                message: cmd.message,
                timeout_ms: cmd.timeout_ms,
                target: cmd.target,
                event_sink,
                bot_run_context: self.bot_run_context.clone(),
            })
            .await?;
        Ok(BotDeliveryResult {
            target_bot_id,
            delivered: true,
            error: None,
        })
    }
}
