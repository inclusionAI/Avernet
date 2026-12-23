//! SQL persistence for the dedicated `bot_policy` permission profile.
//!
//! One [`DbBotPolicyStore`] is bound to one environment at construction.
//!
//! - `facts` is the pure batch read used by admission. It never initializes
//!   and never falls back to visibility.
//! - `ensure` (authenticated GET) takes one narrow pre-read; a missing policy
//!   is seeded inside a transaction that first locks the live Bot row, so
//!   concurrent first reads converge on exactly one row seeded from the
//!   CURRENT stored `visibility` (`public` → true, everything else → false).
//!   An existing policy is re-checked under the same lock and returned without
//!   touching its revision, digest or updater.
//! - `save` (authenticated PATCH) never calls `ensure`. It re-reads the exact
//!   original bytes/id/revision under the Bot lock, writes the Owner-requested
//!   value (including an explicit `false` before any GET), preserves unknown
//!   keys and uses a revision CAS for an existing row. One known-rollback
//!   retry re-merges a concurrently updated profile; a second conflict is
//!   `PolicyWrite::Conflict`. Connection/timeout/parse/unknown failures are
//!   hard errors and never read as `false`.
//!
//! A live Bot row coexisting with a tombstoned (`status != 'active'`) or
//! duplicate policy row is an integrity error: GET, PATCH, facts and backfill
//! never resurrect or pick the first/last value.

use async_trait::async_trait;
use bcs_db_api::{
    DbError, DbPlugin, DbRow, DbSqlFlavor, DbStatement, DbTransactionParam,
    DbTransactionStep, DbTransactionStepResult, DbValue,
};
use bcs_service_api::port::repo::bot_policy::BotPolicyRepoPort;
use bcs_service_api::types::bot_policy::{
    merge_policy, policy_value, BotPolicyFact, PolicyChange, PolicyWrite, POLICY_BATCH,
};
use bcs_service_api::{ServiceError, ServiceResult};

use crate::bot_policy_sql::{decode_facts, facts_statement, seed_statement};
use crate::mapping::{required_string, required_u64, service_db_error, sha256_hex};
use tracing::warn;

fn invalid_policy() -> ServiceError {
    ServiceError::InternalError("invalid bot_policy".into())
}

fn invalid_result() -> ServiceError {
    ServiceError::InternalError("invalid bot_policy result set".into())
}

fn is_retryable(err: &DbError) -> bool {
    matches!(
        err,
        DbError::ConditionFailed { .. } | DbError::InvalidInput(_) | DbError::Conversion(_)
    ) || err.is_duplicate_key()
}

/// The Bot lock guard failed because the row is no longer live.
fn bot_guard_missing(err: &DbError) -> bool {
    matches!(
        err,
        DbError::InvalidInput(message)
            if message.contains("missing row") && message.contains("from step 0")
    )
}

fn rows_at<'a>(
    results: &'a [DbTransactionStepResult],
    index: usize,
) -> ServiceResult<&'a [DbRow]> {
    match results.get(index) {
        Some(DbTransactionStepResult::Rows(rows)) => Ok(rows),
        _ => Err(invalid_result()),
    }
}

fn lock_suffix(flavor: DbSqlFlavor) -> &'static str {
    match flavor {
        DbSqlFlavor::Mysql => " FOR UPDATE",
        DbSqlFlavor::Sqlite => "",
    }
}

/// Result of the narrow pre-read (one indexed query).
enum PreRead {
    MissingBot,
    NoPolicy,
    Existing(ExistingPolicy),
}

struct ExistingPolicy {
    id: u64,
    raw: String,
    revision: u64,
    granted: bool,
}

/// Decisions inside the Bot-locked transaction:
/// the original state must still match the pre-read.
enum WritePlan {
    /// Existing profile whose value already matches: verify only.
    VerifyOnly(ExistingPolicy),
    /// Existing profile that needs a revision CAS.
    Update { original: ExistingPolicy, raw: String, digest: String },
    /// No profile yet: explicit insert of the Owner-requested value.
    Insert { raw: String, digest: String },
}

enum SaveOutcome {
    Saved(PolicyWrite),
    Missing,
    Retry(DbError),
}

pub struct DbBotPolicyStore {
    pub(super) db: std::sync::Arc<dyn DbPlugin>,
    flavor: DbSqlFlavor,
    env: String,
}

impl DbBotPolicyStore {
    pub fn new(db: std::sync::Arc<dyn DbPlugin>, flavor: DbSqlFlavor, env: String) -> Self {
        Self { db, flavor, env }
    }

    pub fn mysql(db: std::sync::Arc<dyn DbPlugin>, env: String) -> Self {
        Self::new(db, DbSqlFlavor::Mysql, env)
    }

    pub fn sqlite(db: std::sync::Arc<dyn DbPlugin>, env: String) -> Self {
        Self::new(db, DbSqlFlavor::Sqlite, env)
    }

    pub fn flavor(&self) -> DbSqlFlavor {
        self.flavor
    }

    pub fn env(&self) -> &str {
        &self.env
    }

    async fn query(&self, operation: &'static str, statement: DbStatement) -> ServiceResult<Vec<DbRow>> {
        self.db.query(statement).await.map_err(|err| {
            warn!(operation, error = %err, "db_bot_policy: query failed");
            service_db_error(operation, err)
        })
    }

    fn policy_read_statement(&self, bot_id: &str) -> DbStatement {
        let sql = match self.flavor {
            DbSqlFlavor::Sqlite => {
                "SELECT id, rules_template, revision, status, is_default \
                 FROM permission_profiles \
                 WHERE env=? AND bot_id=? AND name='bot_policy' \
                 ORDER BY id"
            }
            DbSqlFlavor::Mysql => {
                "SELECT id, rules_template, revision, status, is_default \
                 FROM permission_profiles \
                 WHERE env=? AND bot_id=? \
                   AND CAST(name AS BINARY)=CAST('bot_policy' AS BINARY) \
                   AND CAST(env AS BINARY)=CAST(? AS BINARY) \
                   AND CAST(bot_id AS BINARY)=CAST(? AS BINARY) \
                 ORDER BY id FOR UPDATE"
            }
        };
        let mut params = vec![DbValue::from(self.env.as_str()), DbValue::from(bot_id)];
        if self.flavor == DbSqlFlavor::Mysql {
            params.push(DbValue::from(self.env.as_str()));
            params.push(DbValue::from(bot_id));
        }
        DbStatement::with_params(sql, params)
    }

    /// One narrow pre-read joining the live Bot to its policy row(s).
    ///
    /// Zero rows means the Bot is not a live entity Bot in this environment.
    /// The LEFT JOIN yields one NULL-policy row when the Bot has no policy.
    fn pre_read_statement(&self, bot_id: &str) -> DbStatement {
        let sql = match self.flavor {
            DbSqlFlavor::Sqlite => {
                "SELECT b.bot_uuid AS live_bot, p.id AS policy_id, \
                        p.is_default AS policy_default, \
                        p.rules_template AS policy_rules, p.revision AS policy_revision, \
                        p.status AS policy_status \
                 FROM bcs_bots b LEFT JOIN permission_profiles p \
                   ON p.env=b.env AND p.bot_id=b.bot_uuid AND p.name='bot_policy' \
                 WHERE b.env=? AND b.bot_uuid=? AND b.actor_kind='bot' AND b.is_deleted=0 \
                 ORDER BY p.id"
            }
            DbSqlFlavor::Mysql => {
                "SELECT b.bot_uuid AS live_bot, p.id AS policy_id, \
                        p.is_default AS policy_default, \
                        p.rules_template AS policy_rules, p.revision AS policy_revision, \
                        p.status AS policy_status \
                 FROM bcs_bots b LEFT JOIN permission_profiles p \
                   ON p.env=b.env AND p.bot_id=b.bot_uuid \
                  AND CAST(p.name AS BINARY)=CAST('bot_policy' AS BINARY) \
                  AND CAST(p.env AS BINARY)=CAST(b.env AS BINARY) \
                  AND CAST(p.bot_id AS BINARY)=CAST(b.bot_uuid AS BINARY) \
                 WHERE b.env=? AND b.bot_uuid=? AND b.actor_kind='bot' AND b.is_deleted=0 \
                   AND CAST(b.env AS BINARY)=CAST(? AS BINARY) \
                   AND CAST(b.bot_uuid AS BINARY)=CAST(? AS BINARY) \
                 ORDER BY p.id"
            }
        };
        let mut params = vec![DbValue::from(self.env.as_str()), DbValue::from(bot_id)];
        if self.flavor == DbSqlFlavor::Mysql {
            params.push(DbValue::from(self.env.as_str()));
            params.push(DbValue::from(bot_id));
        }
        DbStatement::with_params(sql, params)
    }

    /// Bot-row lock guard. Returns one row (`1 AS ok`) only for a live entity
    /// Bot; a `FOR UPDATE` suffix makes MySQL hold the row lock until commit.
    fn bot_lock_statement(&self, bot_id: &str) -> DbStatement {
        let lock = lock_suffix(self.flavor);
        let sql = match self.flavor {
            DbSqlFlavor::Sqlite => format!(
                "SELECT 1 AS ok FROM bcs_bots \
                 WHERE env=? AND bot_uuid=? AND actor_kind='bot' AND is_deleted=0 LIMIT 1{lock}"
            ),
            DbSqlFlavor::Mysql => format!(
                "SELECT 1 AS ok FROM bcs_bots \
                 WHERE env=? AND bot_uuid=? AND actor_kind='bot' AND is_deleted=0 \
                   AND CAST(env AS BINARY)=CAST(? AS BINARY) \
                   AND CAST(bot_uuid AS BINARY)=CAST(? AS BINARY) LIMIT 1{lock}"
            ),
        };
        let mut params = vec![DbValue::from(self.env.as_str()), DbValue::from(bot_id)];
        if self.flavor == DbSqlFlavor::Mysql {
            params.push(DbValue::from(self.env.as_str()));
            params.push(DbValue::from(bot_id));
        }
        DbStatement::with_params(sql, params)
    }

    /// Readback of the single active policy value, used inside the write
    /// transaction.
    fn readback_statement(&self, bot_id: &str) -> DbStatement {
        let sql = match self.flavor {
            DbSqlFlavor::Sqlite => {
                "SELECT rules_template FROM permission_profiles \
                 WHERE env=? AND bot_id=? AND name='bot_policy' AND is_default=0 \
                   AND status='active' ORDER BY id LIMIT 2"
            }
            DbSqlFlavor::Mysql => {
                "SELECT rules_template FROM permission_profiles \
                 WHERE env=? AND bot_id=? \
                   AND CAST(name AS BINARY)=CAST('bot_policy' AS BINARY) AND is_default=0 \
                   AND CAST(status AS BINARY)=CAST('active' AS BINARY) \
                   AND CAST(env AS BINARY)=CAST(? AS BINARY) \
                   AND CAST(bot_id AS BINARY)=CAST(? AS BINARY) \
                 ORDER BY id LIMIT 2"
            }
        };
        let mut params = vec![DbValue::from(self.env.as_str()), DbValue::from(bot_id)];
        if self.flavor == DbSqlFlavor::Mysql {
            params.push(DbValue::from(self.env.as_str()));
            params.push(DbValue::from(bot_id));
        }
        DbStatement::with_params(sql, params)
    }

    // Provider reactivation always appends an initialize event in the same
    // transaction as restoring the Bot. Count those immutable events only:
    // ownership_version resets, profile IDs are reused and transfers must not
    // invalidate an in-flight operation. No actor/subject grants access here.
    fn epoch_statement(&self, bot_id: &str, expected: Option<u64>) -> DbStatement {
        let mut params = vec![DbValue::from(self.env.as_str()), DbValue::from(bot_id)];
        let predicate = match self.flavor {
            DbSqlFlavor::Sqlite => "env=? AND bot_id=?",
            DbSqlFlavor::Mysql => {
                params.extend_from_within(..);
                "env=? AND bot_id=? AND CAST(env AS BINARY)=CAST(? AS BINARY) \
                 AND CAST(bot_id AS BINARY)=CAST(? AS BINARY)"
            }
        };
        let from = format!("FROM bot_authority_changes WHERE {predicate} \
            AND sequence=0 AND action='initialize' AND actor_kind='provider'");
        match expected {
            None => DbStatement::with_params(format!("SELECT COUNT(*) AS epoch {from}"), params),
            Some(epoch) => {
                let mut bindings = vec![
                    DbTransactionParam::query_result(0, 0, "ok"),
                    DbTransactionParam::value(epoch),
                ];
                bindings.extend(params.into_iter().map(DbTransactionParam::value));
                DbStatement::with_transaction_params(
                    format!("SELECT CASE WHEN ?=1 AND COUNT(*)=? THEN 1 END AS checked_guard {from}"),
                    bindings,
                ).with_transaction_u64_columns(["checked_guard"])
            }
        }
    }

    fn guard_steps(&self, bot_id: &str, epoch: u64) -> Vec<DbTransactionStep> {
        vec![
            DbTransactionStep::Query(self.bot_lock_statement(bot_id)),
            // The first consistent read runs AFTER locking the live Bot.
            // A missing Bot fails binding; a changed registration aborts the transaction.
            DbTransactionStep::Query(self.epoch_statement(bot_id, Some(epoch))),
        ]
    }

    /// Re-locks the policy row set and verifies the pre-read state inside the
    /// Bot lock: exactly one row, same id/revision/original bytes, active.
    fn existing_guard_steps(&self, bot_id: &str, original: &ExistingPolicy, epoch: u64) -> Vec<DbTransactionStep> {
        let mut steps = self.guard_steps(bot_id, epoch);
        steps.push(DbTransactionStep::Query(self.policy_read_statement(bot_id)));
        steps.push(DbTransactionStep::Query(
            DbStatement::with_transaction_params(
                "SELECT ? AS first_id, ? AS extra_id",
                vec![DbTransactionParam::query_result(2, 0, "id")],
            )
            .bind_optional_query_result(2, 1, "id", 0_u64),
        ));
        let raw_eq = match self.flavor {
            DbSqlFlavor::Sqlite => "? = ?",
            DbSqlFlavor::Mysql => "CAST(? AS BINARY) = CAST(? AS BINARY)",
        };
        let status_eq = match self.flavor {
            DbSqlFlavor::Sqlite => "? = 'active'",
            DbSqlFlavor::Mysql => "CAST(? AS BINARY) = CAST('active' AS BINARY)",
        };
        steps.push(DbTransactionStep::Query(
            DbStatement::with_transaction_params(
                format!(
                    "SELECT CASE WHEN ? = 0 AND ? = ? AND ? = ? AND {raw_eq} \
                     AND {status_eq} AND ?=0 THEN 1 END AS ok"
                ),
                vec![
                    DbTransactionParam::query_result(3, 0, "extra_id"),
                    DbTransactionParam::value(DbValue::from(original.id)),
                    DbTransactionParam::query_result(3, 0, "first_id"),
                    DbTransactionParam::value(DbValue::from(original.revision)),
                    DbTransactionParam::query_result(2, 0, "revision"),
                    DbTransactionParam::value(DbValue::from(original.raw.as_str())),
                    DbTransactionParam::query_result(2, 0, "rules_template"),
                    DbTransactionParam::query_result(2, 0, "status"),
                    DbTransactionParam::query_result(2, 0, "is_default"),
                ],
            )
            .with_transaction_u64_columns(["ok"]),
        ));
        steps
    }

    /// Initialization guard: the in-lock re-check must still return no policy
    /// row. A concurrent initializer's committed row rolls this transaction
    /// back (known rollback) so the caller can re-read its value.
    fn no_policy_guard_step(&self, bot_id: &str, steps: &mut Vec<DbTransactionStep>) {
        steps.push(DbTransactionStep::Query(self.policy_read_statement(bot_id)));
        steps.push(DbTransactionStep::Query(
            DbStatement::with_transaction_params(
                "SELECT CASE WHEN ? IS NULL THEN 1 END AS ok",
                Vec::new(),
            )
            .bind_optional_query_result(2, 0, "id", DbValue::Null)
            .with_transaction_u64_columns(["ok"]),
        ));
    }

    async fn pre_read(&self, bot_id: &str) -> ServiceResult<PreRead> {
        let rows = self
            .query("bot_policy_pre_read", self.pre_read_statement(bot_id))
            .await?;
        if rows.is_empty() {
            return Ok(PreRead::MissingBot);
        }
        let policies: Vec<&DbRow> = rows
            .iter()
            .filter(|row| !matches!(row.get("policy_id"), None | Some(DbValue::Null)))
            .collect();
        match policies.as_slice() {
            [] => Ok(PreRead::NoPolicy),
            [row] => {
                if required_u64(row, "policy_default")? != 0 {
                    // The name identifies the policy; the default flag must be clear.
                    return Err(invalid_policy());
                }
                let status = required_string(row, "policy_status")?;
                if status != "active" {
                    // A live Bot with a tombstoned policy never resurrects.
                    return Err(invalid_policy());
                }
                let raw = required_string(row, "policy_rules")?;
                let granted = policy_value(Some(&raw))?.ok_or_else(invalid_policy)?;
                Ok(PreRead::Existing(ExistingPolicy {
                    id: required_u64(row, "policy_id")?,
                    raw,
                    revision: required_u64(row, "policy_revision")?,
                    granted,
                }))
            }
            _ => Err(invalid_policy()),
        }
    }

    fn decode_readback(&self, rows: &[DbRow], expected: Option<bool>) -> ServiceResult<bool> {
        if rows.len() != 1 {
            return Err(invalid_result());
        }
        let raw = required_string(&rows[0], "rules_template")?;
        let value = policy_value(Some(&raw))?.ok_or_else(invalid_result)?;
        if expected.is_some_and(|expected| expected != value) {
            return Err(ServiceError::InternalError(
                "bot_policy value did not persist as requested".into(),
            ));
        }
        Ok(value)
    }

    async fn ensure_once(&self, bot_id: &str, epoch: u64) -> ServiceResult<PolicyWrite> {
        match self.pre_read(bot_id).await? {
            PreRead::MissingBot => Ok(PolicyWrite::Missing),
            PreRead::Existing(policy) => {
                let steps = self.existing_guard_steps(bot_id, &policy, epoch);
                match self.db.transaction(steps).await {
                    Ok(_) => Ok(PolicyWrite::Saved(policy.granted)),
                    Err(err) if bot_guard_missing(&err) => Ok(PolicyWrite::Missing),
                    // A pre-read the in-lock guard can no longer confirm
                    // (concurrent write, deleted row, NULL `ok`) is a known
                    // rollback: the old value is never reused.
                    Err(err) if is_retryable(&err) => Ok(PolicyWrite::Conflict),
                    Err(err) => {
                        warn!(operation = "ensure", error = %err, "db_bot_policy: transaction failed");
                        Err(service_db_error("ensure", err))
                    }
                }
            }
            PreRead::NoPolicy => {
                let mut steps = self.guard_steps(bot_id, epoch);
                self.no_policy_guard_step(bot_id, &mut steps);
                steps.push(DbTransactionStep::Execute(seed_statement(
                    self.flavor,
                    &self.env,
                    &[bot_id.to_string()],
                )));
                let readback = steps.len();
                steps.push(DbTransactionStep::Query(self.readback_statement(bot_id)));
                steps.push(DbTransactionStep::Query(DbStatement::with_transaction_params(
                    "SELECT ? AS checked_value",
                    vec![DbTransactionParam::query_result(readback, 0, "rules_template")],
                )));
                match self.db.transaction(steps).await {
                    Ok(results) => {
                        let value = self.decode_readback(rows_at(&results, readback)?, None)?;
                        Ok(PolicyWrite::Saved(value))
                    }
                    Err(err) if bot_guard_missing(&err) => Ok(PolicyWrite::Missing),
                    Err(err) if is_retryable(&err) => {
                        // A concurrent initializer committed first: its value
                        // is authoritative. Re-read once and return it.
                        match self.pre_read(bot_id).await? {
                            PreRead::MissingBot => Ok(PolicyWrite::Missing),
                            PreRead::Existing(policy) => {
                                if self.registration_epoch(bot_id).await? != epoch {
                                    return Ok(PolicyWrite::Conflict);
                                }
                                Ok(PolicyWrite::Saved(policy.granted))
                            }
                            PreRead::NoPolicy => {
                                warn!(error = %err, "db_bot_policy: ensure race did not resolve");
                                Err(service_db_error("ensure", err))
                            }
                        }
                    }
                    Err(err) => {
                        warn!(operation = "ensure", error = %err, "db_bot_policy: transaction failed");
                        Err(service_db_error("ensure", err))
                    }
                }
            }
        }
    }

    fn insert_statement(&self, bot_id: &str, raw: &str, digest: &str, actor: &str) -> DbStatement {
        DbStatement::with_params(
            "INSERT INTO permission_profiles \
               (bot_id,env,name,is_default,status,rules_template,revision,digest,\
                created_by,updated_by) \
             VALUES (?,?,'bot_policy',0,'active',?,1,?,?,?)",
            vec![
                DbValue::from(bot_id),
                DbValue::from(self.env.as_str()),
                DbValue::from(raw),
                DbValue::from(digest),
                DbValue::from(actor),
                DbValue::from(actor),
            ],
        )
    }

    fn update_statement(
        &self,
        bot_id: &str,
        original: &ExistingPolicy,
        raw: &str,
        digest: &str,
        actor: &str,
    ) -> DbStatement {
        let sql = match self.flavor {
            DbSqlFlavor::Sqlite => {
                "UPDATE permission_profiles SET rules_template=?, revision=revision+1, \
                   digest=?, updated_by=?, gmt_modified=CURRENT_TIMESTAMP \
                 WHERE id=? AND env=? AND bot_id=? AND name='bot_policy' AND is_default=0 \
                   AND status='active' AND revision=?"
            }
            DbSqlFlavor::Mysql => {
                "UPDATE permission_profiles SET rules_template=?, revision=revision+1, \
                   digest=?, updated_by=?, gmt_modified=CURRENT_TIMESTAMP \
                 WHERE id=? AND env=? AND CAST(env AS BINARY)=CAST(? AS BINARY) \
                   AND bot_id=? AND CAST(bot_id AS BINARY)=CAST(? AS BINARY) \
                   AND CAST(name AS BINARY)=CAST('bot_policy' AS BINARY) AND is_default=0 \
                   AND CAST(status AS BINARY)=CAST('active' AS BINARY) AND revision=?"
            }
        };
        let mut params = vec![
            DbValue::from(raw),
            DbValue::from(digest),
            DbValue::from(actor),
            DbValue::from(original.id),
            DbValue::from(self.env.as_str()),
        ];
        if self.flavor == DbSqlFlavor::Mysql {
            params.push(DbValue::from(self.env.as_str()));
        }
        params.push(DbValue::from(bot_id));
        if self.flavor == DbSqlFlavor::Mysql {
            params.push(DbValue::from(bot_id));
        }
        params.push(DbValue::from(original.revision));
        DbStatement::with_params(sql, params)
    }

    async fn save_once(&self, change: &PolicyChange, epoch: u64) -> ServiceResult<SaveOutcome> {
        let pre = self.pre_read(&change.id).await?;
        let plan = match &pre {
            PreRead::MissingBot => return Ok(SaveOutcome::Missing),
            PreRead::NoPolicy => {
                let raw = merge_policy(None, change.value)?.ok_or_else(invalid_policy)?;
                let digest = sha256_hex(&raw);
                WritePlan::Insert { raw, digest }
            }
            PreRead::Existing(policy) => match merge_policy(Some(&policy.raw), change.value)? {
                None => WritePlan::VerifyOnly(ExistingPolicy {
                    id: policy.id,
                    raw: policy.raw.clone(),
                    revision: policy.revision,
                    granted: policy.granted,
                }),
                Some(raw) => {
                    let digest = sha256_hex(&raw);
                    WritePlan::Update {
                        original: ExistingPolicy {
                            id: policy.id,
                            raw: policy.raw.clone(),
                            revision: policy.revision,
                            granted: policy.granted,
                        },
                        raw,
                        digest,
                    }
                }
            },
        };

        let mut steps = match &plan {
            WritePlan::VerifyOnly(original) | WritePlan::Update { original, .. } => {
                self.existing_guard_steps(&change.id, original, epoch)
            }
            WritePlan::Insert { .. } => {
                let mut steps = self.guard_steps(&change.id, epoch);
                self.no_policy_guard_step(&change.id, &mut steps);
                steps
            }
        };

        match &plan {
            WritePlan::Update {
                original,
                raw,
                digest,
            } => steps.push(DbTransactionStep::ExecuteChecked {
                statement: self.update_statement(
                    &change.id,
                    original,
                    raw,
                    digest,
                    &change.actor,
                ),
                expected_affected_rows: 1,
            }),
            WritePlan::Insert { raw, digest } => steps.push(DbTransactionStep::ExecuteChecked {
                statement: self.insert_statement(&change.id, raw, digest, &change.actor),
                expected_affected_rows: 1,
            }),
            WritePlan::VerifyOnly(_) => {}
        }

        let readback = steps.len();
        steps.push(DbTransactionStep::Query(self.readback_statement(&change.id)));
        steps.push(DbTransactionStep::Query(DbStatement::with_transaction_params(
            "SELECT ? AS checked_value",
            vec![DbTransactionParam::query_result(readback, 0, "rules_template")],
        )));

        match self.db.transaction(steps).await {
            Ok(results) => {
                let value = self.decode_readback(rows_at(&results, readback)?, Some(change.value))?;
                Ok(SaveOutcome::Saved(PolicyWrite::Saved(value)))
            }
            Err(err) if bot_guard_missing(&err) => Ok(SaveOutcome::Missing),
            Err(err) => Ok(SaveOutcome::Retry(err)),
        }
    }
}

#[async_trait]
impl BotPolicyRepoPort for DbBotPolicyStore {
    async fn facts(&self, ids: &[String]) -> ServiceResult<Vec<BotPolicyFact>> {
        if ids.is_empty() {
            return Ok(Vec::new());
        }
        if ids.len() > POLICY_BATCH {
            return Err(ServiceError::InvalidOperation {
                message: format!(
                    "bot_policy batches carry at most {POLICY_BATCH} ids; got {}",
                    ids.len()
                ),
                request_id: None,
            });
        }
        let mut keys = ids.to_vec();
        keys.sort_unstable();
        keys.dedup();
        let rows = self
            .query(
                "bot_policy_facts",
                facts_statement(self.flavor, &self.env, &keys),
            )
            .await?;
        let facts = decode_facts(&rows)?;
        for fact in &facts {
            if keys.binary_search(&fact.id).is_err() {
                return Err(invalid_result());
            }
        }
        Ok(facts)
    }

    async fn registration_epoch(&self, id: &str) -> ServiceResult<u64> {
        let rows = self.query("policy_registration", self.epoch_statement(id, None)).await?;
        required_u64(rows.first().ok_or_else(invalid_result)?, "epoch")
    }

    async fn ensure_at(&self, id: &str, epoch: u64) -> ServiceResult<PolicyWrite> {
        self.ensure_once(id, epoch).await
    }

    async fn save_at(&self, change: &PolicyChange, epoch: u64) -> ServiceResult<PolicyWrite> {
        for attempt in 0..2 {
            match self.save_once(change, epoch).await? {
                SaveOutcome::Saved(write) => return Ok(write),
                SaveOutcome::Missing => return Ok(PolicyWrite::Missing),
                SaveOutcome::Retry(err) if is_retryable(&err) && attempt == 0 => {
                    // Known rollback (concurrent profile update / first GET).
                    // Re-read the current bytes and merge once more.
                    continue;
                }
                SaveOutcome::Retry(err) if is_retryable(&err) => {
                    warn!(operation = "save", error = %err, "db_bot_policy: conflict");
                    return Ok(PolicyWrite::Conflict);
                }
                SaveOutcome::Retry(err) => {
                    warn!(operation = "save", error = %err, "db_bot_policy: transaction failed");
                    return Err(service_db_error("save", err));
                }
            }
        }
        Err(ServiceError::InternalError(
            "bot_policy concurrent update".into(),
        ))
    }
}
