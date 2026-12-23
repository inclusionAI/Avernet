//! Bounded transaction steps shared by Connect creation and approval.
use super::*;
use bcs_db_api::DbTransactionStep as Step;

/// A Connect approval binds exactly one edge per request row; negative
/// decisions cannot write grants. SQL and memory enforce the same contract.
pub(super) fn validate_decision(command: &ConnectDecisionCommand) -> ServiceResult<()> {
    let valid = match command.status {
        RequestStatus::Approved => command.approval_edges.len() == 1 + usize::from(command.reverse_request_id.is_some()),
        RequestStatus::Rejected | RequestStatus::Cancelled => command.approval_edges.is_empty(),
        RequestStatus::Pending => false,
    };
    if !valid {
        return Err(ServiceError::InternalError("Connect decision has mismatched status, requests and edges".into()));
    }
    Ok(())
}

/// Keep the indexable predicates; MySQL installations may retain a folding or
/// PAD SPACE collation. Column names are internal SQL identifiers, not input.
pub(super) fn identity_predicate(
    flavor: DbSqlFlavor,
    keys: &[(&'static str, &str)],
    params: &mut Vec<DbValue>,
) -> String {
    let mut predicates = Vec::new();
    for &(column, value) in keys {
        predicates.push(format!("{column} = ?"));
        params.push(value.into());
        if flavor == DbSqlFlavor::Mysql {
            predicates.push(format!("CAST({column} AS BINARY) = CAST(? AS BINARY)"));
            params.push(value.into());
        }
    }
    predicates.join(" AND ")
}

impl DbPermissionRequestStore {
    /// SQLite takes BEGIN IMMEDIATE for this write transaction. InnoDB needs a
    /// stable, existing row to lock even when neither a request nor an edge exists.
    /// Lock Bot registration(s) in byte order before the first snapshot read:
    /// both directions then observe the winner, including across BCS instances.
    pub(super) fn create_guard_steps(&self, first: &PermissionRequest) -> Vec<Step> {
        let mut steps = Vec::new();
        if self.flavor() == DbSqlFlavor::Mysql {
            let mut bots = vec![first.to_id.as_str()];
            if !first.from_id.starts_with("human_") {
                bots.push(&first.from_id);
            }
            bots.sort_unstable();
            for bot in bots {
                // A caller Bot need not have registered yet. The target always must exist.
                let select = "SELECT 1 FROM bcs_bots WHERE bot_uuid = ? AND env = ? \
                    AND CAST(bot_uuid AS BINARY) = CAST(? AS BINARY) \
                    AND CAST(env AS BINARY) = CAST(? AS BINARY) FOR UPDATE";
                let statement = DbStatement::with_params(
                    format!("SELECT ({select}) AS locked"),
                    vec![
                        bot.into(),
                        first.env.as_str().into(),
                        bot.into(),
                        first.env.as_str().into(),
                    ],
                );
                steps.push(Step::Query(if bot == first.to_id {
                    statement.with_transaction_u64_columns(["locked"])
                } else {
                    statement
                }));
            }
        }
        let (cte, mut params) = friend_peers_cte(
            self.flavor(),
            &first.from_id,
            &first.env,
            Some(std::slice::from_ref(&first.to_id)),
        );
        let first_id = first.from_id.as_str();
        let second_id = first.to_id.as_str();
        let mut branches = Vec::new();
        for (index, (from, to)) in [(first_id, second_id), (second_id, first_id)]
            .into_iter()
            .enumerate()
        {
            let predicate = identity_predicate(
                self.flavor(),
                &[
                    ("from_id", from),
                    ("to_id", to),
                    ("env", &first.env),
                    ("created_by", from),
                ],
                &mut params,
            );
            branches.push(format!("pending_{index} AS (SELECT request_id FROM permission_requests WHERE {predicate} AND request_kind='connect' AND status='pending' ORDER BY id DESC LIMIT 1)"));
        }
        steps.push(Step::Query(DbStatement::with_params(
            format!(
                "{cte}, {} SELECT 1 AS hit, request_id FROM (
                SELECT 0 AS priority, NULL AS request_id FROM friend_ids UNION ALL
                SELECT 1, request_id FROM pending_0 UNION ALL SELECT 2, request_id FROM pending_1
             ) hits ORDER BY priority LIMIT 1",
                branches.join(", ")
            ),
            params,
        )));
        steps
    }

    /// Validate the exact edge AND its active target profile before commit.
    /// The scalar lookup returns a NULL id on a near-key collision; the
    /// driver's in-transaction integer validation then rolls back the upsert.
    pub(super) fn push_approval_edge(&self, steps: &mut Vec<Step>, edge: &EdgeGrant) -> (usize, usize) {
        let before = steps.len();
        steps.push(Step::Query(relationship_write::edge_lookup(self.flavor(), edge)));
        let upsert = self.flavor().on_conflict_update(
            &["from_id", "to_id", "env", "grant_kind", "grant_ref_id"],
            &[
                "rules",
                "status",
                "originator_policy_type",
                "originator_policy_data",
            ],
            &[("gmt_modified", "CURRENT_TIMESTAMP")],
        );
        steps.push(Step::Execute(DbStatement::with_params(format!(
            "INSERT INTO edge_grants (env, from_id, to_id, grant_kind, grant_ref_id, rules, status, originator_policy_type, originator_policy_data) \
             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) {upsert}"
        ), vec![edge.env.as_str().into(), edge.from_id.as_str().into(), edge.to_id.as_str().into(),
            grant_kind_str(edge.grant_kind).into(), edge.grant_ref_id.into(), json_to_db_value(&edge.rules),
            edge_status_str(edge.status).into(), originator_policy_type_str(edge.originator_policy_type).into(), json_to_db_value(&edge.originator_policy_data)])));
        let mut params = vec![
            edge.from_id.as_str().into(),
            edge.to_id.as_str().into(),
            edge.env.as_str().into(),
            edge.grant_ref_id.into(),
        ];
        let exact = if self.flavor() == DbSqlFlavor::Mysql {
            params.extend([
                edge.from_id.as_str().into(),
                edge.to_id.as_str().into(),
                edge.env.as_str().into(),
            ]);
            " AND CAST(g.from_id AS BINARY) = CAST(? AS BINARY) AND CAST(g.to_id AS BINARY) = CAST(? AS BINARY) \
              AND CAST(g.env AS BINARY) = CAST(? AS BINARY) AND CAST(p.bot_id AS BINARY) = CAST(g.to_id AS BINARY) \
              AND CAST(p.env AS BINARY) = CAST(g.env AS BINARY)"
        } else {
            ""
        };
        let lock = if self.flavor() == DbSqlFlavor::Mysql {
            " FOR UPDATE"
        } else {
            ""
        };
        steps.push(Step::Query(DbStatement::with_params(format!(
            "SELECT (SELECT g.id FROM edge_grants g JOIN permission_profiles p ON p.id = g.grant_ref_id \
             AND p.bot_id = g.to_id AND p.env = g.env \
             AND p.name = 'default' AND p.is_default = 1 AND p.status = 'active' \
             WHERE g.from_id = ? AND g.to_id = ? AND g.env = ? AND g.grant_ref_id = ? \
             AND g.grant_kind = 'permission_profile' AND g.status = 'approved'{exact} LIMIT 1{lock}) AS id"
        ), params).with_transaction_u64_columns(["id"])));
        (before, steps.len() - 1)
    }
}
