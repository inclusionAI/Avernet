//! In-process equivalent of the SQL store's private Revoke token/attempt state.
use super::*;
use bcs_service_api::port::repo::edge_grant::FriendAuthRevokeClaim;

pub(super) struct PendingRevoke {
    request_id: String,
    edge_id: u64,
    claim_id: Option<String>,
    claimed_at_ms: u64,
}

impl MemoryEdgeGrantStore {
    pub(super) async fn revoke_with_auth_sync(&self, human: &str, bot: &str, env: &str) -> ServiceResult<Vec<u64>> {
        if !human.starts_with("human_") || bot.starts_with("human_") {
            return Err(ServiceError::InternalError("tracked revoke requires Human→Bot".into()));
        }
        let _lifecycle = self.lifecycle.write().await;
        let default = self.default_profile_id(bot, env).await;
        let mut grants = self.grants.write().await;
        let Some(edge) = grants.iter_mut().find(|g| g.from_id == human && g.to_id == bot && g.env == env
            && g.status == EdgeStatus::Approved && g.grant_kind == GrantKind::PermissionProfile
            && Some(g.grant_ref_id) == default) else { return Ok(vec![]); };
        edge.status = EdgeStatus::Revoked;
        self.record_auth_revoke(edge);
        Ok(vec![edge.edge_id])
    }

    // Caller holds the grants write lock, so a real transition and its token
    // become visible together. A new transition replaces the old pair token.
    pub(super) fn record_auth_revoke(&self, edge: &EdgeGrant) {
        if !edge.from_id.starts_with("human_") || edge.to_id.starts_with("human_") { return; }
        self.pending_auth_revokes.lock().unwrap().insert(
            (edge.from_id.clone(), edge.to_id.clone(), edge.env.clone()),
            PendingRevoke { request_id: uuid::Uuid::new_v4().simple().to_string(),
                edge_id: edge.edge_id, claim_id: None, claimed_at_ms: 0 },
        );
    }

    pub(super) async fn claim_auth_revoke(
        &self, human: &str, bot: &str, env: &str,
    ) -> ServiceResult<Option<FriendAuthRevokeClaim>> {
        let _lifecycle = self.lifecycle.read().await;
        if self.has_friend_edge(human, bot, env).await? { return Ok(None); }
        let grants = self.grants.read().await;
        let mut pending = self.pending_auth_revokes.lock().unwrap();
        let Some(token) = pending.get_mut(&(human.into(), bot.into(), env.into())) else { return Ok(None); };
        if !grants.iter().any(|g| g.edge_id == token.edge_id && g.env == env
            && g.from_id == human && g.to_id == bot && g.status == EdgeStatus::Revoked)
        { return Ok(None); }
        let now = now_epoch_ms();
        if token.claim_id.is_some() && now < token.claimed_at_ms.saturating_add(30_000) { return Ok(None); }
        let claim_id = uuid::Uuid::new_v4().simple().to_string();
        token.claim_id = Some(claim_id.clone());
        token.claimed_at_ms = now;
        Ok(Some(FriendAuthRevokeClaim { human_id: human.into(), bot_id: bot.into(), request_id: token.request_id.clone(), claim_id, edge_id: token.edge_id }))
    }

    pub(super) fn finish_auth_revoke(
        &self, claim: &FriendAuthRevokeClaim, env: &str, synced: bool,
    ) -> ServiceResult<()> {
        let mut pending = self.pending_auth_revokes.lock().unwrap();
        let key = (claim.human_id.clone(), claim.bot_id.clone(), env.into());
        let matches = pending.get(&key).is_some_and(|token| token.request_id == claim.request_id
            && token.edge_id == claim.edge_id && token.claim_id.as_deref() == Some(claim.claim_id.as_str()));
        if matches {
            if synced { pending.remove(&key); }
            else if let Some(token) = pending.get_mut(&key) { token.claim_id = None; token.claimed_at_ms = 0; }
        }
        Ok(())
    }
}

#[cfg(test)]
#[path = "memory_friend_auth_revoke_tests.rs"]
mod tests;
