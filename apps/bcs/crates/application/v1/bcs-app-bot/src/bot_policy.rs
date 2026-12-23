//! Dedicated Owner-only public-group policy use cases.
//!
//! Every request resolves the authenticated Human, validates the full Bot
//! ID, and consults the shared authority hook exactly once (`require_owner`)
//! — including a GET that already finds a materialized policy, so an
//! opened-panel authorization result is never reused. A deny distinguishes a
//! missing Bot (404 `bot_not_found`), a Human target (400
//! `invalid_bot_kind`), and a present Bot the caller does not own (403), using
//! the registry's registered-Bot set (live and cold registrations) rather
//! than the hot-only governance snapshot.
//!
//! The storage read is an authenticated GET (`ensure`: seeds once) and the
//! write is an authenticated PATCH (`save`: writes the explicit value). The
//! projection carries only the full Bot ID and the saved boolean.

use std::sync::Arc;

use async_trait::async_trait;
use bcs_service_api::application::v1::bot_policy::{
    BotPolicyService, BotPolicyView, GetBotPolicy, PatchBotPolicy,
};
use bcs_service_api::application::v1::{
    ApplicationError, AuthenticatedCaller, require_authenticated_user,
};
use bcs_service_api::core::bot_policy::BotPolicyCoreService;
use bcs_service_api::port::bot_authority::BotAuthorityPort;
use bcs_service_api::types::bot_policy::{PolicyChange, PolicyWrite};
use bcs_service_api::{ActorKind, BotRegistryCoreService, ServiceError};

pub struct BotPolicyServiceImpl {
    registry: Arc<dyn BotRegistryCoreService>,
    authority: Arc<dyn BotAuthorityPort>,
    policy: Arc<dyn BotPolicyCoreService>,
}

impl BotPolicyServiceImpl {
    pub fn new(
        registry: Arc<dyn BotRegistryCoreService>,
        authority: Arc<dyn BotAuthorityPort>,
        policy: Arc<dyn BotPolicyCoreService>,
    ) -> Self {
        Self {
            registry,
            authority,
            policy,
        }
    }

    fn validate_bot_id(bot_id: &str) -> Result<(), ApplicationError> {
        if bot_id.trim().is_empty() {
            return Err(ApplicationError::invalid(
                "invalid_request",
                "bot_id must not be empty",
            ));
        }
        Ok(())
    }

    /// The single authority consultation shared by GET and PATCH.
    ///
    /// A strict deny is classified against the registry: an ID with no live
    /// or cold registration is a missing Bot (or a Human target), while a
    /// registered Bot the caller does not own stays a 403. Any other
    /// authority failure (storage, integrity) propagates as a server error.
    async fn authorize_owner(
        &self,
        user_id: &str,
        bot_id: &str,
    ) -> Result<(), ApplicationError> {
        let owner = self.authority.require_owner(user_id, bot_id).await;
        if matches!(&owner, Err(ServiceError::Forbidden(_))) {
            let live = self
                .registry
                .registered_bot_ids(&[bot_id.to_owned()])
                .await
                .map_err(map_service_error)?;
            if !live.contains(bot_id) {
                if self
                    .registry
                    .try_get(bot_id)
                    .await
                    .map_err(map_service_error)?
                    .is_some_and(|bot| bot.actor_kind == ActorKind::Human)
                {
                    return Err(ApplicationError::invalid(
                        "invalid_bot_kind",
                        "Physical Bot required",
                    ));
                }
                return Err(ApplicationError::not_found(
                    "bot_not_found",
                    "Bot not found",
                ));
            }
        }
        owner.map_err(crate::map_authority_error)
    }

    async fn apply(
        &self,
        caller: &AuthenticatedCaller,
        bot_id: &str,
        requested: Option<bool>,
    ) -> Result<BotPolicyView, ApplicationError> {
        let user_id = require_authenticated_user(caller)?.id.clone();
        Self::validate_bot_id(bot_id)?;
        // Snapshot before (not after) the single owner check: a replacement
        // registration must never inherit an in-flight authorization.
        let epoch = self.policy.registration_epoch(bot_id).await.map_err(map_service_error)?;
        self.authorize_owner(&user_id, bot_id).await?;
        let result = match requested {
            // GET: authenticated read semantics, seeding a missing policy
            // once from the stored registration visibility.
            None => self.policy.ensure_at(bot_id, epoch).await,
            // PATCH: authenticated write semantics, recording the verified
            // Human for audit and never reinitializing the row.
            Some(value) => {
                self.policy
                    .save_at(&PolicyChange {
                        id: bot_id.to_owned(),
                        actor: user_id,
                        value,
                    }, epoch)
                    .await
            }
        }
        .map_err(map_service_error)?;
        match result {
            PolicyWrite::Saved(allow_public_workflow_usage) => Ok(BotPolicyView {
                bot_id: bot_id.to_owned(),
                allow_public_workflow_usage,
            }),
            PolicyWrite::Missing => Err(ApplicationError::not_found(
                "bot_not_found",
                "Bot not found",
            )),
            PolicyWrite::Conflict => Err(ApplicationError::conflict(
                "conflict",
                "The bot policy changed concurrently; retry the request",
            )),
        }
    }
}

#[async_trait]
impl BotPolicyService for BotPolicyServiceImpl {
    async fn get_policy(
        &self,
        query: GetBotPolicy,
    ) -> Result<BotPolicyView, ApplicationError> {
        self.apply(&query.caller, &query.bot_id, None).await
    }

    async fn patch_policy(
        &self,
        command: PatchBotPolicy,
    ) -> Result<BotPolicyView, ApplicationError> {
        self.apply(
            &command.caller,
            &command.bot_id,
            Some(command.allow_public_workflow_usage),
        )
        .await
    }
}

fn map_service_error(error: ServiceError) -> ApplicationError {
    ApplicationError::internal(error.to_string())
}
