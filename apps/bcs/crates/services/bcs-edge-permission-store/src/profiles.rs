//! Permission profile SQL persistence.
use super::*;
use bcs_service_api::types::bot_policy::{POLICY_BATCH, POLICY_NAME};

/// In-transaction guard that locks the referenced profile row (when present)
/// and aborts the transaction when its stored name is the reserved
/// `bot_policy` name. A missing row leaves the guard successful: edges may
/// reference profile ids that do not exist (the contract's wrong-ref case)
/// and only an existing reserved row is rejected.
pub(super) fn policy_target_guard(
    flavor: EdgeGrantSqlFlavor,
    profile_id: u64,
) -> DbStatement {
    let sql = match flavor {
        EdgeGrantSqlFlavor::Mysql => {
            "SELECT CASE WHEN CAST(name AS BINARY) = CAST('bot_policy' AS BINARY) \
                    THEN NULL ELSE 1 END AS ok \
             FROM permission_profiles WHERE id = ? FOR UPDATE"
        }
        EdgeGrantSqlFlavor::Sqlite => {
            "SELECT CASE WHEN name = 'bot_policy' THEN NULL ELSE 1 END AS ok \
             FROM permission_profiles WHERE id = ?"
        }
    };
    DbStatement::with_params(sql, vec![DbValue::from(profile_id)])
        .with_transaction_u64_columns(["ok"])
}

/// DB-backed `PermissionProfileRepoPort` implementation (T8).
///
/// Same plumbing as [`DbEdgeGrantStore`]: holds an `Arc<dyn DbPlugin>` + flavor.
/// Owns the SQL for `permission_profiles`. `PermissionProfileRepoPort` is
/// implemented on this type, not on `DbEdgeGrantStore`, so callers wire the
/// profile store independently at the composition root (T11).
pub struct DbPermissionProfileStore {
    pub(super) db: Arc<dyn DbPlugin>,
    flavor: EdgeGrantSqlFlavor,
}

impl DbPermissionProfileStore {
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

    async fn execute_result(
        &self,
        operation: &'static str,
        statement: DbStatement,
    ) -> ServiceResult<DbExecuteResult> {
        self.db.execute(statement).await.map_err(|err| {
            warn!(operation, error = %err, "db_permission_profile: execute failed");
            service_db_error(operation, err)
        })
    }

    async fn query(
        &self,
        operation: &'static str,
        statement: DbStatement,
    ) -> ServiceResult<Vec<DbRow>> {
        self.db.query(statement).await.map_err(|err| {
            warn!(operation, error = %err, "db_permission_profile: query failed");
            service_db_error(operation, err)
        })
    }

    /// Seed once per (Bot, environment) active default.
    /// SQLite `INSERT OR IGNORE` vs MySQL `INSERT IGNORE` — D12 rule 2:
    /// never overwrite or bump an existing default.
    fn insert_default_profile_sql(&self) -> &'static str {
        match self.flavor {
            EdgeGrantSqlFlavor::Mysql => {
                "INSERT IGNORE INTO permission_profiles \
                 (bot_id, env, name, description, rules_template, \
                  revision, digest, is_default, status, created_by, updated_by) \
                 VALUES (?, ?, ?, NULL, ?, ?, ?, 1, 'active', 'system', NULL)"
            }
            EdgeGrantSqlFlavor::Sqlite => {
                "INSERT OR IGNORE INTO permission_profiles \
                 (bot_id, env, name, description, rules_template, \
                  revision, digest, is_default, status, created_by, updated_by) \
                 VALUES (?, ?, ?, NULL, ?, ?, ?, 1, 'active', 'system', NULL)"
            }
        }
    }

    /// SELECT all columns of a default, active profile for (bot_id, env).
    const SELECT_DEFAULT_SQL: &'static str =
        "SELECT id, bot_id, env, name, description, rules_template, \
                revision, digest, is_default, status, created_by, updated_by \
         FROM permission_profiles \
         WHERE bot_id = ? AND env = ? AND name = 'default' AND is_default = 1 AND status = 'active' LIMIT 1";
}

#[async_trait]
impl PermissionProfileRepoPort for DbPermissionProfileStore {
    async fn ensure_default_profile(&self, bot_id: &str, env: &str) -> ServiceResult<u64> {
        let digest = sha256_hex(WILDCARD_ALLOW);
        // INSERT all cols (description/updated_by NULL; gmt_* default to now).
        // Idempotent on unique active default: a pre-existing default is left untouched — its
        // rules_template, revision, and digest are NOT overwritten (D12 rule 2).
        let result = self
            .execute_result(
                "ensure_default_profile",
                DbStatement::with_params(
                    self.insert_default_profile_sql(),
                    vec![
                        DbValue::from(bot_id),
                        DbValue::from(env),
                        DbValue::from("default"),
                        DbValue::from(WILDCARD_ALLOW),
                        DbValue::from(1_i64), // revision
                        DbValue::from(digest),
                    ],
                ),
            )
            .await?;
        // An ignored insert did not create a profile; its reported ID is not ours.
        if let (1, Some(id @ 1..)) = (result.affected_rows, result.last_insert_id) {
            return Ok(id);
        }
        self.get_active_default(bot_id, env)
            .await
            // A legacy case-insensitive or PAD SPACE key can match a different identity.
            .filter(|profile| profile.bot_id == bot_id && profile.env == env)
            .map(|profile| profile.permission_profile_id)
            .ok_or_else(|| ServiceError::InternalError(format!("default profile for bot '{}' missing after ensure", bot_id)))
    }

    async fn get_active_default(&self, bot_id: &str, env: &str) -> Option<PermissionProfile> {
        let rows = self
            .query(
                "get_active_default",
                DbStatement::with_params(
                    Self::SELECT_DEFAULT_SQL,
                    vec![DbValue::from(bot_id), DbValue::from(env)],
                ),
            )
            .await;
        match rows {
            Ok(rows) => rows.into_iter().next().and_then(|row| {
                match row_to_permission_profile(&row) {
                    Ok(profile) => Some(profile),
                    Err(err) => {
                        warn!(error = %err, "db_permission_profile: get_active_default row skipped");
                        None
                    }
                }
            }),
            Err(err) => {
                warn!(error = %err, "db_permission_profile: get_active_default failed");
                None
            }
        }
    }

    async fn upsert_revision(&self, profile: PermissionProfile) -> ServiceResult<()> {
        // D12 rule 2: profile_id is UNCHANGED. Only rules_template / revision /
        // digest / updated_by move (gmt_modified auto-advances);
        // is_default/status/bot_id/env/name/created_by are left as-is.
        //
        // The guard reads the STORED row's name (never the caller-supplied
        // `profile.name`) under the same transaction as the update. A reserved
        // policy row therefore rejects a forged "default" payload instead of
        // silently treating the write as successful. An unknown id keeps the
        // previous no-op success (the update affects zero rows).
        let rules_val = json_to_db_value(&Some(profile.rules_template));
        let update = DbStatement::with_params(
            "UPDATE permission_profiles SET rules_template = ?, revision = ?, \
                 digest = ?, updated_by = ?, gmt_modified = CURRENT_TIMESTAMP \
             WHERE id = ?",
            vec![
                rules_val,
                DbValue::from(profile.revision as i64),
                DbValue::from(profile.digest),
                DbValue::from(profile.updated_by),
                DbValue::from(profile.permission_profile_id),
            ],
        );
        let steps = vec![
            bcs_db_api::DbTransactionStep::Query(policy_target_guard(
                self.flavor,
                profile.permission_profile_id,
            )),
            bcs_db_api::DbTransactionStep::Execute(update),
        ];
        self.db.transaction(steps).await.map(|_| ()).map_err(|err| {
            warn!(operation = "upsert_revision", error = %err, "db_permission_profile: execute failed");
            service_db_error("upsert_revision", err)
        })
    }

    async fn policy_profile_ids(&self, ids: &[u64]) -> ServiceResult<HashSet<u64>> {
        let mut unique: Vec<u64> = ids.iter().copied().collect::<HashSet<_>>().into_iter().collect();
        unique.sort_unstable();
        let mut policy = HashSet::new();
        for batch in unique.chunks(POLICY_BATCH) {
            let placeholders = vec!["?"; batch.len()].join(", ");
            let name_predicate = match self.flavor {
                EdgeGrantSqlFlavor::Mysql => {
                    "CAST(name AS BINARY) = CAST(? AS BINARY)"
                }
                EdgeGrantSqlFlavor::Sqlite => "name = ?",
            };
            let sql = format!(
                "SELECT id FROM permission_profiles \
                 WHERE id IN ({placeholders}) AND {name_predicate}"
            );
            let mut params: Vec<DbValue> =
                batch.iter().map(|id| DbValue::from(*id)).collect();
            params.push(DbValue::from(POLICY_NAME));
            for row in self.query("policy_profile_ids", DbStatement::with_params(sql, params)).await? {
                policy.insert(required_u64(&row, "id")?);
            }
        }
        Ok(policy)
    }
}
