//! Paged, idempotent backfill for the dedicated `bot_policy` profile.
//!
//! Only maintenance callers and the SQLite startup path use this module; the
//! request hot path never scans the Bot table. Pages follow
//! `bcs_bots.id > ? ORDER BY id LIMIT 100` on the store's fixed environment and
//! only consider live entity Bots.
//!
//! Classification reads the page's policy rows once and validates their raw
//! JSON through the T1 parser. A page containing an invalid record (corrupt
//! text, duplicate keys, tombstone, duplicate profile or `is_default=1`)
//! performs no writes and reports the count. Apply pages insert only missing
//! rows in one Bot-locked transaction, execute one conditional INSERT SELECT,
//! then verify every inserted ID's boolean in the same transaction; any
//! anomaly rolls the page back and stops the caller.

use std::collections::HashMap;

use bcs_db_api::{
    DbError, DbRow, DbSqlFlavor, DbStatement, DbTransactionParam, DbTransactionStep, DbValue,
};
use bcs_service_api::types::bot_policy::{merge_policy, policy_value, POLICY_BATCH, POLICY_NAME};
use bcs_service_api::{ServiceError, ServiceResult};
use tracing::warn;

use super::DbBotPolicyStore;
use crate::bot_policy_sql::seed_statement;
use crate::mapping::{required_string, required_u64, service_db_error};

/// One backfill page result. `missing` is the pre-write count; `inserted` is
/// only nonzero when `apply` is set and the page had no invalid record.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct BackfillPage {
    pub next_id: Option<u64>,
    pub scanned: usize,
    pub missing: usize,
    pub inserted: usize,
    pub invalid: usize,
}

struct PolicyRow {
    is_default: i64,
    status: String,
    raw: Option<String>,
}

impl DbBotPolicyStore {
    fn page_statement(&self, after_id: u64) -> DbStatement {
        let sql = match self.flavor() {
            DbSqlFlavor::Sqlite => {
                "SELECT id, bot_uuid FROM bcs_bots \
                 WHERE env=? AND actor_kind='bot' AND is_deleted=0 AND id > ? \
                 ORDER BY id LIMIT 100"
            }
            DbSqlFlavor::Mysql => {
                "SELECT id, bot_uuid FROM bcs_bots \
                 WHERE env=? AND actor_kind='bot' AND is_deleted=0 AND id > ? \
                   AND CAST(env AS BINARY)=CAST(? AS BINARY) \
                   AND CAST(actor_kind AS BINARY)=CAST('bot' AS BINARY) \
                 ORDER BY id LIMIT 100"
            }
        };
        let mut params = vec![DbValue::from(self.env()), DbValue::from(after_id)];
        if self.flavor() == DbSqlFlavor::Mysql {
            params.push(DbValue::from(self.env()));
        }
        DbStatement::with_params(sql, params)
    }

    fn classification_statement(&self, ids: &[String]) -> DbStatement {
        let placeholders = if ids.is_empty() {
            "NULL".to_string()
        } else {
            vec!["?"; ids.len()].join(", ")
        };
        let binary = if ids.is_empty() {
            "NULL".to_string()
        } else {
            vec!["CAST(? AS BINARY)"; ids.len()].join(", ")
        };
        let sql = match self.flavor() {
            DbSqlFlavor::Sqlite => format!(
                "SELECT bot_id, is_default, status, rules_template \
                 FROM permission_profiles \
                 WHERE env=? AND bot_id IN ({placeholders}) AND name='{POLICY_NAME}' \
                 ORDER BY bot_id, id"
            ),
            DbSqlFlavor::Mysql => format!(
                "SELECT bot_id, is_default, status, rules_template \
                 FROM permission_profiles \
                 WHERE env=? AND bot_id IN ({placeholders}) \
                   AND CAST(name AS BINARY)=CAST('{POLICY_NAME}' AS BINARY) \
                   AND CAST(env AS BINARY)=CAST(? AS BINARY) \
                   AND CAST(bot_id AS BINARY) IN ({binary}) \
                 ORDER BY bot_id, id"
            ),
        };
        let mut params = vec![DbValue::from(self.env())];
        params.extend(ids.iter().cloned().map(DbValue::from));
        if self.flavor() == DbSqlFlavor::Mysql {
            params.push(DbValue::from(self.env()));
            params.extend(ids.iter().cloned().map(DbValue::from));
        }
        DbStatement::with_params(sql, params)
    }

    /// Locks the page's live Bot rows in one statement (SQLite: the write
    /// transaction is the lock).
    fn page_lock_statement(&self, after_id: u64, last_id: u64, scanned: usize) -> DbStatement {
        let lock = match self.flavor() {
            DbSqlFlavor::Mysql => " FOR UPDATE",
            DbSqlFlavor::Sqlite => "",
        };
        let sql = match self.flavor() {
            DbSqlFlavor::Sqlite => format!(
                "SELECT id FROM bcs_bots \
                 WHERE env=? AND id > ? AND id <= ? AND actor_kind='bot' AND is_deleted=0 \
                 ORDER BY id LIMIT {scanned}{lock}"
            ),
            DbSqlFlavor::Mysql => format!(
                "SELECT id FROM bcs_bots \
                 WHERE env=? AND id > ? AND id <= ? AND actor_kind='bot' AND is_deleted=0 \
                   AND CAST(env AS BINARY)=CAST(? AS BINARY) \
                   AND CAST(actor_kind AS BINARY)=CAST('bot' AS BINARY) \
                 ORDER BY id LIMIT {scanned}{lock}"
            ),
        };
        let mut params = vec![
            DbValue::from(self.env()),
            DbValue::from(after_id),
            DbValue::from(last_id),
        ];
        if self.flavor() == DbSqlFlavor::Mysql {
            params.push(DbValue::from(self.env()));
        }
        DbStatement::with_params(sql, params)
    }

    /// One statement that fails (NULL `ok`, rejected by u64 validation) unless
    /// every missing ID now carries exactly one active policy with the boolean
    /// seeded from its CURRENT visibility.
    fn verification_statement(&self, ids: &[String], expected: usize) -> DbStatement {
        let yes = merge_policy(None, true)
            .expect("valid deterministic bot_policy seed")
            .expect("a missing text always produces a seed");
        let no = merge_policy(None, false)
            .expect("valid deterministic bot_policy seed")
            .expect("a missing text always produces a seed");
        let placeholders = if ids.is_empty() {
            "NULL".to_string()
        } else {
            vec!["?"; ids.len()].join(", ")
        };
        let binary = if ids.is_empty() {
            "NULL".to_string()
        } else {
            vec!["CAST(? AS BINARY)"; ids.len()].join(", ")
        };
        let raw_eq = match self.flavor() {
            DbSqlFlavor::Sqlite => "p.rules_template = ?",
            DbSqlFlavor::Mysql => "CAST(p.rules_template AS BINARY) = CAST(? AS BINARY)",
        };
        let public_eq = match self.flavor() {
            DbSqlFlavor::Sqlite => "b.visibility='public'",
            DbSqlFlavor::Mysql => "CAST(b.visibility AS BINARY)=CAST('public' AS BINARY)",
        };
        let non_public_eq = match self.flavor() {
            DbSqlFlavor::Sqlite => "b.visibility<>'public'",
            DbSqlFlavor::Mysql => "CAST(b.visibility AS BINARY)<>CAST('public' AS BINARY)",
        };
        let name_eq = match self.flavor() {
            DbSqlFlavor::Sqlite => "q.name='bot_policy'",
            DbSqlFlavor::Mysql => "CAST(q.name AS BINARY)=CAST('bot_policy' AS BINARY)",
        };
        let env_residual = match self.flavor() {
            DbSqlFlavor::Sqlite => "",
            DbSqlFlavor::Mysql => {
                " AND CAST(b.env AS BINARY)=CAST(? AS BINARY) \
                  AND CAST(b.bot_uuid AS BINARY) IN ("
            }
        };
        let mysql_tail = if self.flavor() == DbSqlFlavor::Mysql {
            format!("{env_residual}{binary})")
        } else {
            String::new()
        };
        let sql = format!(
            "SELECT CASE WHEN COUNT(*) = ? AND MIN(v.ok) = 1 AND MAX(v.ok) = 1 \
                          AND MIN(v.n) = 1 AND MAX(v.n) = 1 THEN 1 END AS ok \
             FROM (SELECT b.bot_uuid, \
                     CASE WHEN p.id IS NULL THEN 0 \
                          WHEN {public_eq} AND {raw_eq} THEN 1 \
                          WHEN {non_public_eq} AND {raw_eq} THEN 1 \
                          ELSE 0 END AS ok, \
                     (SELECT COUNT(*) FROM permission_profiles q \
                       WHERE q.env=b.env AND q.bot_id=b.bot_uuid AND {name_eq}) AS n \
                   FROM bcs_bots b LEFT JOIN permission_profiles p \
                     ON p.env=b.env AND p.bot_id=b.bot_uuid \
                    AND p.name='{POLICY_NAME}' AND p.is_default=0 AND p.status='active' \
                   WHERE b.env=? AND b.bot_uuid IN ({placeholders}) \
                     AND b.actor_kind='bot' AND b.is_deleted=0{mysql_tail}) v"
        );
        let mut params = Vec::new();
        params.push(DbValue::from(expected as u64));
        params.push(DbValue::from(yes));
        params.push(DbValue::from(no));
        params.push(DbValue::from(self.env()));
        params.extend(ids.iter().cloned().map(DbValue::from));
        if self.flavor() == DbSqlFlavor::Mysql {
            params.push(DbValue::from(self.env()));
            params.extend(ids.iter().cloned().map(DbValue::from));
        }
        DbStatement::with_params(sql, params).with_transaction_u64_columns(["ok"])
    }

    /// Classifies one page's policy rows. Returns the missing IDs and the
    /// invalid count; any invalid record suppresses writes for the page.
    fn classify(
        ids: &[String],
        rows: &[DbRow],
    ) -> ServiceResult<(Vec<String>, usize)> {
        let mut by_id: HashMap<String, Vec<PolicyRow>> = HashMap::new();
        for row in rows {
            let id = required_string(row, "bot_id")?;
            let is_default = row
                .get_i64("is_default")
                .map_err(|err| service_db_error("bot_policy_backfill", err))?
                .unwrap_or(0);
            let status = required_string(row, "status")?;
            let raw = row
                .get_string("rules_template")
                .map_err(|err| service_db_error("bot_policy_backfill", err))?;
            by_id
                .entry(id)
                .or_default()
                .push(PolicyRow {
                    is_default,
                    status,
                    raw,
                });
        }

        let mut missing = Vec::new();
        let mut invalid = 0usize;
        for id in ids {
            let Some(policies) = by_id.get(id) else {
                missing.push(id.clone());
                continue;
            };
            let valid = policies.len() == 1
                && policies[0].is_default == 0
                && policies[0].status == "active"
                && policies[0]
                    .raw
                    .as_deref()
                    .is_some_and(|raw| policy_value(Some(raw)).is_ok());
            if !valid {
                invalid += 1;
            }
        }
        Ok((missing, invalid))
    }

    async fn query_backfill_profiles(&self, ids: &[String]) -> ServiceResult<Vec<DbRow>> {
        self.db.query(self.classification_statement(ids)).await.map_err(|err| {
            warn!(error = %err, "db_bot_policy: backfill classification failed");
            service_db_error("backfill_page", err)
        })
    }

    /// Reads and optionally initializes one page of live entity Bots.
    pub async fn backfill_page(&self, after_id: u64, apply: bool) -> ServiceResult<BackfillPage> {
        let page = self
            .db
            .query(self.page_statement(after_id))
            .await
            .map_err(|err| {
                warn!(error = %err, "db_bot_policy: backfill page read failed");
                service_db_error("backfill_page", err)
            })?;
        let scanned = page.len();
        if scanned == 0 {
            return Ok(BackfillPage::default());
        }
        let mut ids = Vec::with_capacity(scanned);
        let mut last_id = after_id;
        for row in &page {
            last_id = required_u64(row, "id")?;
            ids.push(required_string(row, "bot_uuid")?);
        }
        let next_id = (scanned == POLICY_BATCH).then_some(last_id);

        let rows = self.query_backfill_profiles(&ids).await?;
        let (mut missing_ids, invalid) = Self::classify(&ids, &rows)?;
        let missing = missing_ids.len();

        if !apply || invalid > 0 || missing == 0 {
            return Ok(BackfillPage {
                next_id,
                scanned,
                missing,
                inserted: 0,
                invalid,
            });
        }

        missing_ids.sort_unstable();
        let insert = |keys: &[String]| {
            self.db.transaction(self.backfill_steps(after_id, last_id, scanned, keys))
        };
        let inserted = match insert(&missing_ids).await {
            Ok(_) => missing,
            // ExecuteChecked rolled the page back. A concurrent first GET or
            // PATCH can have filled a subset since classification. Only retry
            // once, after verifying those rows, never on a transport failure.
            Err(err @ DbError::ConditionFailed { expected, actual }) if actual < expected => {
                let rows = self.query_backfill_profiles(&missing_ids).await?;
                let (remaining, invalid) = Self::classify(&missing_ids, &rows)?;
                if invalid != 0 {
                    return Ok(BackfillPage { next_id, scanned, missing, inserted: 0, invalid });
                }
                if remaining.len() == missing {
                    return Err(service_db_error("backfill_page", err));
                }
                if !remaining.is_empty() {
                    insert(&remaining).await.map_err(|e| service_db_error("backfill_page", e))?;
                }
                remaining.len()
            }
            Err(err) => return Err(service_db_error("backfill_page", err)),
        };
        Ok(BackfillPage { next_id, scanned, missing, inserted, invalid: 0 })
    }

    fn backfill_steps(&self, after_id: u64, last_id: u64, scanned: usize, missing_ids: &[String]) -> Vec<DbTransactionStep> {
        let expected = missing_ids.len();
        vec![
            DbTransactionStep::Query(self.page_lock_statement(after_id, last_id, scanned)),
            DbTransactionStep::Query(DbStatement::with_transaction_params(
                "SELECT ? AS checked_lock",
                vec![DbTransactionParam::query_result(0, 0, "id")],
            )),
            DbTransactionStep::ExecuteChecked {
                statement: seed_statement(self.flavor(), self.env(), missing_ids),
                expected_affected_rows: expected as u64,
            },
            DbTransactionStep::Query(self.verification_statement(missing_ids, expected)),
        ]
    }

    /// SQLite-startup helper: apply every page, then re-scan with dry-run to
    /// prove `missing == 0` and `invalid == 0`. A restart resumes from zero;
    /// inserts are conditional and never overwrite existing values.
    pub async fn initialize_missing(&self) -> ServiceResult<()> {
        for apply in [true, false] {
            let mut after = 0;
            loop {
                let page = self.backfill_page(after, apply).await?;
                if page.invalid > 0 || (!apply && page.missing > 0) {
                    return Err(ServiceError::InternalError(
                        "incomplete bot policy backfill".into(),
                    ));
                }
                let Some(next) = page.next_id else { break };
                if next <= after {
                    return Err(ServiceError::InternalError(
                        "invalid backfill cursor".into(),
                    ));
                }
                after = next;
            }
        }
        Ok(())
    }
}
