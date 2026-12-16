//! Transaction-local preimages and lock order for runtime relationship changes.
use super::*;
use super::connect_write::identity_predicate;
use bcs_db_api::{DbTransactionStep as Step, DbTransactionStepResult as ResultStep};

/// Serialize writes on registered Bot rows, in the same byte order as
/// directed/Connect creation. No binding is acquired after these locks.
/// SQLite's BEGIN IMMEDIATE already serializes writers.
pub(super) fn lock_bots(flavor: DbSqlFlavor, env: &str, ids: &[&str]) -> Vec<Step> {
    if flavor != DbSqlFlavor::Mysql { return Vec::new(); }
    let mut ids: Vec<_> = ids.iter().copied().filter(|id| !id.starts_with("human_")).collect();
    ids.sort_unstable(); ids.dedup();
    ids.into_iter().map(|id| {
        let mut params = Vec::new();
        let predicate = identity_predicate(flavor, &[("bot_uuid", id), ("env", env)], &mut params);
        Step::Query(DbStatement::with_params(format!(
            "SELECT bot_uuid FROM bcs_bots WHERE {predicate} LIMIT 1 FOR UPDATE"), params))
    }).collect()
}

pub(super) fn edge_lookup(flavor: DbSqlFlavor, edge: &EdgeGrant) -> DbStatement {
    let mut params = Vec::new();
    let predicate = identity_predicate(flavor, &[("from_id", &edge.from_id),
        ("to_id", &edge.to_id), ("env", &edge.env)], &mut params);
    params.extend([grant_kind_str(edge.grant_kind).into(), edge.grant_ref_id.into()]);
    let lock = if flavor == DbSqlFlavor::Mysql { " FOR UPDATE" } else { "" };
    DbStatement::with_params(format!(
        "SELECT id, status FROM edge_grants WHERE {predicate} \
         AND grant_kind = ? AND grant_ref_id = ? LIMIT 1{lock}"), params)
        .with_transaction_u64_columns(["id"])
}

/// Called after commit only. Missing/invalid diagnostic results are not
/// invented into a transition and never fail a committed business operation.
pub(super) fn emit_change(operation: &'static str, edge: &EdgeGrant,
    results: &[ResultStep], before: usize) {
    let Some(ResultStep::Rows(rows)) = results.get(before) else {
        warn!(operation, "missing edge grant preimage; committed change was not audited");
        return;
    };
    let previous = match rows.as_slice() {
        [] => None,
        [row] => match required_string(row, "status") {
            Ok(status) => Some(status),
            Err(error) => {
                warn!(operation, error = %error, "invalid edge grant preimage; committed change was not audited");
                return;
            }
        },
        _ => {
            warn!(operation, rows = rows.len(), "ambiguous edge grant preimage; committed change was not audited");
            return;
        }
    };
    logging::log_edge_change(operation, edge, previous.as_deref());
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mysql_edge_lookup_is_exact_and_locks_one_row() {
        let store = DbEdgeGrantStore::mysql(Arc::new(bcs_db_local::LocalSqliteDbPlugin::new().unwrap()));
        let edge = EdgeGrant { edge_id: 0, env: "test".into(), from_id: "A".into(), to_id: "B".into(),
            grant_kind: GrantKind::Rules, grant_ref_id: 3, rules: None, status: EdgeStatus::Approved,
            originator_policy_type: OriginatorPolicyType::Any, originator_policy_data: None };
        let statement = edge_lookup(store.flavor(), &edge);
        let sql = statement.sql();
        assert!(sql.contains("CAST(from_id AS BINARY) = CAST(? AS BINARY)"));
        assert!(sql.contains("CAST(to_id AS BINARY) = CAST(? AS BINARY)"));
        assert!(sql.contains("CAST(env AS BINARY) = CAST(? AS BINARY)"));
        assert!(sql.contains("SELECT id, status FROM edge_grants"));
        assert!(sql.contains("LIMIT 1 FOR UPDATE"));
    }

    #[test]
    fn mysql_bot_locks_are_byte_exact_and_sorted_without_humans() {
        let store = DbEdgeGrantStore::mysql(Arc::new(bcs_db_local::LocalSqliteDbPlugin::new().unwrap()));
        let steps = lock_bots(store.flavor(), "test", &["human_a", "B", "A", "B"]);
        let ids: Vec<_> = steps.iter().map(|step| match step {
            Step::Query(statement) => {
                assert!(statement.sql().contains("CAST(bot_uuid AS BINARY) = CAST(? AS BINARY)"));
                match statement.params()[0].clone() {
                    DbValue::String(id) => id,
                    other => panic!("unexpected lock bind: {other:?}"),
                }
            }
            other => panic!("lock step must be a query: {other:?}"),
        }).collect();
        assert_eq!(ids, vec!["A", "B"]);
    }
}
