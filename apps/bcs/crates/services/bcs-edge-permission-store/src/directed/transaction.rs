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
        // Default-profile identity keeps the indexed point lookup and appends a
        // byte-exact residual, like the snapshot: the guards must never answer for
        // another env/case variant of the same bot, but MySQL must still be able to
        // use the (bot_id, env) index while this transaction holds Bot locks.
        let (profile_bot, profile_env) = (self.point_lookup("bot_id"), self.point_lookup("env"));
        if before.profile.is_none() && action == DirectedEdgeAction::Grant {
            let mut params: Vec<DbValue> = vec![c.to_bot_id.clone().into(), self.env.clone().into(),
                WILDCARD_ALLOW.into(), sha256_hex(WILDCARD_ALLOW).into()];
            params.extend(self.point_params(&c.to_bot_id));
            params.extend(self.point_params(&self.env));
            steps.push(Step::ExecuteChecked { statement: DbStatement::with_params(format!(
                "INSERT INTO permission_profiles (bot_id, env, name, description, rules_template, revision, digest, is_default, status, created_by, updated_by) \
                 SELECT ?, ?, 'default', NULL, ?, 1, ?, 1, 'active', 'system', NULL \
                 WHERE NOT EXISTS (SELECT 1 FROM permission_profiles WHERE {profile_bot} AND {profile_env} AND is_default = 1 AND status = 'active')"),
                params), expected_affected_rows: 1 });
        }
        let profile_step = steps.len();
        if before.profile.is_some() || action == DirectedEdgeAction::Grant {
            let mut params = self.point_params(&c.to_bot_id);
            params.extend(self.point_params(&self.env));
            let expected = if let Some(id) = before.profile { params.push(id.into()); " AND id = ?" } else { "" };
            steps.push(Step::Query(DbStatement::with_params(format!(
                "SELECT id FROM permission_profiles WHERE {profile_bot} AND {profile_env} AND is_default = 1 AND status = 'active'{expected}{}",
                self.lock_suffix()), params)));
            require_result(&mut steps, profile_step, "id");
        } else {
            let mut params = self.point_params(&c.to_bot_id);
            params.extend(self.point_params(&self.env));
            guard(&mut steps, DbStatement::with_params(format!(
                "SELECT 1 AS ok WHERE NOT EXISTS (SELECT 1 FROM permission_profiles WHERE {profile_bot} AND {profile_env} AND is_default = 1 AND status = 'active')"),
                params));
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
            let mut params = self.point_params(&self.env);
            params.extend(self.point_params(&c.from_bot_id));
            params.extend(self.point_params(&c.to_bot_id));
            guard(&mut steps, DbStatement::with_params(format!(
                "SELECT 1 AS ok WHERE NOT EXISTS (SELECT 1 FROM edge_grants g JOIN permission_profiles p ON p.id = g.grant_ref_id \
                 WHERE {} AND {} AND {} AND g.grant_kind = 'permission_profile' \
                   AND p.is_default = 1 AND p.status = 'active' AND {} AND {})",
                self.point_lookup("g.env"), self.point_lookup("g.from_id"), self.point_lookup("g.to_id"),
                self.join_lookup("p.bot_id", "g.to_id"), self.join_lookup("p.env", "g.env")),
                params));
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
    fn profile_predicates_keep_the_indexed_prefilter_before_the_byte_exact_residual() {
        // MySQL 8 defaults to a case-insensitive collation, so the default-profile
        // guards must compare bytes exactly like the snapshot does; otherwise
        // `env='test'` also matches `env='TEST'` and the wrong profile wins. The
        // plain `=` must stay FIRST so the `(bot_id, env)` index is still usable:
        // a bare CAST predicate alone would force a full scan under Bot locks.
        let db = Arc::new(bcs_db_local::LocalSqliteDbPlugin::new().expect("fixture"));
        let store = DbDirectedEdgeStore::new(db, DbSqlFlavor::Mysql, "test".into());
        let command = DirectedEdgeCommand {
            from_bot_id: "A".into(), to_bot_id: "B".into(), provider_id: "P".into(),
        };
        let state = |profile| Snapshot {
            bots: vec![("A".into(), false), ("B".into(), false)],
            profile, edge: None, state: DirectedEdgeState::Absent,
        };
        let mut statements = Vec::new();
        for (action, before) in [
            (DirectedEdgeAction::Grant, state(None)), (DirectedEdgeAction::Grant, state(Some(7))),
            (DirectedEdgeAction::Revoke, state(None)),
        ] {
            for step in store.mutation(&command, action, &before) {
                let statement = match step {
                    Step::Query(s) | Step::Execute(s) | Step::ExecuteChecked { statement: s, .. } => s,
                };
                statements.push(statement);
            }
        }
        let profile_predicates: Vec<_> = statements.iter()
            .filter(|s| s.sql().contains("permission_profiles WHERE")).collect();
        // ensure-profile INSERT, profile lookup, and both NOT EXISTS guards.
        assert_eq!(profile_predicates.len(), 4, "each profile predicate must stay exact: {statements:?}");
        let plain_bot = "bot_id = ? AND CAST(bot_id AS BINARY) = CAST(? AS BINARY)";
        let plain_env = "env = ? AND CAST(env AS BINARY) = CAST(? AS BINARY)";
        for statement in &profile_predicates {
            let sql = statement.sql();
            assert!(sql.contains(plain_bot), "indexed bot_id prefilter missing from: {sql}");
            assert!(sql.contains(plain_env), "indexed env prefilter missing from: {sql}");
            assert!(sql.find("bot_id = ?").expect("bot prefilter") < sql.find("CAST(bot_id AS BINARY)").expect("bot residual"),
                "CAST must follow the indexed predicate in: {sql}");
            assert!(sql.find("env = ?").expect("env prefilter") < sql.find("CAST(env AS BINARY)").expect("env residual"),
                "CAST must follow the indexed predicate in: {sql}");
        }
        // Bind order follows the placeholders: plain value, then the exact residual.
        let render = |params: &[DbValue]| -> Vec<String> { params.iter().map(|value| match value {
            DbValue::String(text) => text.clone(),
            DbValue::U64(number) => number.to_string(),
            DbValue::I64(number) => number.to_string(),
            other => format!("{other:?}"),
        }).collect() };
        for statement in profile_predicates.iter().filter(|s| !s.sql().contains(" AND id = ?")) {
            let rendered = render(statement.params());
            let tail = &rendered[rendered.len() - 4..];
            assert_eq!(tail, ["B", "B", "test", "test"], "bind order must be plain then exact: {rendered:?}");
        }
        let with_id = profile_predicates.iter()
            .find(|s| s.sql().contains("AND id = ?")).expect("profile lookup with id");
        let rendered = render(with_id.params());
        assert_eq!(&rendered[rendered.len() - 5..], ["B", "B", "test", "test", "7"],
            "the id bind must follow the identity binds");
        let revoke_guard = statements.iter()
            .find(|s| s.sql().contains("JOIN permission_profiles p")).expect("revoke guard");
        let sql = revoke_guard.sql();
        for indexed in ["g.env = ? AND CAST(g.env AS BINARY) = CAST(? AS BINARY)",
            "g.from_id = ? AND CAST(g.from_id AS BINARY) = CAST(? AS BINARY)",
            "g.to_id = ? AND CAST(g.to_id AS BINARY) = CAST(? AS BINARY)",
            "p.bot_id = g.to_id AND CAST(p.bot_id AS BINARY) = CAST(g.to_id AS BINARY)",
            "p.env = g.env AND CAST(p.env AS BINARY) = CAST(g.env AS BINARY)"] {
            assert!(sql.contains(indexed), "{indexed} missing from: {sql}");
        }
        // Plain values first, then their byte-exact residuals.
        assert_eq!(revoke_guard.params(), &[
            "test".into(), "test".into(), "A".into(), "A".into(), "B".into(), "B".into(),
        ]);
    }

    #[test]
    fn deleted_profile_status_filter_is_byte_exact_only_on_mysql() {
        // `utf8mb4_0900_ai_ci` makes 'DELETED' = 'deleted'. A plain `<>` would
        // keep hiding that unknown value from the parser on MySQL, so the filter
        // must be byte-exact there while SQLite keeps its case-sensitive `<>`.
        let db = Arc::new(bcs_db_local::LocalSqliteDbPlugin::new().expect("fixture"));
        let mysql = DbDirectedEdgeStore::new(db.clone(), DbSqlFlavor::Mysql, "test".into());
        let sqlite = DbDirectedEdgeStore::new(db, DbSqlFlavor::Sqlite, "test".into());
        assert_eq!(mysql.profile_status_visible("status"),
            "NOT (CAST(status AS BINARY) = CAST('deleted' AS BINARY))");
        assert!(!mysql.profile_status_visible("status").contains("<> 'deleted'"));
        assert_eq!(mysql.profile_status_visible("p.status"),
            "NOT (CAST(p.status AS BINARY) = CAST('deleted' AS BINARY))");
        assert_eq!(sqlite.profile_status_visible("status"), "status <> 'deleted'");
        assert_eq!(sqlite.profile_status_visible("p.status"), "p.status <> 'deleted'");
    }
}
