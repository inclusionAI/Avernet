//! Guarded DDL for MySQL/OceanBase migration 054 (`bot_policy_profile`).
//!
//! The ALTER swaps the `permission_profiles` unique key in one statement and
//! must run in a write-stop window. This module only decides whether the
//! statements may execute:
//!
//! - the post-054 (bot_id, env, name, status) unique key records the
//!   version without replaying DDL, which covers a
//!   completed body whose history row was lost — policy rows already present
//!   in that shape are normal, never a conflict;
//! - the pre-054 (bot_id, env, is_default, status) unique key
//!   executes the ALTER, but only after the reserved-name guard passes;
//! - a pre-existing `bot_policy` name on the pre-054 shape, a half-applied
//!   shape or a missing index is refused so the operator can inspect before
//!   any DDL runs.
//!
//! A version already recorded never reaches this path; it goes through the
//! ordinary checksum validation instead, so normal policy write traffic does
//! not trip the reserved-name guard.

use anyhow::{Context, Result, bail};
use bcs_db_api::{DbPlugin, DbStatement, db_get_column};

pub(super) const MIGRATION_VERSION: u16 = 54;

const OLD_INDEX_COLUMNS: [&str; 4] = ["bot_id", "env", "is_default", "status"];
const TARGET_INDEX_COLUMNS: [&str; 4] = ["bot_id", "env", "name", "status"];

/// Return whether migration 054 must execute its DDL.
pub(super) async fn needs_ddl(db: &dyn DbPlugin) -> Result<bool> {
    // Shape first: a completed 054 body whose history row was lost must
    // converge through the history-write-only branch, and policy rows already
    // present in that shape are normal data, never a reserved-name conflict.
    let rows = db
        .query(DbStatement::new(
            "SELECT non_unique AS non_unique, column_name AS column_name, sub_part AS sub_part \
             FROM information_schema.statistics \
             WHERE table_schema=DATABASE() AND table_name='permission_profiles' \
               AND index_name='uk_profile_bot_env_default' ORDER BY seq_in_index",
        ))
        .await
        .context("query permission_profiles.uk_profile_bot_env_default")?;
    let mut columns = Vec::with_capacity(rows.len());
    let mut full_unique = true;
    for row in &rows {
        if db_get_column::<i64>(row, "non_unique")? != 0 || row.get_i64("sub_part")?.is_some() {
            full_unique = false;
        }
        columns.push(db_get_column::<String>(row, "column_name")?);
    }
    if full_unique && columns == TARGET_INDEX_COLUMNS {
        return Ok(false);
    }
    if !full_unique || columns != OLD_INDEX_COLUMNS {
        bail!(
            "permission_profiles is not in the complete pre-054 or post-054 shape: \
             full unique key={full_unique}, columns={columns:?}; refusing migration 054"
        );
    }

    // Only the pre-054 shape (about to run the ALTER) enforces the
    // reserved-name guard.
    let reserved = db
        .query(DbStatement::new(
            "SELECT id FROM permission_profiles WHERE name='bot_policy' LIMIT 1",
        ))
        .await
        .context("query reserved bot_policy permission profile name")?;
    if !reserved.is_empty() {
        bail!(
            "permission_profiles already contains a row named 'bot_policy'; \
             resolve the reserved-name conflict before applying migration 054"
        );
    }
    Ok(true)
}

#[cfg(test)]
mod tests {
    use std::collections::BTreeMap;

    use async_trait::async_trait;
    use bcs_db_api::{
        DbExecuteResult, DbHealth, DbPlugin, DbResult, DbRow, DbStatement,
        DbTransactionStep, DbTransactionStepResult, DbValue,
    };

    use super::{OLD_INDEX_COLUMNS, TARGET_INDEX_COLUMNS, needs_ddl};

    /// Canned `information_schema` answers plus the reserved-name row count.
    #[derive(Default)]
    struct ShapeDb {
        reserved_rows: usize,
        index_columns: Vec<&'static str>,
        index_unique: bool,
        prefix: bool,
    }

    impl ShapeDb {
        fn old_shape() -> Self {
            Self {
                index_columns: OLD_INDEX_COLUMNS.to_vec(),
                index_unique: true,
                ..Default::default()
            }
        }

        fn target_shape() -> Self {
            Self {
                index_columns: TARGET_INDEX_COLUMNS.to_vec(),
                index_unique: true,
                ..Default::default()
            }
        }
    }

    #[async_trait]
    impl DbPlugin for ShapeDb {
        async fn query(&self, statement: DbStatement) -> DbResult<Vec<DbRow>> {
            let sql = statement.sql().to_string();
            if sql.contains("information_schema.statistics") {
                return Ok(self
                    .index_columns
                    .iter()
                    .map(|column| {
                        DbRow::new(BTreeMap::from([
                            (
                                "non_unique".to_string(),
                                DbValue::from(i64::from(!self.index_unique)),
                            ),
                            ("column_name".to_string(), DbValue::from(*column)),
                            ("sub_part".to_string(), if self.prefix { DbValue::from(4_i64) } else { DbValue::Null }),
                        ]))
                    })
                    .collect());
            }
            if sql.contains("permission_profiles") {
                return Ok((0..self.reserved_rows as i64)
                    .map(|id| {
                        DbRow::new(BTreeMap::from([(
                            "id".to_string(),
                            DbValue::from(id + 1),
                        )]))
                    })
                    .collect());
            }
            Ok(Vec::new())
        }

        async fn execute(&self, _statement: DbStatement) -> DbResult<DbExecuteResult> {
            unimplemented!("shape stub")
        }

        async fn health_check(&self) -> DbResult<DbHealth> {
            Ok(DbHealth::healthy())
        }

        async fn transaction(
            &self,
            _steps: Vec<DbTransactionStep>,
        ) -> DbResult<Vec<DbTransactionStepResult>> {
            unimplemented!("shape stub")
        }
    }

    #[tokio::test]
    async fn old_shape_without_reserved_rows_runs_the_ddl() {
        let db = ShapeDb::old_shape();
        assert!(needs_ddl(&db).await.expect("old shape runs the ALTER"));
    }

    #[tokio::test]
    async fn old_shape_with_a_reserved_name_is_refused() {
        let db = ShapeDb {
            reserved_rows: 1,
            ..ShapeDb::old_shape()
        };
        let error = needs_ddl(&db).await.expect_err("reserved name blocks DDL");
        assert!(
            error.to_string().contains("already contains a row named 'bot_policy'"),
            "{error}"
        );
    }

    #[tokio::test]
    async fn complete_target_shape_records_the_missing_version_even_with_policy_rows() {
        // A completed-054 body whose history row was lost still converges:
        // normal policy rows must not trip the old-shape reserved-name guard.
        let db = ShapeDb {
            reserved_rows: 2,
            ..ShapeDb::target_shape()
        };
        assert!(!needs_ddl(&db).await.expect("target shape skips the DDL"));
        assert!(!needs_ddl(&ShapeDb::target_shape())
            .await
            .expect("target shape without policy rows also skips the DDL"));
    }

    #[tokio::test]
    async fn half_applied_shapes_are_refused() {
        for (name, db) in [
            (
                "name prefix instead of full column",
                ShapeDb {
                    prefix: true,
                    ..ShapeDb::target_shape()
                },
            ),
            (
                "wrong index order",
                ShapeDb {
                    index_columns: vec!["bot_id", "name", "env", "status"],
                    ..ShapeDb::old_shape()
                },
            ),
            (
                "non-unique target index",
                ShapeDb {
                    index_unique: false,
                    ..ShapeDb::target_shape()
                },
            ),
            ("no index at all", ShapeDb::default()),
        ] {
            let error = needs_ddl(&db).await.expect_err("half-applied shape: {name}");
            assert!(
                error
                    .to_string()
                    .contains("not in the complete pre-054 or post-054 shape"),
                "{name}: {error}"
            );
        }
    }
}
