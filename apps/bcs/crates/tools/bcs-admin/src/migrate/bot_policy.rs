//! Guarded DDL for MySQL/OceanBase migration 054 (`bot_policy_profile`).
//!
//! The ALTER swaps the `permission_profiles` unique key in one statement and
//! must run in a write-stop window. This module only decides whether the
//! statements may execute:
//!
//! - the complete pre-054 shape (4-column unique key, no `bot_policy_slot`)
//!   executes the ALTER;
//! - the complete post-054 shape (5-column unique key, expected generated
//!   column) records the version without replaying DDL, which covers a
//!   completed body whose history row was lost;
//! - a pre-existing `bot_policy` name, a half-applied shape or a missing index
//!   is refused so the operator can inspect before any DDL runs.
//!
//! A version already recorded never reaches this path; it goes through the
//! ordinary checksum validation instead, so normal policy write traffic does
//! not trip the reserved-name guard.

use anyhow::{Context, Result, bail};
use bcs_db_api::{DbPlugin, DbStatement, db_get_column};

pub(super) const MIGRATION_VERSION: u16 = 54;

const OLD_INDEX_COLUMNS: [&str; 4] = ["bot_id", "env", "is_default", "status"];
const TARGET_INDEX_COLUMNS: [&str; 5] = ["bot_id", "env", "is_default", "status", "bot_policy_slot"];

struct IndexShape {
    unique: bool,
    columns: Vec<String>,
}

struct GeneratedColumn {
    data_type: String,
    extra: String,
    expression: String,
}

/// Return whether migration 054 must execute its DDL.
pub(super) async fn needs_ddl(db: &dyn DbPlugin) -> Result<bool> {
    let reserved = db
        .query(DbStatement::new(
            "SELECT id FROM permission_profiles \
             WHERE CAST(name AS BINARY)=CAST('bot_policy' AS BINARY) LIMIT 1",
        ))
        .await
        .context("query reserved bot_policy permission profile name")?;
    if !reserved.is_empty() {
        bail!(
            "permission_profiles already contains a row named 'bot_policy'; \
             resolve the reserved-name conflict before applying migration 054"
        );
    }

    let index = index_shape(db).await?;
    let generated = generated_column(db).await?;
    match generated.as_ref() {
        None if index.unique && index.columns == OLD_INDEX_COLUMNS => Ok(true),
        Some(column)
            if index.unique
                && index.columns == TARGET_INDEX_COLUMNS
                && is_expected_generated(column) =>
        {
            Ok(false)
        }
        _ => bail!(
            "permission_profiles is not in the complete pre-054 or post-054 shape: \
             index unique={}, columns={:?}, bot_policy_slot={}; refusing migration 054",
            index.unique,
            index.columns,
            generated.is_some()
        ),
    }
}

async fn index_shape(db: &dyn DbPlugin) -> Result<IndexShape> {
    let rows = db
        .query(DbStatement::new(
            "SELECT index_name, non_unique, seq_in_index, column_name \
             FROM information_schema.statistics \
             WHERE table_schema=DATABASE() AND table_name='permission_profiles' \
               AND index_name='uk_profile_bot_env_default' ORDER BY seq_in_index",
        ))
        .await
        .context("query permission_profiles.uk_profile_bot_env_default")?;
    let mut shape = IndexShape {
        unique: !rows.is_empty(),
        columns: Vec::with_capacity(rows.len()),
    };
    for row in &rows {
        if db_get_column::<i64>(row, "non_unique")? != 0 {
            shape.unique = false;
        }
        shape
            .columns
            .push(db_get_column::<String>(row, "column_name")?);
    }
    Ok(shape)
}

async fn generated_column(db: &dyn DbPlugin) -> Result<Option<GeneratedColumn>> {
    let rows = db
        .query(DbStatement::new(
            "SELECT data_type, extra, generation_expression \
             FROM information_schema.columns \
             WHERE table_schema=DATABASE() AND table_name='permission_profiles' \
               AND column_name='bot_policy_slot'",
        ))
        .await
        .context("query permission_profiles.bot_policy_slot")?;
    rows.first()
        .map(|row| {
            Ok(GeneratedColumn {
                data_type: db_get_column(row, "data_type")?,
                extra: db_get_column(row, "extra")?,
                expression: db_get_column(row, "generation_expression")?,
            })
        })
        .transpose()
}

fn is_expected_generated(column: &GeneratedColumn) -> bool {
    let expression = column
        .expression
        .chars()
        .filter(|ch| !ch.is_whitespace())
        .collect::<String>()
        .to_ascii_lowercase();
    column.data_type.eq_ignore_ascii_case("tinyint")
        && column.extra.to_ascii_uppercase().contains("GENERATED")
        && expression.contains("is_default")
        && expression.contains("bot_policy")
        && expression.contains("binary")
        && expression.contains("then1else0")
}
