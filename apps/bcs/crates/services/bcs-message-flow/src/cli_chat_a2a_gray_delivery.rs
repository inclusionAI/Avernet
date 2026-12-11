//! Dispatches selected SDK targets through the ordinary Bot delivery port.
//! The weak event sink avoids a cycle through the message flow and its transport.

use std::sync::{Arc, OnceLock, Weak};

use async_trait::async_trait;
use bcs_protocol::{BcsFrame, ChatSendParams};
use bcs_service_api::{
    BotAbortDeliveryCommand, BotAbortDeliveryResult, BotDeliveryCommand, BotDeliveryKind,
    BotDeliveryPort, BotDeliveryResult, BotDeliveryTarget, BotRunContextPort, BotRunScope,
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

    pub fn set_provider_event_ingest(&self, ingest: &Arc<dyn ProviderEventIngestService>) {
        let _ = self.event_ingest.set(Arc::downgrade(ingest));
    }
}

fn invalid(message: &str) -> ServiceError {
    ServiceError::InvalidOperation {
        message: message.to_owned(),
        request_id: None,
    }
}

#[async_trait]
impl BotDeliveryPort for CliChatA2aGrayDeliveryDecorator {
    async fn is_available(&self, target: &BotDeliveryTarget) -> bool {
        if matches!(target, BotDeliveryTarget::A2aSdk { .. }) {
            return self.bot_run_context.is_some()
                && self.event_ingest.get().and_then(Weak::upgrade).is_some();
        }
        self.inner.is_available(target).await
    }

    async fn deliver(&self, cmd: BotDeliveryCommand) -> ServiceResult<BotDeliveryResult> {
        let BotDeliveryTarget::A2aSdk {
            bot_id,
            provider_id,
            bearer,
            target,
            ..
        } = cmd.target
        else {
            return self.inner.deliver(cmd).await;
        };
        let BcsFrame::Request(request) = cmd.frame else {
            return Err(invalid("A2A delivery requires a request frame"));
        };
        if cmd.delivery_kind != BotDeliveryKind::Send || request.method != "chat.send" {
            return Ok(BotDeliveryResult {
                target_bot_id: bot_id.clone(),
                delivered: false,
                error: Some(ServiceError::BotMethodUnsupported {
                    bot_id,
                    method: request.method,
                }),
            });
        }
        let params: ChatSendParams = serde_json::from_value(
            request
                .params
                .ok_or_else(|| invalid("missing A2A chat.send parameters"))?,
        )?;
        let rejected = |message: &str| BotDeliveryResult {
            target_bot_id: bot_id.clone(),
            delivered: false,
            error: Some(invalid(message)),
        };
        if !params.attachments.is_empty() {
            return Ok(rejected("A2A nontext attachments unsupported"));
        }
        let mut text_parts = Vec::with_capacity(params.message.content.len());
        for block in params.message.content {
            if block.block_type != "text" || block.url.is_some() {
                return Ok(rejected("A2A nontext input unsupported"));
            }
            let Some(text) = block.text else {
                return Ok(rejected("A2A text block missing text"));
            };
            text_parts.push(text);
        }
        if text_parts.is_empty() {
            return Ok(rejected("A2A message has no text parts"));
        }
        let contexts = self
            .bot_run_context
            .as_ref()
            .ok_or_else(|| invalid("A2A run context unavailable"))?;
        let context = contexts
            .get_context(&cmd.run_id)
            .await
            .ok_or_else(|| invalid("A2A run not registered"))?;
        let session = params.bcs_session_id.unwrap_or(params.session_key);
        // Direct chat uses the session ID in the legacy wire group field. Only
        // the registered run determines the actual group of ingested events.
        let wire_group = if context.group_id.is_empty() {
            &session
        } else {
            &context.group_id
        };
        if session.is_empty()
            || context.run_id != cmd.run_id
            || context.bot_id != bot_id
            || context.terminal
            || context.bcs_session_id.as_deref() != Some(&session)
            || *wire_group != params.bcs_group_id
        {
            return Err(invalid("A2A run scope mismatch"));
        }
        if context.deadline_ms <= bcs_protocol::now_ms() {
            return Err(invalid("A2A run expired"));
        }
        let event_sink = self
            .event_ingest
            .get()
            .and_then(Weak::upgrade)
            .ok_or_else(|| invalid("A2A event ingest unavailable"))?;
        self.invoker
            .dispatch(DirectChatA2aGrayDispatchCommand {
                run_id: cmd.run_id,
                session_key: session,
                from_bot_id: params
                    .session_context
                    .from_bot_id
                    .filter(|id| !id.starts_with("human_") && id != "system")
                    .unwrap_or_default(),
                target_bot_id: bot_id.clone(),
                provider_id,
                bearer,
                test_user: cmd.a2a_test_user,
                group_id: context.group_id,
                text_parts,
                to_bot_tags: params.tags,
                timeout_ms: params.timeout_ms,
                deadline_ms: context.deadline_ms,
                target,
                event_sink,
                bot_run_context: Some(contexts.clone()),
            })
            .await?;
        Ok(BotDeliveryResult {
            target_bot_id: bot_id,
            delivered: true,
            error: None,
        })
    }

    async fn connection_identity(&self, target: &BotDeliveryTarget) -> Option<String> {
        if matches!(target, BotDeliveryTarget::A2aSdk { .. }) {
            return None;
        }
        self.inner.connection_identity(target).await
    }

    async fn deliver_on_connection(
        &self,
        cmd: BotDeliveryCommand,
        connection_id: &str,
    ) -> ServiceResult<BotDeliveryResult> {
        if matches!(cmd.target, BotDeliveryTarget::A2aSdk { .. }) {
            return Err(invalid("A2A delivery cannot be pinned to a connection"));
        }
        self.inner.deliver_on_connection(cmd, connection_id).await
    }

    async fn abort_on_connection(
        &self,
        cmd: BotAbortDeliveryCommand,
        connection_id: &str,
    ) -> ServiceResult<BotAbortDeliveryResult> {
        if matches!(cmd.target, BotDeliveryTarget::A2aSdk { .. }) {
            return Err(invalid("A2A abort cannot be pinned to a connection"));
        }
        self.inner.abort_on_connection(cmd, connection_id).await
    }

    async fn abort(&self, cmd: BotAbortDeliveryCommand) -> ServiceResult<BotAbortDeliveryResult> {
        let BotDeliveryTarget::A2aSdk { bot_id, .. } = cmd.target else {
            return self.inner.abort(cmd).await;
        };
        let run_id = cmd
            .run_id
            .ok_or_else(|| invalid("A2A abort requires an exact run"))?;
        let scope = BotRunScope {
            bot_id: bot_id.clone(),
            group_id: cmd.group_id,
            session_id: cmd.session_id,
        };
        if !self.invoker.cancel_scoped(&run_id, &scope).await {
            return Err(invalid("A2A run cancellation unconfirmed"));
        }
        Ok(BotAbortDeliveryResult {
            target_bot_id: bot_id,
            aborted_run_ids: vec![run_id],
        })
    }
}
