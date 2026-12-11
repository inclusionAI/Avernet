use super::*;

impl DbDirectedEdgeStore {
    pub(super) fn mutation(&self, c: &DirectedEdgeCommand, action: DirectedEdgeAction, before: &Snapshot) -> Vec<Step> {
        let mut steps = Vec::new();
        // Match webhook/retirement writers: ALL bindings before ANY Bot row.
        // Sort within each table so A->B and B->A also share one lock order.
        let mut bots = before.bots.clone();
        bots.sort_by(|a, b| a.0.cmp(&b.0));
        for (id, _) in &bots {
            steps.push(Step::Query(DbStatement::with_params(
                format!("SELECT bot_uuid FROM bcs_provider_bot_bindings WHERE bot_uuid = ? AND env = ?{}", self.lock_suffix()),
                vec![id.clone().into(), self.env.clone().into()])));
        }
        for (id, _) in &bots {
            steps.push(Step::Query(DbStatement::with_params(
                format!("SELECT bot_uuid FROM bcs_bots WHERE bot_uuid = ? AND env = ?{}", self.lock_suffix()),
                vec![id.clone().into(), self.env.clone().into()])));
        }
        for (id, retired) in &bots {
            let exact = match self.flavor {
                DbSqlFlavor::Mysql => " AND CAST(b.bot_uuid AS BINARY) = CAST(? AS BINARY) AND CAST(b.env AS BINARY) = CAST(? AS BINARY) AND CAST(b.provider_id AS BINARY) = CAST(? AS BINARY)",
                DbSqlFlavor::Sqlite => " AND b.bot_uuid = ? AND b.env = ? AND b.provider_id = ?",
            };
            guard(&mut steps, DbStatement::with_params(format!(
                "SELECT 1 AS ok FROM bcs_bots b WHERE b.bot_uuid = ? AND b.env = ? \
                 AND b.provider_id = ? AND b.actor_kind = 'bot' AND b.is_deleted = ?{exact} \
                 AND NOT EXISTS (SELECT 1 FROM bcs_provider_bot_bindings x WHERE x.bot_uuid = b.bot_uuid AND x.env = b.env \
                    AND (x.provider_id <> b.provider_id OR x.provider_bot_ref <> b.provider_bot_ref \
                         OR (b.is_deleted = 0 AND x.disabled <> 0))){}", self.lock_suffix()),
                vec![id.clone().into(), self.env.clone().into(), c.provider_id.clone().into(), (*retired as i64).into(),
                    id.clone().into(), self.env.clone().into(), c.provider_id.clone().into()]));
        }
        // Default-profile identity is byte-exact, like the snapshot: the guards
        // must never answer for another env/case variant of the same bot.
        let (exact_bot, exact_env) = (self.exact_eq("bot_id", "?"), self.exact_eq("env", "?"));
        if before.profile.is_none() && action == DirectedEdgeAction::Grant {
            steps.push(Step::ExecuteChecked { statement: DbStatement::with_params(format!(
                "INSERT INTO permission_profiles (bot_id, env, name, description, rules_template, revision, digest, is_default, status, created_by, updated_by) \
                 SELECT ?, ?, 'default', NULL, ?, 1, ?, 1, 'active', 'system', NULL \
                 WHERE NOT EXISTS (SELECT 1 FROM permission_profiles WHERE {exact_bot} AND {exact_env} AND is_default = 1 AND status = 'active')"),
                vec![c.to_bot_id.clone().into(), self.env.clone().into(), WILDCARD_ALLOW.into(), sha256_hex(WILDCARD_ALLOW).into(),
                    c.to_bot_id.clone().into(), self.env.clone().into()]), expected_affected_rows: 1 });
        }
        let profile_step = steps.len();
        if before.profile.is_some() || action == DirectedEdgeAction::Grant {
            let mut params = vec![c.to_bot_id.clone().into(), self.env.clone().into()];
            let expected = if let Some(id) = before.profile { params.push(id.into()); " AND id = ?" } else { "" };
            steps.push(Step::Query(DbStatement::with_params(format!(
                "SELECT id FROM permission_profiles WHERE {exact_bot} AND {exact_env} AND is_default = 1 AND status = 'active'{expected}{}",
                self.lock_suffix()), params)));
            require_result(&mut steps, profile_step, "id");
        } else {
            guard(&mut steps, DbStatement::with_params(format!(
                "SELECT 1 AS ok WHERE NOT EXISTS (SELECT 1 FROM permission_profiles WHERE {exact_bot} AND {exact_env} AND is_default = 1 AND status = 'active')"),
                vec![c.to_bot_id.clone().into(), self.env.clone().into()]));
        }
        if let Some(edge) = before.edge {
            // Validate the COMPLETE expected shape even for no-op/revoke; never repair.
            guard(&mut steps, DbStatement::with_transaction_params(format!(
                "SELECT 1 AS ok FROM edge_grants WHERE id = ? AND env = ? AND from_id = ? AND to_id = ? \
                 AND grant_kind = 'permission_profile' AND grant_ref_id = ? AND status = ? \
                 AND rules IS NULL AND originator_policy_type = 'any' AND originator_policy_data IS NULL{}", self.lock_suffix()),
                vec![Param::value(edge), Param::value(self.env.clone()), Param::value(c.from_bot_id.clone()),
                    Param::value(c.to_bot_id.clone()), Param::query_result(profile_step, 0, "id"), Param::value(before.state.as_str())]));
            let (after, _) = outcome(action, before.state);
            if after != before.state {
                steps.push(Step::ExecuteChecked { statement: DbStatement::with_params(
                    "UPDATE edge_grants SET status = ?, gmt_modified = CURRENT_TIMESTAMP WHERE id = ? AND env = ? AND status = ? \
                     AND grant_kind = 'permission_profile' AND rules IS NULL AND originator_policy_type = 'any' AND originator_policy_data IS NULL",
                    vec![after.as_str().into(), edge.into(), self.env.clone().into(), before.state.as_str().into()]), expected_affected_rows: 1 });
            }
        } else if action == DirectedEdgeAction::Grant {
            steps.push(Step::ExecuteChecked { statement: DbStatement::with_transaction_params(
                "INSERT INTO edge_grants (env, from_id, to_id, grant_kind, grant_ref_id, rules, status, originator_policy_type, originator_policy_data) \
                 VALUES (?, ?, ?, 'permission_profile', ?, NULL, 'approved', 'any', NULL)",
                vec![Param::value(self.env.clone()), Param::value(c.from_bot_id.clone()), Param::value(c.to_bot_id.clone()),
                    Param::query_result(profile_step, 0, "id")]), expected_affected_rows: 1 });
        } else {
            guard(&mut steps, DbStatement::with_params(format!(
                "SELECT 1 AS ok WHERE NOT EXISTS (SELECT 1 FROM edge_grants g JOIN permission_profiles p ON p.id = g.grant_ref_id \
                 WHERE {} AND {} AND {} AND g.grant_kind = 'permission_profile' \
                   AND p.is_default = 1 AND p.status = 'active' AND {} AND {})",
                self.exact_eq("g.env", "?"), self.exact_eq("g.from_id", "?"), self.exact_eq("g.to_id", "?"),
                self.exact_eq("p.bot_id", "g.to_id"), self.exact_eq("p.env", "g.env")),
                vec![self.env.clone().into(), c.from_bot_id.clone().into(), c.to_bot_id.clone().into()]));
        }
        steps
    }
}

// Missing query-result bindings fail INSIDE the transaction, before commit.
fn guard(steps: &mut Vec<Step>, statement: DbStatement) {
    let index = steps.len(); steps.push(Step::Query(statement)); require_result(steps, index, "ok");
}
fn require_result(steps: &mut Vec<Step>, index: usize, column: &str) {
    steps.push(Step::Query(DbStatement::with_transaction_params(
        "SELECT ? AS checked", vec![Param::query_result(index, 0, column)])));
}

#[cfg(test)]
#[allow(clippy::unwrap_used, clippy::expect_used)]
mod tests {
    use super::*;

    #[test]
    fn mutations_lock_all_bindings_before_bots_in_stable_order() {
        // Inspect the MySQL plan without executing its SQL on SQLite.
        let db = Arc::new(bcs_db_local::LocalSqliteDbPlugin::new().expect("fixture"));
        let store = DbDirectedEdgeStore::new(db, DbSqlFlavor::Mysql, "test".into());
        for (from, to) in [("A", "B"), ("B", "A")] {
            for action in [DirectedEdgeAction::Grant, DirectedEdgeAction::Revoke] {
                let command = DirectedEdgeCommand {
                    from_bot_id: from.into(), to_bot_id: to.into(), provider_id: "P".into(),
                };
                let before = Snapshot {
                    bots: vec![("B".into(), false), ("A".into(), false)],
                    profile: None, edge: None, state: DirectedEdgeState::Absent,
                };
                let steps = store.mutation(&command, action, &before);
                assert!(steps.len() >= 4);
                for (step, (table, id)) in steps.iter().take(4).zip([
                    ("bcs_provider_bot_bindings", "A"), ("bcs_provider_bot_bindings", "B"),
                    ("bcs_bots", "A"), ("bcs_bots", "B"),
                ]) {
                    let Step::Query(statement) = step else { panic!("lock must be a query"); };
                    assert_eq!(statement.sql(), format!(
                        "SELECT bot_uuid FROM {table} WHERE bot_uuid = ? AND env = ? FOR UPDATE"));
                    assert_eq!(statement.params(), &[id.into(), "test".into()]);
                }
            }
        }
    }

    #[test]
    fn profile_predicates_are_byte_exact_on_mysql() {
        // MySQL 8 defaults to a case-insensitive collation, so the default-profile
        // guards must compare bytes exactly like the snapshot does; otherwise
        // `env='test'` also matches `env='TEST'` and the wrong profile wins.
        let db = Arc::new(bcs_db_local::LocalSqliteDbPlugin::new().expect("fixture"));
        let store = DbDirectedEdgeStore::new(db, DbSqlFlavor::Mysql, "test".into());
        let command = DirectedEdgeCommand {
            from_bot_id: "A".into(), to_bot_id: "B".into(), provider_id: "P".into(),
        };
        let state = |profile| Snapshot {
            bots: vec![("A".into(), false), ("B".into(), false)],
            profile, edge: None, state: DirectedEdgeState::Absent,
        };
        let exact_bot = "CAST(bot_id AS BINARY) = CAST(? AS BINARY)";
        let exact_env = "CAST(env AS BINARY) = CAST(? AS BINARY)";
        let mut statements = Vec::new();
        for (action, before) in [
            (DirectedEdgeAction::Grant, state(None)), (DirectedEdgeAction::Grant, state(Some(7))),
            (DirectedEdgeAction::Revoke, state(None)),
        ] {
            for step in store.mutation(&command, action, &before) {
                let sql = match step {
                    Step::Query(s) | Step::Execute(s) | Step::ExecuteChecked { statement: s, .. } => s,
                };
                statements.push(sql.sql().to_owned());
            }
        }
        let profile_predicates: Vec<&String> = statements.iter()
            .filter(|sql| sql.contains("permission_profiles WHERE")).collect();
        // ensure-profile INSERT, profile lookup, and both NOT EXISTS guards.
        assert_eq!(profile_predicates.len(), 4, "each profile predicate must stay exact: {statements:?}");
        for sql in profile_predicates {
            assert!(sql.contains(exact_bot) && sql.contains(exact_env), "bare profile identity in: {sql}");
        }
        let revoke_guard = statements.iter()
            .find(|sql| sql.contains("JOIN permission_profiles p")).expect("revoke guard");
        for exact in [
            "CAST(g.env AS BINARY) = CAST(? AS BINARY)", "CAST(g.from_id AS BINARY) = CAST(? AS BINARY)",
            "CAST(g.to_id AS BINARY) = CAST(? AS BINARY)",
            "CAST(p.bot_id AS BINARY) = CAST(g.to_id AS BINARY)",
            "CAST(p.env AS BINARY) = CAST(g.env AS BINARY)",
        ] {
            assert!(revoke_guard.contains(exact), "{exact} missing from: {revoke_guard}");
        }
    }
}
