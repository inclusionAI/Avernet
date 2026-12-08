//! Shared self/Owner revoke and compensation, separate from owner notices.
use super::*;

pub(super) struct FriendRevokeOutcome {
    pub(super) edge_ids: Vec<u64>,
    pub(super) sync_result: ServiceResult<()>,
}

impl DbConnectService {
    pub(super) async fn revoke_friend_with_sync(
        &self, caller: &str, target: &str, request_auth: Option<RequestAuthHeaders>,
    ) -> ServiceResult<FriendRevokeOutcome> {
        let track_auth = actor_kind_of(caller) == ActorKind::Human
            && actor_kind_of(target) == ActorKind::Bot
            && self.friend_auth_sync.supports_revoke(target);
        // Only a configured external adapter opts into private token writes.
        // Ordinary revoke remains independent of permission_requests storage.
        let edge_ids = if track_auth {
            self.edge_grants.revoke_friend_relation_with_auth_sync(caller, target, &self.env).await?
        } else {
            self.edge_grants.revoke_friend_relation(caller, target, &self.env).await?
        };
        // The transition is committed. Retain its IDs even if claim/ack storage
        // fails, so Owner's one true-transition notice cannot be suppressed.
        let sync_result = if track_auth {
            self.sync_friend_revoke(caller, target, request_auth).await
        } else {
            Ok(())
        };
        Ok(FriendRevokeOutcome { edge_ids, sync_result })
    }

    async fn sync_friend_revoke(
        &self, caller: &str, target: &str, request_auth: Option<RequestAuthHeaders>,
    ) -> ServiceResult<()> {
        let Some(claim) = self.edge_grants.claim_friend_auth_revoke(caller, target, &self.env).await?
            else { return Ok(()); };
        let command = FriendAuthSyncCommand {
            env: self.env.clone(),
            bot_id: target.to_string(),
            owner_work_no: self.owner_work_no_from_bot_config(target, &self.env).await.unwrap_or_default(),
            human_work_no: caller.strip_prefix("human_").unwrap_or(caller).to_string(),
            action: FriendAuthSyncAction::Revoke,
            request_id: None,
            request_auth,
        };
        let result = self.friend_auth_sync.sync(command).await;
        if let Err(err) = &result {
            warn!(error = %err, bot_id = %target,
                "friend-auth-sync revoke failed (best-effort; pending token retained)");
        }
        // External failure is best effort; durable claim/ack write failures
        // propagate. On restart an abandoned attempt becomes eligible again
        // after its lease; only this exact token/attempt can be completed.
        self.edge_grants.finish_friend_auth_revoke(&claim, &self.env, result.is_ok()).await
    }
}
