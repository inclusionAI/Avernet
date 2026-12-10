//! Permission profile SQL persistence.
use super::*;

use std::time::Duration;

/// `ensure_default_profile` sits on bot onboarding/re-ensure. A concurrent
/// authority-initialization transaction can hold the active-default unique-key
/// lock, so a bounded retry is allowed for the idempotent INSERT IGNORE. The
/// budget stays small: a long lock holder must not turn onboarding into an
/// unbounded wait.
const DEFAULT_PROFILE_INSERT_ATTEMPTS: usize = 2;
const DEFAULT_PROFILE_RETRY_DELAY: Duration = Duration::from_millis(100);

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

    async fn matching_default(&self, bot_id: &str, env: &str) -> Option<u64> {
        self.get_active_default(bot_id, env)
            .await
            // A legacy case-insensitive or PAD SPACE key can match a different
            // identity; only the exact (bot_id, env) row is ours.
            .filter(|profile| profile.bot_id == bot_id && profile.env == env)
            .map(|profile| profile.permission_profile_id)
    }

    async fn execute(&self, operation: &'static str, statement: DbStatement) -> ServiceResult<()> {
        self.db
            .execute(statement)
            .await
            .map(|_| ())
            .map_err(|err| {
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

    /// Idempotent INSERT of the default profile on PK `id`.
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
         WHERE bot_id = ? AND env = ? AND is_default = 1 AND status = 'active' LIMIT 1";
}

#[async_trait]
impl PermissionProfileRepoPort for DbPermissionProfileStore {
    async fn ensure_default_profile(&self, bot_id: &str, env: &str) -> ServiceResult<u64> {
        // Re-onboarding and every post-registration ensure hit an existing
        // default. Reading first avoids taking the unique-key lock that an
        // INSERT IGNORE needs, which is what contended with the long
        // authority-initialization transaction.
        if let Some(id) = self.matching_default(bot_id, env).await {
            return Ok(id);
        }

        let digest = sha256_hex(WILDCARD_ALLOW);
        // INSERT all cols (description/updated_by NULL; gmt_* default to now).
        // Idempotent on unique active default: a pre-existing default is left untouched — its
        // rules_template, revision, and digest are NOT overwritten (D12 rule 2).
        let statement = || {
            DbStatement::with_params(
                self.insert_default_profile_sql(),
                vec![
                    DbValue::from(bot_id),
                    DbValue::from(env),
                    DbValue::from("default"),
                    DbValue::from(WILDCARD_ALLOW),
                    DbValue::from(1_i64), // revision
                    DbValue::from(digest.as_str()),
                ],
            )
        };

        let mut last_error = None;
        for attempt in 0..DEFAULT_PROFILE_INSERT_ATTEMPTS {
            match self.db.execute(statement()).await {
                Ok(result) => {
                    if let (1, Some(id @ 1..)) = (result.affected_rows, result.last_insert_id) {
                        return Ok(id);
                    }
                    // An ignored insert did not create a profile; its reported
                    // ID is not ours. The authoritative read decides.
                    return self.matching_default(bot_id, env).await.ok_or_else(|| {
                        ServiceError::InternalError(format!(
                            "default profile for bot '{}' missing after ensure",
                            bot_id
                        ))
                    });
                }
                Err(err) if err.is_lock_wait_timeout()
                    && attempt + 1 < DEFAULT_PROFILE_INSERT_ATTEMPTS =>
                {
                    warn!(
                        operation = "ensure_default_profile",
                        attempt,
                        error = %err,
                        "db_permission_profile: default profile insert hit a lock wait; retrying"
                    );
                    tokio::time::sleep(DEFAULT_PROFILE_RETRY_DELAY).await;
                    // The competing writer may have committed the same row
                    // while our insert waited; take the read before retrying.
                    if let Some(id) = self.matching_default(bot_id, env).await {
                        return Ok(id);
                    }
                    last_error = Some(err);
                }
                Err(err) => {
                    warn!(
                        operation = "ensure_default_profile",
                        error = %err,
                        "db_permission_profile: execute failed"
                    );
                    last_error = Some(err);
                    break;
                }
            }
        }

        // A final read covers the case where the competing transaction
        // committed after our last write attempt rolled back/was ignored.
        if let Some(id) = self.matching_default(bot_id, env).await {
            return Ok(id);
        }
        Err(service_db_error(
            "ensure_default_profile",
            last_error.unwrap_or_else(|| {
                DbError::Backend("default profile insert did not complete".to_string())
            }),
        ))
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
        let rules_val = json_to_db_value(&Some(profile.rules_template));
        self.execute(
            "upsert_revision",
            DbStatement::with_params(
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
            ),
        )
        .await
    }
}
