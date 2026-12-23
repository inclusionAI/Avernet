//! Pure SQL builders for the dedicated `bot_policy` profile.
//!
//! These tests pin the statement shape the store depends on: parameterized
//! batch reads over live entity Bots, exact initialization-only seeding (no
//! overwrite upsert), per-row boolean decoding through the T1 policy parser,
//! and byte-exact MySQL residuals without interpolating user text.

#![allow(clippy::expect_used, clippy::unwrap_used)]

use std::collections::BTreeMap;

use bcs_db_api::{DbRow, DbSqlFlavor, DbValue};
use bcs_edge_permission_store::bot_policy_sql::{
    decode_facts, facts_statement, recheck_statement, seed_statement,
};
use bcs_service_api::types::bot_policy::{merge_policy, policy_value, BotPolicyFact};
use sha2::{Digest, Sha256};

fn sha256_hex(input: &str) -> String {
    let mut hasher = Sha256::new();
    hasher.update(input.as_bytes());
    hasher
        .finalize()
        .iter()
        .map(|byte| format!("{:02x}", byte))
        .collect()
}

fn ids(values: &[&str]) -> Vec<String> {
    values.iter().map(|value| (*value).to_string()).collect()
}

fn row(id: &str, raw: &str) -> DbRow {
    row_with_status(id, raw, "active")
}

fn row_with_status(id: &str, raw: &str, status: &str) -> DbRow {
    DbRow::new(BTreeMap::from([
        ("bot_uuid".to_string(), DbValue::from(id)),
        ("rules_template".to_string(), DbValue::from(raw)),
        ("status".to_string(), DbValue::from(status)),
        ("is_default".to_string(), DbValue::from(0_i64)),
    ]))
}

#[test]
fn facts_statement_parameterizes_the_env_and_ids() {
    let statement = facts_statement(DbSqlFlavor::Sqlite, "dev", &ids(&["b", "a"]));
    assert!(statement.sql().contains("b.bot_uuid,p.rules_template,p.status"));
    assert!(statement.sql().contains("b.bot_uuid IN (?, ?)"));
    assert!(statement.sql().contains("b.env=?"));
    assert!(statement.sql().contains("b.actor_kind='bot'"));
    assert!(statement.sql().contains("b.is_deleted=0"));
    assert!(statement.sql().contains("p.name='bot_policy'"));
    assert!(statement.sql().contains("p.status,p.is_default"));
    assert!(!statement.sql().contains("p.is_default=0"));
    assert!(
        !statement.sql().contains("p.status='active'"),
        "reserved-name history must join in any status so decoding can refuse it"
    );
    assert!(statement.sql().contains("ORDER BY b.bot_uuid"));
    assert!(!statement.sql().contains("'a'"));
    assert_eq!(
        statement.params(),
        &[
            DbValue::from("dev"),
            DbValue::from("b"),
            DbValue::from("a")
        ]
    );
}

#[test]
fn mysql_facts_statement_adds_binary_residuals() {
    let statement = facts_statement(DbSqlFlavor::Mysql, "dev", &ids(&["b"]));
    assert!(statement
        .sql()
        .contains("CAST(b.env AS BINARY)=CAST(? AS BINARY)"));
    assert!(statement
        .sql()
        .contains("CAST(p.name AS BINARY)=CAST('bot_policy' AS BINARY)"));
    assert!(
        !statement.sql().contains("CAST(p.status AS BINARY)"),
        "status is decoded byte-exact in Rust, not filtered by a residual"
    );
    // The reserved row itself is pinned to the same Bot byte-exactly.
    assert!(statement
        .sql()
        .contains("CAST(p.env AS BINARY)=CAST(b.env AS BINARY)"));
    assert!(statement
        .sql()
        .contains("CAST(p.bot_id AS BINARY)=CAST(b.bot_uuid AS BINARY)"));
    assert!(statement
        .sql()
        .contains("CAST(b.actor_kind AS BINARY)=CAST('bot' AS BINARY)"));
    assert!(statement
        .sql()
        .contains("CAST(b.bot_uuid AS BINARY) IN (CAST(? AS BINARY))"));
    // MySQL binds the env and the complete ID twice for the residual check.
    assert_eq!(
        statement.params(),
        &[
            DbValue::from("dev"),
            DbValue::from("b"),
            DbValue::from("dev"),
            DbValue::from("b"),
        ]
    );
}

#[test]
fn decode_facts_reads_the_named_boolean() {
    let rows = vec![
        row("a", "{\"allow_public_workflow_usage\":true}"),
        row("b", "{}"),
        row("c", "{\"allow_public_workflow_usage\":false}"),
    ];
    assert_eq!(
        decode_facts(&rows).unwrap(),
        vec![
            BotPolicyFact {
                id: "a".into(),
                granted: true
            },
            BotPolicyFact {
                id: "b".into(),
                granted: false
            },
            BotPolicyFact {
                id: "c".into(),
                granted: false
            },
        ]
    );
}

#[test]
fn decode_facts_rejects_corrupt_non_object_and_duplicate_rows() {
    let corrupt = vec![row("a", "not json")];
    assert!(decode_facts(&corrupt).is_err());
    let array = vec![row("a", "[true]")];
    assert!(decode_facts(&array).is_err());
    let duplicate = vec![
        row("a", "{\"allow_public_workflow_usage\":true}"),
        row("a", "{\"allow_public_workflow_usage\":false}"),
    ];
    assert!(decode_facts(&duplicate).is_err());
    let missing = vec![DbRow::new(BTreeMap::from([(
        "bot_uuid".to_string(),
        DbValue::from("a"),
    )]))];
    assert!(decode_facts(&missing).is_err());
}

#[test]
fn decode_facts_rejects_tombstoned_and_mixed_history() {
    // A tombstone-only reserved row is corrupt history, never a fact.
    assert!(decode_facts(&[row_with_status("a", "{}", "deleted")]).is_err());
    assert!(decode_facts(&[row_with_status("a", "{\"allow_public_workflow_usage\":true}", "suspended")]).is_err());
    // Active plus tombstoned siblings must not admit by picking the active row.
    let siblings = vec![
        row("a", "{\"allow_public_workflow_usage\":true}"),
        row_with_status("a", "{}", "deleted"),
    ];
    assert!(decode_facts(&siblings).is_err());
    let reversed = vec![
        row_with_status("a", "{}", "deleted"),
        row("a", "{\"allow_public_workflow_usage\":true}"),
    ];
    assert!(decode_facts(&reversed).is_err());
}

#[test]
fn mysql_recheck_statement_adds_profile_binary_residuals() {
    let statement = recheck_statement(
        DbSqlFlavor::Mysql,
        "dev",
        &[("b".to_string(), "{\"allow_public_workflow_usage\":true}".to_string())],
    );
    assert!(statement
        .sql()
        .contains("CAST(p.env AS BINARY)=CAST(b.env AS BINARY)"));
    assert!(statement
        .sql()
        .contains("CAST(p.bot_id AS BINARY)=CAST(b.bot_uuid AS BINARY)"));
    // The in-transaction recheck still requires the approved row to be active
    // and byte-identical to the pre-read text.
    assert!(statement
        .sql()
        .contains("CAST(p.status AS BINARY)=CAST('active' AS BINARY)"));
    assert!(statement
        .sql()
        .contains("CAST(p.name AS BINARY)=CAST('bot_policy' AS BINARY)"));
}

#[test]
fn seed_statement_is_initialization_only_and_uses_exact_bytes() {
    let statement = seed_statement(DbSqlFlavor::Sqlite, "dev", &ids(&["b", "a"]));
    let sql = statement.sql();
    assert!(sql.contains("INSERT INTO permission_profiles"));
    assert!(sql.contains("p.id IS NULL"));
    assert!(sql.contains("LEFT JOIN permission_profiles p"));
    assert!(!sql.to_uppercase().contains("REPLACE"));
    assert!(!sql.to_uppercase().contains("ON CONFLICT"));
    assert!(!sql.to_uppercase().contains("ON DUPLICATE KEY"));

    let yes = merge_policy(None, true).unwrap().unwrap();
    let no = merge_policy(None, false).unwrap().unwrap();
    assert_eq!(
        statement.params(),
        &[
            DbValue::from(yes.clone()),
            DbValue::from(no.clone()),
            DbValue::from(sha256_hex(&yes)),
            DbValue::from(sha256_hex(&no)),
            DbValue::from("dev"),
            DbValue::from("b"),
            DbValue::from("a"),
        ]
    );
    assert_eq!(policy_value(Some(&yes)).unwrap(), Some(true));
    assert_eq!(policy_value(Some(&no)).unwrap(), Some(false));
}

#[test]
fn mysql_seed_statement_compares_visibility_as_bytes() {
    let statement = seed_statement(DbSqlFlavor::Mysql, "dev", &ids(&["b"]));
    assert!(statement
        .sql()
        .contains("CAST(b.visibility AS BINARY)=CAST('public' AS BINARY)"));
    assert!(statement
        .sql()
        .contains("CAST(b.bot_uuid AS BINARY) IN (CAST(? AS BINARY))"));
    assert!(statement
        .sql()
        .contains("CAST(p.name AS BINARY)=CAST('bot_policy' AS BINARY)"));
}
