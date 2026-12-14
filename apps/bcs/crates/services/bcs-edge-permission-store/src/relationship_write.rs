//! Transaction-local preimages for runtime relationship changes. No new schema.
use super::*;
use super::connect_write::identity_predicate;
use bcs_db_api::{DbTransactionStep as Step, DbTransactionStepResult as ResultStep};

const EDGE_COLUMNS: &str = "id, env, from_id, to_id, grant_kind, grant_ref_id, rules, status, originator_policy_type, originator_policy_data";

/// Serialize absent-edge writes on registered Bot rows, in the same byte order
/// as directed/Connect creation. No binding is acquired after these locks.
/// SQLite's BEGIN IMMEDIATE already serializes writers. Optional/unregistered
/// callers retain their existing semantics; existing-edge reads also lock rows.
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

fn equality_predicate(keys: &[(&'static str, &str)], params: &mut Vec<DbValue>) -> String {
    keys.iter().map(|&(column, value)| {
        params.push(value.into());
        format!("{column} = ?")
    }).collect::<Vec<_>>().join(" AND ")
}

fn edge_lookup_statement(
    flavor: DbSqlFlavor,
    edge: &EdgeGrant,
    columns: &str,
    exact: bool,
) -> DbStatement {
    let mut params = Vec::new();
    let predicate = if exact {
        identity_predicate(flavor, &[("from_id", &edge.from_id), ("to_id", &edge.to_id), ("env", &edge.env)], &mut params)
    } else {
        equality_predicate(&[("from_id", edge.from_id.as_str()), ("to_id", edge.to_id.as_str()), ("env", edge.env.as_str())], &mut params)
    };
    params.extend([grant_kind_str(edge.grant_kind).into(), edge.grant_ref_id.into()]);
    let lock = if flavor == DbSqlFlavor::Mysql { " FOR UPDATE" } else { "" };
    DbStatement::with_params(format!(
        "SELECT {columns} FROM edge_grants WHERE {predicate} AND grant_kind = ? AND grant_ref_id = ? LIMIT 1{lock}"), params)
        .with_transaction_u64_columns(["id"])
}

/// Connect must keep its existing byte-exact validation: its post-write scalar
/// lookup still succeeds only for the requested endpoint bytes. A committed
/// Connect edge therefore corresponds to this exact preimage.
pub(super) fn edge_lookup(flavor: DbSqlFlavor, edge: &EdgeGrant) -> DbStatement {
    edge_lookup_statement(flavor, edge, "id, status", true)
}

/// Called after commit only. Missing/invalid diagnostic results are not invented
/// into 'created' and never turn a committed business operation into a failure.
pub(super) fn emit_change(operation: &'static str, edge: &EdgeGrant, results: &[ResultStep], before: usize) {
    let Some(ResultStep::Rows(rows)) = results.get(before) else {
        warn!(operation, "missing edge grant preimage result; committed change was not audited");
        return;
    };
    let previous = match rows.as_slice() {
        [] => None,
        [row] => match required_string(row, "status") { Ok(status) => Some(status), Err(error) => {
            warn!(operation, error = %error, "invalid edge grant preimage; committed change was not audited");
            return;
        } },
        _ => {
            warn!(operation, rows = rows.len(), "ambiguous edge grant preimage; committed change was not audited");
            return;
        }
    };
    logging::log_edge_change(operation, edge, previous.as_deref());
}

impl DbEdgeGrantStore {
    /// Preserve the legacy shared UPSERT's database-unique-key semantics. The
    /// pre/post snapshots use that same key and return the stored endpoint
    /// bytes, never request aliases; audit fields come from the stored row.
    pub(super) async fn insert_runtime_grant(&self, edge: EdgeGrant) -> ServiceResult<u64> {
        let mut steps = lock_bots(self.flavor(), &edge.env, &[&edge.from_id, &edge.to_id]);
        let before = steps.len();
        steps.push(Step::Query(edge_lookup_statement(self.flavor(), &edge, "id, status", false)));
        steps.push(Step::Execute(DbStatement::with_params(self.insert_grant_sql(), vec![
            edge.env.clone().into(), edge.from_id.clone().into(), edge.to_id.clone().into(),
            grant_kind_str(edge.grant_kind).into(), edge.grant_ref_id.into(), json_to_db_value(&edge.rules),
            edge_status_str(edge.status).into(), originator_policy_type_str(edge.originator_policy_type).into(),
            json_to_db_value(&edge.originator_policy_data),
        ])));
        steps.push(Step::Query(edge_lookup_statement(self.flavor(), &edge, EDGE_COLUMNS, false)));
        let results = self.db.transaction(steps).await.map_err(|error| {
            warn!(operation = "insert_grant", error = %error, "db_edge_grant: runtime insert transaction failed");
            service_db_error("insert_grant", error)
        })?;
        let row = match results.last() {
            Some(ResultStep::Rows(rows)) if rows.len() == 1 => &rows[0],
            _ => return Err(ServiceError::InternalError("edge_grants insert did not return an id".into())),
        };
        let edge_id = required_u64(row, "id")?;
        if let Some(ResultStep::Rows(rows)) = results.get(before) {
            let previous = match rows.as_slice() {
                [] => Some(None),
                [row] => required_string(row, "status").ok().map(Some),
                _ => None,
            };
            match (row_to_edge_grant(row), previous) {
                (Ok(committed), Some(previous)) => {
                    logging::log_edge_change("insert_grant", &committed, previous.as_deref());
                }
                (Err(error), _) => warn!(operation = "insert_grant", error = %error,
                    "committed edge grant could not be audited"),
                _ => warn!(operation = "insert_grant", "invalid edge grant preimage; committed change was not audited"),
            }
        }
        Ok(edge_id)
    }

    pub(super) async fn revoke_with_change(&self, edge_id: u64, env: &str) -> ServiceResult<()> {
        let lock = if self.flavor() == DbSqlFlavor::Mysql { " FOR UPDATE" } else { "" };
        let results = self.db.transaction(vec![
            Step::Query(DbStatement::with_params(format!(
                "SELECT {EDGE_COLUMNS} FROM edge_grants WHERE id = ? AND env = ? LIMIT 1{lock}"), vec![edge_id.into(), env.into()])),
            Step::Execute(DbStatement::with_params(
                "UPDATE edge_grants SET status = 'revoked', gmt_modified = CURRENT_TIMESTAMP WHERE id = ? AND env = ?",
                vec![edge_id.into(), env.into()])),
        ]).await.map_err(|error| {
            warn!(operation = "revoke_grant", error = %error, "db_edge_grant: revoke transaction failed");
            service_db_error("revoke_grant", error)
        })?;
        let previous = match results.first() {
            Some(ResultStep::Rows(rows)) if rows.len() == 1 => row_to_edge_grant(&rows[0]).ok(),
            _ => None,
        };
        if let (Some(mut edge), Some(ResultStep::Executed(result))) = (previous, results.get(1)) {
            if result.affected_rows == 0 { return Ok(()); }
            let previous_status = edge_status_str(edge.status);
            edge.status = EdgeStatus::Revoked;
            logging::log_edge_change("revoke_grant", &edge, Some(previous_status));
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mysql_lookup_alters_exactness_for_each_writer_boundary() {
        let db = Arc::new(bcs_db_local::LocalSqliteDbPlugin::new().expect("fixture"));
        let store = DbEdgeGrantStore::new(db, DbSqlFlavor::Mysql);
        let edge = EdgeGrant { edge_id: 0, env: "test".into(), from_id: "A".into(), to_id: "B".into(),
            grant_kind: GrantKind::Rules, grant_ref_id: 3, rules: None, status: EdgeStatus::Approved,
            originator_policy_type: OriginatorPolicyType::Any, originator_policy_data: None };
        let exact = edge_lookup_statement(store.flavor(), &edge, "id, status", true);
        assert!(exact.sql().contains("CAST(from_id AS BINARY) = CAST(? AS BINARY)"));
        assert!(exact.sql().contains("CAST(to_id AS BINARY) = CAST(? AS BINARY)"));
        assert!(exact.sql().contains("CAST(env AS BINARY) = CAST(? AS BINARY)"));

        let stored = edge_lookup_statement(store.flavor(), &edge, EDGE_COLUMNS, false);
        assert!(!stored.sql().contains("CAST("));
        assert!(stored.sql().contains("from_id = ? AND to_id = ? AND env = ?"));
        assert!(stored.sql().contains(EDGE_COLUMNS));
    }

    #[test]
    fn mysql_bot_locks_are_byte_exact_and_sorted_without_humans() {
        let db = Arc::new(bcs_db_local::LocalSqliteDbPlugin::new().expect("fixture"));
        let store = DbEdgeGrantStore::new(db, DbSqlFlavor::Mysql);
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
