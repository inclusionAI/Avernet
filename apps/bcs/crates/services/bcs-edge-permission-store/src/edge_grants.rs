//! Edge grant SQL persistence.
use super::*;

/// DB-backed `EdgeGrantRepoPort` implementation.
///
/// Holds an `Arc<dyn DbPlugin>` + flavor, like `DbRelationStore`. The store
/// owns the SQL; callers inject the concrete plugin (mysql / sqlite local).
pub struct DbEdgeGrantStore {
    pub(super) db: Arc<dyn DbPlugin>,
    flavor: EdgeGrantSqlFlavor,
}

impl DbEdgeGrantStore {
    pub fn new(db: Arc<dyn DbPlugin>, flavor: EdgeGrantSqlFlavor) -> Self {
        Self { db, flavor }
    }

    pub fn mysql(db: Arc<dyn DbPlugin>) -> Self {
        Self::new(db, EdgeGrantSqlFlavor::Mysql)
    }

    pub fn sqlite(db: Arc<dyn DbPlugin>) -> Self {
        Self::new(db, EdgeGrantSqlFlavor::Sqlite)
    }

    pub fn flavor(&self) -> EdgeGrantSqlFlavor {
        self.flavor
    }

    async fn execute(&self, operation: &'static str, statement: DbStatement) -> ServiceResult<()> {
        self.execute_result(operation, statement).await.map(|_| ())
    }

    async fn execute_result(
        &self,
        operation: &'static str,
        statement: DbStatement,
    ) -> ServiceResult<DbExecuteResult> {
        self.db.execute(statement).await.map_err(|err| {
            warn!(operation, error = %err, "db_edge_grant: execute failed");
            service_db_error(operation, err)
        })
    }

    async fn query(
        &self,
        operation: &'static str,
        statement: DbStatement,
    ) -> ServiceResult<Vec<DbRow>> {
        self.db.query(statement).await.map_err(|err| {
            warn!(operation, error = %err, "db_edge_grant: query failed");
            service_db_error(operation, err)
        })
    }

    /// INSERT with idempotent UPSERT on the unique key
    /// `(from_id, to_id, env, grant_kind, grant_ref_id)`: SQLite
    /// `ON CONFLICT ... DO UPDATE` vs MySQL `ON DUPLICATE KEY UPDATE`.
    ///
    /// The conflicting row is refreshed in place and keeps its id: a re-add
    /// after `revoke_grant` REACTIVATES the revoked edge (unfriend →
    /// refriend → active) instead of returning the stale revoked row id
    /// while the edge stays invisible to `has_friend_edge` / `list_friends`.
    ///
    /// Since the 033/034 bot-authority migration the unique key
    /// carries `grant_kind`: owner/manager management edges use
    /// `grant_ref_id = 0` for the same (from, to) pair as runtime
    /// profile/rules edges, and owner/manager must coexist.
    fn insert_grant_sql(&self) -> String {
        let upsert = self.flavor.on_conflict_update(
            &["from_id", "to_id", "env", "grant_kind", "grant_ref_id"],
            &["rules", "status", "originator_policy_type", "originator_policy_data"],
            &[("gmt_modified", "CURRENT_TIMESTAMP")],
        );
        format!(
            "INSERT INTO edge_grants \
             (env, from_id, to_id, grant_kind, grant_ref_id, rules, \
              status, originator_policy_type, originator_policy_data) \
             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) {upsert}"
        )
    }
}

#[async_trait]
impl EdgeGrantRepoPort for DbEdgeGrantStore {
    async fn list_active_grants(&self, from: &str, to: &str, env: &str) -> Vec<EdgeGrant> {
        let rows = self
            .query(
                "list_active_grants",
                // Runtime grants only: owner/manager are
                // metadata edges and must never surface as
                // runtime authorization (spec §3.2.5 / A16;
                // no-op until Task 2 writes such rows).
                DbStatement::with_params(
                    "SELECT id, env, from_id, to_id, grant_kind, grant_ref_id, \
                            rules, status, originator_policy_type, originator_policy_data \
                     FROM edge_grants \
                     WHERE from_id = ? AND to_id = ? AND env = ? AND status = 'approved' \
                       AND grant_kind IN ('permission_profile', 'rules')",
                    vec![
                        DbValue::from(from),
                        DbValue::from(to),
                        DbValue::from(env),
                    ],
                ),
            )
            .await;
        match rows {
            Ok(rows) => rows
                .iter()
                .filter_map(|row| match row_to_edge_grant(row) {
                    Ok(grant) => Some(grant),
                    Err(err) => {
                        warn!(error = %err, "db_edge_grant: list_active_grants row skipped");
                        None
                    }
                })
                .collect(),
            Err(err) => {
                warn!(error = %err, "db_edge_grant: list_active_grants failed");
                Vec::new()
            }
        }
    }

    async fn is_authorized(&self, from: &str, to: &str, env: &str) -> bool {
        // Any active approved edge from→to admits (friend OR non-friend).
        // `list_active_grants` already filters `status='approved'`, so a
        // non-empty result ⇒ authorized. Keep the repo-level call (not a raw
        // SELECT 1) so this stays a pure projection over the same SoR.
        !self.list_active_grants(from, to, env).await.is_empty()
    }

    async fn find_friend_peers(
        &self,
        actor: &str,
        env: &str,
        peer_ids: &[String],
    ) -> ServiceResult<HashSet<String>> {
        let mut candidates: Vec<String> = peer_ids.iter().cloned().collect::<HashSet<_>>().into_iter().collect();
        candidates.sort();
        let mut friends = HashSet::new();
        for batch in candidates.chunks(friend_queries::FRIEND_QUERY_CHUNK) {
            let (cte, params) = friend_peers_cte(self.flavor, actor, env, Some(batch));
            let statement = DbStatement::with_params(
                format!("{cte} SELECT peer_id FROM friend_ids"),
                params,
            );
            for row in self.query("find_friend_peers", statement).await? {
                friends.insert(required_string(&row, "peer_id")?);
            }
        }
        Ok(friends)
    }

    async fn list_friends(&self, actor: &str, env: &str) -> ServiceResult<Vec<String>> {
        let (cte, params) = friend_peers_cte(self.flavor, actor, env, None);
        let statement = DbStatement::with_params(
            format!("{cte} SELECT peer_id FROM friend_ids ORDER BY peer_id"),
            params,
        );
        self.query("list_friends", statement)
            .await?
            .iter()
            .map(|row| required_string(row, "peer_id"))
            .collect()
    }

    async fn list_friends_paginated(
        &self,
        actor: &str,
        env: &str,
        query: FriendListQuery,
    ) -> ServiceResult<FriendIdsPage> {
        let statement = friend_list_statement(self.flavor, actor, env, query)?;
        let rows = self.query("list_friends_paginated", statement).await?;
        let first = rows.first().ok_or_else(|| ServiceError::InternalError(
            "friend list query did not return its count".into(),
        ))?;
        let total = required_u64(first, "total")?;
        let mut items = Vec::new();
        for row in &rows {
            // LEFT JOIN yields a single NULL peer when the requested page is empty.
            if let Some(id) = optional_string(row, "peer_id")? {
                items.push(id);
            }
        }
        Ok(FriendIdsPage { items, total })
    }

    async fn find_human_friend_bots(
        &self,
        human_id: &str,
        env: &str,
        bot_ids: &[String],
    ) -> ServiceResult<HashSet<String>> {
        let ids = bot_ids.iter().cloned().collect::<HashSet<_>>().into_iter().collect::<Vec<_>>();
        let mut friends = HashSet::new();
        for batch in ids.chunks(friend_queries::FRIEND_QUERY_CHUNK) {
            let statement = friend_queries::human_friend_bots_statement(self.flavor, human_id, env, batch);
            for row in self.query("find_human_friend_bots", statement).await? {
                friends.insert(required_string(&row, "peer_id")?);
            }
        }
        Ok(friends)
    }

    async fn insert_grant(&self, grant: EdgeGrant) -> ServiceResult<u64> {
        let EdgeGrant {
            edge_id: _,
            env,
            from_id,
            to_id,
            grant_kind,
            grant_ref_id,
            rules,
            status,
            originator_policy_type,
            originator_policy_data,
        } = grant;
        let rules_val = json_to_db_value(&rules);
        let policy_data_val = json_to_db_value(&originator_policy_data);
        let result = self
            .execute_result(
                "insert_grant",
                DbStatement::with_params(
                    self.insert_grant_sql(),
                    vec![
                        DbValue::from(env.clone()),
                        DbValue::from(from_id.clone()),
                        DbValue::from(to_id.clone()),
                        DbValue::from(grant_kind_str(grant_kind)),
                        DbValue::from(grant_ref_id),
                        rules_val,
                        DbValue::from(edge_status_str(status)),
                        DbValue::from(originator_policy_type_str(originator_policy_type)),
                        policy_data_val,
                    ],
                ),
            )
            .await?;
        if let Some(id) = result.last_insert_id {
            if id != 0 {
                return Ok(id);
            }
        }
        self.query(
            "insert_grant_lookup",
            // The check-back must be scoped by grant_kind too: with the
            // bot-authority unique key
            // (from_id, to_id, env, grant_kind, grant_ref_id), owner
            // and manager edges share `grant_ref_id = 0` with runtime
            // edges of the same (from, to) pair, so a kind-blind
            // lookup would return the wrong row's id.
            DbStatement::with_params(
                "SELECT id FROM edge_grants \
                 WHERE from_id = ? AND to_id = ? AND env = ? \
                   AND grant_kind = ? AND grant_ref_id = ? LIMIT 1",
                vec![
                    DbValue::from(from_id),
                    DbValue::from(to_id),
                    DbValue::from(env),
                    DbValue::from(grant_kind_str(grant_kind)),
                    DbValue::from(grant_ref_id),
                ],
            ),
        )
        .await?
        .into_iter()
        .next()
        .and_then(|row| row.get_i64("id").ok().flatten())
        .and_then(|id| if id < 0 { None } else { Some(id as u64) })
        .ok_or_else(|| ServiceError::InternalError("edge_grants insert did not return an id".to_string()))
    }

    async fn revoke_grant(&self, edge_id: u64, env: &str) -> ServiceResult<()> {
        self.execute(
            "revoke_grant",
            DbStatement::with_params(
                "UPDATE edge_grants SET status = 'revoked', \
                     gmt_modified = CURRENT_TIMESTAMP \
                 WHERE id = ? AND env = ?",
                vec![DbValue::from(edge_id), DbValue::from(env)],
            ),
        )
        .await
    }



    async fn revoke_friend_relation(&self, actor: &str, peer: &str, env: &str) -> ServiceResult<Vec<u64>> {
        self.revoke_relation(actor, peer, env, false).await
    }

    async fn revoke_friend_relation_with_auth_sync(&self, human: &str, bot: &str, env: &str) -> ServiceResult<Vec<u64>> {
        if !human.starts_with("human_") || bot.starts_with("human_") {
            return Err(ServiceError::InternalError("tracked revoke requires Human→Bot".into()));
        }
        self.revoke_relation(human, bot, env, true).await
    }

    async fn claim_friend_auth_revoke(
        &self, human: &str, bot: &str, env: &str,
    ) -> ServiceResult<Option<bcs_service_api::port::repo::edge_grant::FriendAuthRevokeClaim>> {
        self.claim_auth_revoke(human, bot, env).await
    }

    async fn finish_friend_auth_revoke(
        &self, claim: &bcs_service_api::port::repo::edge_grant::FriendAuthRevokeClaim,
        env: &str, synced: bool,
    ) -> ServiceResult<()> {
        self.finish_auth_revoke(claim, env, synced).await
    }

    async fn get_default_profile_id(&self, bot_id: &str, env: &str) -> Option<u64> {
        let rows = self
            .query(
                "get_default_profile_id",
                DbStatement::with_params(
                    "SELECT id FROM permission_profiles \
                     WHERE bot_id = ? AND env = ? AND is_default = 1 \
                       AND status = 'active' LIMIT 1",
                    vec![DbValue::from(bot_id), DbValue::from(env)],
                ),
            )
            .await;
        match rows {
            Ok(rows) => rows.into_iter().next().and_then(|row| {
                row.get_i64("id").ok().flatten().and_then(|value| if value < 0 { None } else { Some(value as u64) })
            }),
            Err(err) => {
                warn!(error = %err, "db_edge_grant: get_default_profile_id failed");
                None
            }
        }
    }
}

impl DbEdgeGrantStore {
    async fn revoke_relation(
        &self,
        actor: &str,
        peer: &str,
        env: &str,
        track_auth: bool,
    ) -> ServiceResult<Vec<u64>> {
        let lock = match self.flavor {
            EdgeGrantSqlFlavor::Mysql => " FOR UPDATE",
            EdgeGrantSqlFlavor::Sqlite => "",
        };
        let exact = match self.flavor {
            EdgeGrantSqlFlavor::Sqlite => "",
            // Plain identity predicates remain indexable. Binary residuals
            // retain byte-exact actor, peer, environment and profile-owner
            // semantics on legacy case-insensitive/no-pad collations.
            EdgeGrantSqlFlavor::Mysql =>
                " AND CAST(g.env AS BINARY) = CAST(? AS BINARY) \
                   AND CAST(p.env AS BINARY) = CAST(g.env AS BINARY) \
                   AND CAST(p.bot_id AS BINARY) = CAST(g.to_id AS BINARY) \
                   AND ((CAST(g.from_id AS BINARY) = CAST(? AS BINARY) \
                         AND CAST(g.to_id AS BINARY) = CAST(? AS BINARY)) \
                        OR (CAST(g.from_id AS BINARY) = CAST(? AS BINARY) \
                            AND CAST(g.to_id AS BINARY) = CAST(? AS BINARY)))",
        };
        // One active default per target/env and one edge per (from,to,env,kind,ref):
        // the current profile can match at most one edge in each of the two directions.
        let direction = if track_auth { " AND g.from_id = ? AND g.to_id = ?" } else { "" };
        let limit = if track_auth { 1 } else { 2 };
        let candidates_sql = format!(
            "SELECT g.id FROM edge_grants g \
             JOIN permission_profiles p ON p.id = g.grant_ref_id \
               AND p.bot_id = g.to_id AND p.env = g.env \
               AND p.is_default = 1 AND p.status = 'active' \
             WHERE g.env = ? AND g.status = 'approved' \
               AND g.grant_kind = 'permission_profile' \
               AND ((g.from_id = ? AND g.to_id = ?) OR (g.from_id = ? AND g.to_id = ?)) \
               {exact}{direction} ORDER BY g.id LIMIT {limit}{lock}"
        );
        let mut candidate_params = vec![
            DbValue::from(env), DbValue::from(actor), DbValue::from(peer),
            DbValue::from(peer), DbValue::from(actor),
        ];
        if self.flavor == EdgeGrantSqlFlavor::Mysql {
            candidate_params.extend([
                DbValue::from(env), DbValue::from(actor), DbValue::from(peer),
                DbValue::from(peer), DbValue::from(actor),
            ]);
        }
        if track_auth { candidate_params.extend([actor.into(), peer.into()]); }
        let candidate_statement = DbStatement::with_params(candidates_sql, candidate_params)
            .with_transaction_u64_columns(["id"]);
        let mut steps = vec![bcs_db_api::DbTransactionStep::Query(candidate_statement)];
        // Point updates bind only locked candidates. ID 0 on a read miss
        // ends the transaction before token DELETE/INSERT (tracked path), or
        // the missing reverse write (ordinary path), without scanning history.
        for row_index in 0..if track_auth { 1 } else { 2 } {
            steps.push(bcs_db_api::DbTransactionStep::Execute(DbStatement::with_transaction_params(
                "UPDATE edge_grants SET status = 'revoked', gmt_modified = CURRENT_TIMESTAMP \
                 WHERE id = ? AND status = 'approved'",
                vec![bcs_db_api::DbTransactionParam::query_result_or_default(0, row_index, "id", 0_u64)],
            ).with_transaction_stop_on_no_rows()));
            if track_auth {
                steps.extend(self.friend_auth_revoke_steps(row_index, actor, peer, env));
            }
        }
        let results = self.db.transaction(steps).await.map_err(|err| {
            warn!(operation = "revoke_friend_relation", error = %err, "db_edge_grant: friend revoke transaction failed");
            ServiceError::InternalError(format!("revoke friend relation failed: {err}"))
        })?;
        let ids: Vec<u64> = match results.first() {
            Some(bcs_db_api::DbTransactionStepResult::Rows(rows)) => rows
                .iter()
                .map(|row| required_u64(row, "id"))
                .collect::<ServiceResult<_>>()?,
            _ => return Err(ServiceError::InternalError("friend revoke candidate query returned no result".into())),
        };
        Ok(ids)
    }

}
