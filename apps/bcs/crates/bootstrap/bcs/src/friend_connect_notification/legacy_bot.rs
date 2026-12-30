//! Work-order-only user identity for a newly persisted Legacy Bot request.

use std::sync::Arc;

use bcs_api_http::v1::gateway_principal::{GatewayPrincipalReAddressError, GatewayPrincipalReSigner};
use bcs_service_api::port::{FriendConnectNotificationCommand, FriendConnectNotificationKind, FriendConnectNotificationPort};
use bcs_service_api::port::repo::BotAuthorityRepoPort;
use bcs_service_api::{RequestAuthHeaders, ServiceError, ServiceResult};

use super::HttpFriendConnectNotificationPort;

const PRINCIPAL_HEADER: &str = "x-avernet-principal";

#[derive(Clone)]
pub(super) struct LegacyBotWorkOrderPrincipal {
    authority: Arc<dyn BotAuthorityRepoPort>,
    signer: GatewayPrincipalReSigner,
}

impl std::fmt::Debug for LegacyBotWorkOrderPrincipal {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("LegacyBotWorkOrderPrincipal").finish_non_exhaustive()
    }
}

impl HttpFriendConnectNotificationPort {
    pub(crate) fn with_legacy_bot_work_order_principal(
        mut self,
        authority: Arc<dyn BotAuthorityRepoPort>,
        signer: GatewayPrincipalReSigner,
    ) -> Self {
        self.legacy_bot_principal = Some(LegacyBotWorkOrderPrincipal { authority, signer });
        self
    }

    pub(super) async fn deliver_legacy_bot_request(&self, mut command: FriendConnectNotificationCommand) -> ServiceResult<()> {
        if let Some(principal) = &self.legacy_bot_principal {
            if command.kind == FriendConnectNotificationKind::ApprovalRequested
                && !super::is_human_actor(&command.applicant_actor_id)
                && !command.recipient_user_ids.is_empty()
            {
                principal.attach(&mut command).await?;
            }
        }
        self.notify(command).await
    }
}

impl LegacyBotWorkOrderPrincipal {
    pub(super) async fn attach(&self, command: &mut FriendConnectNotificationCommand) -> ServiceResult<()> {
        let auth = command.request_auth.get_or_insert_with(|| RequestAuthHeaders {
            authorization: None,
            cookie: None,
            forwarded_headers: Vec::new(),
        });
        let mut incoming = auth.forwarded_headers.iter()
            .filter(|(name, _)| name.eq_ignore_ascii_case(PRINCIPAL_HEADER));
        let first = incoming.next();
        if incoming.next().is_some() {
            return Err(ServiceError::InternalError("ambiguous legacy friend work-order principal".into()));
        }
        if let Some((_, token)) = first {
            match self.signer.readdress(token) {
                // Preserve the identity and existing forwarding behavior of a
                // real Human. In particular, do not replace a manager with Owner.
                Ok(_) => return Ok(()),
                Err(GatewayPrincipalReAddressError::NoUserPrincipal) => {}
                Err(_) => return Err(ServiceError::InternalError("invalid legacy friend work-order principal".into())),
            }
        }

        // The authority read itself owns the version-0 / created_by migration
        // fallback; never substitute the legacy creator after a failed read.
        let owner = self.authority.ownerships_for(std::slice::from_ref(&command.applicant_actor_id))
            .await?.into_iter().next().flatten()
            .filter(|view| view.bot_id == command.applicant_actor_id)
            .ok_or_else(|| ServiceError::InternalError("no applicant Bot Owner for legacy friend work order".into()))?;
        let token = self.signer.issue_work_order_user(&owner.owner_user_id)
            .map_err(|_| ServiceError::InternalError("could not issue legacy friend work-order principal".into()))?;
        auth.forwarded_headers.retain(|(name, _)| !name.eq_ignore_ascii_case(PRINCIPAL_HEADER));
        auth.forwarded_headers.push((PRINCIPAL_HEADER.into(), token));
        Ok(())
    }
}

#[cfg(test)]
#[allow(clippy::unwrap_used, reason = "fixture and assertion failures must fail the test")]
mod tests {
    use super::*;
    use bcs_api_http::v1::gateway_principal::{GatewayPrincipalTokenVerifier, GatewayPrincipalTrust};
    use serde_json::json;

    const KEY: &[u8] = b"test-only-legacy-bot-work-order-key";

    fn incoming(principals: serde_json::Value, key: &[u8]) -> String {
        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH).unwrap().as_secs();
        let mut header = jsonwebtoken::Header::new(jsonwebtoken::Algorithm::HS256);
        header.kid = Some("bare".into());
        jsonwebtoken::encode(&header, &json!({
            "iss": "gateway", "aud": "bcs", "iat": now, "exp": now + 60,
            "principals": principals,
        }), &jsonwebtoken::EncodingKey::from_secret(key)).unwrap()
    }

    fn fixture() -> LegacyBotWorkOrderPrincipal {
        // Empty authority store: the existing-user and invalid-header paths
        // must not need an Owner to decide the delivery identity.
        LegacyBotWorkOrderPrincipal {
            authority: Arc::new(bcs_bot_store::MemoryBotRepo::new()),
            signer: GatewayPrincipalReSigner::new(KEY,
                GatewayPrincipalTrust::new(vec!["gateway".into()], "bcs", "bare").unwrap(),
            ).unwrap(),
        }
    }

    fn command(token: String) -> FriendConnectNotificationCommand {
        FriendConnectNotificationCommand {
            kind: FriendConnectNotificationKind::ApprovalRequested,
            env: "dev".into(), request_ids: vec!["request-1".into()],
            applicant_actor_id: "applicant-bot".into(), target_bot_id: "target-bot".into(),
            recipient_user_ids: vec!["target-owner".into()], message: None,
            request_auth: Some(RequestAuthHeaders {
                authorization: None, cookie: None,
                forwarded_headers: vec![(PRINCIPAL_HEADER.into(), token)],
            }),
            applicant_name: None, target_bot_name: None,
            target_bot_owner_name: None, target_bot_owner_user_id: None,
            applicant_user_id: None,
        }
    }

    #[tokio::test]
    async fn verified_human_is_preserved_without_resolving_owner() {
        let token = incoming(json!([{"type":"user", "subject":{"id":"manager", "username":"manager"}}]), KEY);
        let mut command = command(token.clone());
        fixture().attach(&mut command).await.unwrap();
        assert!(command.request_auth.unwrap().forwarded_headers[0].1 == token);
    }

    #[tokio::test]
    async fn forged_human_does_not_trigger_owner_fallback() {
        let token = incoming(json!([{"type":"user", "subject":{"id":"manager", "username":"manager"}}]), b"dummy");
        let error = fixture().attach(&mut command(token)).await.unwrap_err();
        assert!(error.to_string().contains("invalid legacy friend work-order principal"));
    }

    #[tokio::test]
    async fn verified_machine_principal_needs_an_owner() {
        let token = incoming(json!([{"type":"app", "tenant":"avernet", "app": {
            "app_id": 7, "app_name":"cli", "owners":"ignored", "tenant":"avernet", "app_type":"internal"
        }}]), KEY);
        let error = fixture().attach(&mut command(token)).await.unwrap_err();
        assert!(error.to_string().contains("no applicant Bot Owner"));
    }

    #[test]
    fn issued_work_order_principal_is_short_lived_backend_user_only() {
        let signer = fixture().signer;
        let token = signer.issue_work_order_user("current-owner").unwrap();
        let trust = GatewayPrincipalTrust::new(vec!["bcs".into()], "backend", "bare").unwrap();
        let verifier = GatewayPrincipalTokenVerifier::new(KEY, trust).unwrap();
        assert_eq!(verifier.verify(&token).unwrap().user.unwrap().id, "current-owner");
        assert!(signer.readdress(&token).is_err(), "outbound token is not a BCS inbound identity");
        let mut validation = jsonwebtoken::Validation::new(jsonwebtoken::Algorithm::HS256);
        validation.set_issuer(&["bcs"]);
        validation.set_audience(&["backend"]);
        let claims = jsonwebtoken::decode::<serde_json::Value>(&token, &jsonwebtoken::DecodingKey::from_secret(KEY), &validation).unwrap().claims;
        assert_eq!(claims["exp"].as_u64().unwrap() - claims["iat"].as_u64().unwrap(), 60);
        assert!(signer.issue_work_order_user(" ").is_err());
    }
}
