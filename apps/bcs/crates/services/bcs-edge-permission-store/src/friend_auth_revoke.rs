//! Private transition tokens in the existing permission_requests table. No DDL,
//! legacy friendship reads, or general approved-request cancellation eligibility.
use super::*;
use super::connect_write::identity_predicate;
use bcs_db_api::{DbTransactionParam as Param, DbTransactionStep as Step, DbTransactionStepResult as Result};
use bcs_service_api::port::repo::edge_grant::FriendAuthRevokeClaim;

pub(super) const CREATOR: &str = "system:friend-auth-revoke:v1";

impl DbEdgeGrantStore {
    pub(super) fn friend_auth_revoke_steps(
        &self, row: usize, human: &str, bot: &str, env: &str,
    ) -> Vec<Step> {
        let mut params = Vec::new();
        let scope = identity_predicate(self.flavor(), &[
            ("from_id", human), ("to_id", bot), ("env", env), ("created_by", CREATOR),
        ], &mut params);
        let mut cancel: Vec<Param> = params.into_iter().map(Param::from).collect();
        cancel.push(Param::query_result_or_default(0, row, "id", 0_u64));
        // Only a locked, actually transitioned candidate may supersede a token.
        // A missing candidate binds ID 0 and changes neither tokens nor edges.
        let mut edge_params = Vec::new();
        let edge_scope = identity_predicate(self.flavor(), &[
            ("g.from_id", human), ("g.to_id", bot), ("g.env", env),
        ], &mut edge_params);
        let mut insert = vec![Param::value(uuid::Uuid::new_v4().simple().to_string()), Param::value(CREATOR),
            Param::query_result_or_default(0, row, "id", 0_u64)];
        insert.extend(edge_params.into_iter().map(Param::from));
        vec![
            Step::Execute(DbStatement::with_transaction_params(format!(
                "DELETE FROM permission_requests WHERE {scope} AND request_kind = 'revoke' AND status = 'pending' \
                 AND EXISTS (SELECT 1 FROM edge_grants WHERE id = ? AND status = 'revoked')"
            ), cancel)),
            Step::Execute(DbStatement::with_transaction_params(format!(
                "INSERT INTO permission_requests (request_id, edge_id, env, from_id, to_id, request_kind, status, created_by) \
                 SELECT ?, g.id, g.env, g.from_id, g.to_id, 'revoke', 'pending', ? FROM edge_grants g \
                 WHERE g.id = ? AND {edge_scope} AND g.status = 'revoked'"
            ), insert)),
        ]
    }

    pub(super) async fn claim_auth_revoke(
        &self, human: &str, bot: &str, env: &str,
    ) -> ServiceResult<Option<FriendAuthRevokeClaim>> {
        if !human.starts_with("human_") || bot.starts_with("human_") { return Ok(None); }
        let claim_id = uuid::Uuid::new_v4().simple().to_string();
        let mut params = Vec::new();
        let scope = identity_predicate(self.flavor(), &[
            ("r.from_id", human), ("r.to_id", bot), ("r.env", env), ("r.created_by", CREATOR),
            ("g.from_id", human), ("g.to_id", bot), ("g.env", env),
        ], &mut params);
        let (expired, lock) = match self.flavor() {
            DbSqlFlavor::Sqlite => ("r.decided_at <= datetime('now', '-30 seconds')", ""),
            DbSqlFlavor::Mysql => ("r.decided_at <= DATE_SUB(CURRENT_TIMESTAMP, INTERVAL 30 SECOND)", " FOR UPDATE"),
        };
        // At most one pending token per directed pair: new real transitions
        // supersede older tokens under the same edge lock. Never claim a token
        // while any current default-profile Human→Bot friendship is live.
        let mut live_params = Vec::new();
        let live_scope = identity_predicate(self.flavor(), &[
            ("live.from_id", human), ("live.to_id", bot), ("live.env", env),
            ("p.bot_id", bot), ("p.env", env),
        ], &mut live_params);
        params.extend(live_params);
        let query = DbStatement::with_params(format!(
            "SELECT r.request_id, r.edge_id FROM permission_requests r \
             JOIN edge_grants g ON g.id = r.edge_id \
             WHERE {scope} AND r.request_kind = 'revoke' AND r.status = 'pending' \
               AND g.status = 'revoked' AND g.grant_kind = 'permission_profile' \
               AND (r.decided_at IS NULL OR {expired}) \
               AND NOT EXISTS (SELECT 1 FROM edge_grants live JOIN permission_profiles p ON p.id = live.grant_ref_id \
                   WHERE {live_scope} AND live.status = 'approved' AND live.grant_kind = 'permission_profile' \
                     AND p.is_default = 1 AND p.status = 'active') \
             ORDER BY r.id DESC LIMIT 1{lock}"
        ), params).with_transaction_u64_columns(["edge_id"]);
        let mut exact_params = Vec::new();
        let exact = identity_predicate(self.flavor(), &[("env", env), ("created_by", CREATOR)], &mut exact_params);
        let mut update = vec![Param::value(claim_id.as_str()),
            Param::query_result_or_default(0, 0, "request_id", DbValue::Null)];
        update.extend(exact_params.into_iter().map(Param::from));
        let results = self.db.transaction(vec![
            Step::Query(query),
            Step::Execute(DbStatement::with_transaction_params(format!(
                "UPDATE permission_requests SET decided_by = ?, decided_at = CURRENT_TIMESTAMP, gmt_modified = CURRENT_TIMESTAMP \
                 WHERE request_id = ? AND {exact} AND request_kind = 'revoke' AND status = 'pending'"
            ), update).with_transaction_stop_on_no_rows()),
        ]).await.map_err(|err| service_db_error("claim_friend_auth_revoke", err))?;
        let rows = match results.first() {
            Some(Result::Rows(rows)) => rows,
            _ => return Err(ServiceError::InternalError("friend auth revoke claim returned no rows result".into())),
        };
        if !matches!(results.get(1), Some(Result::Executed(result)) if result.affected_rows == 1) {
            return Ok(None);
        }
        rows.first().map(|row| Ok(FriendAuthRevokeClaim {
            human_id: human.into(), bot_id: bot.into(),
            request_id: required_string(row, "request_id")?, claim_id,
            edge_id: required_u64(row, "edge_id")?,
        })).transpose()
    }

    pub(super) async fn finish_auth_revoke(
        &self, claim: &FriendAuthRevokeClaim, env: &str, synced: bool,
    ) -> ServiceResult<()> {
        let mut params = Vec::new();
        let scope = identity_predicate(self.flavor(), &[
            ("request_id", &claim.request_id), ("env", env), ("created_by", CREATOR), ("decided_by", &claim.claim_id),
            ("from_id", &claim.human_id), ("to_id", &claim.bot_id),
        ], &mut params);
        params.push(claim.edge_id.into());
        let operation = if synced {
            "DELETE FROM permission_requests"
        } else {
            "UPDATE permission_requests SET decided_by = NULL, decided_at = NULL, gmt_modified = CURRENT_TIMESTAMP"
        };
        self.db.execute(DbStatement::with_params(format!(
            "{operation} WHERE {scope} AND edge_id = ? AND request_kind = 'revoke' AND status = 'pending'"
        ), params)).await.map_err(|err| service_db_error("finish_friend_auth_revoke", err))?;
        Ok(())
    }
}
