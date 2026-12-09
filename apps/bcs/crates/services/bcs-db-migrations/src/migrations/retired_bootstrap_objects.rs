//! Retired bootstrap objects (spec §5.1): the two legacy friendship tables
//! and their six indexes.
//!
//! The historical baseline DDL (`baseline.rs`) is frozen and keeps spelling
//! these CREATE statements, so the current bootstrap phases (tables, then
//! indexes) must skip exactly this set on fresh databases and on every
//! restart after upgrade. Matching is schema metadata expressed through
//! CREATE-header parsing only — an object is recognized solely from the
//! `CREATE TABLE IF NOT EXISTS` / `CREATE INDEX IF NOT EXISTS` /
//! `CREATE UNIQUE INDEX IF NOT EXISTS` header of a frozen statement; there
//! is deliberately no substring (`contains("friend")`) heuristic, so
//! `bcs_actor_relations`, the edge-permission tables and any future
//! friend-adjacent name stay in the bootstrap.
//!
//! The versioned retirement migration (SQLite 048 / MySQL 050) drops any
//! tables an old deployment still holds; it performs no `DELETE` on
//! `bcs_actor_relations` and writes nothing to the edge tables.

/// The exact frozen set of retired bootstrap objects: two tables and their
/// six indexes, in the frozen baseline declaration order.
pub(crate) const RETIRED_BOOTSTRAP_OBJECTS: &[&str] = &[
    "bcs_friendships",
    "bcs_friend_requests",
    "uk_friendships_pair",
    "idx_friendships_left",
    "idx_friendships_right",
    "uk_friend_requests_req",
    "idx_friend_requests_from",
    "idx_friend_requests_to",
];

/// Parse the created object name out of a
/// `CREATE TABLE/INDEX/UNIQUE INDEX IF NOT EXISTS <name>` header.
/// Any other statement shape parses to `None`; this is exact header-token
/// parsing, never a text-substring match.
pub(crate) fn create_header_object_name(sql: &str) -> Option<&str> {
    let tokens: Vec<&str> = sql.split_whitespace().collect();
    if !tokens.first()?.eq_ignore_ascii_case("create") {
        return None;
    }
    let mut i = 1;
    if tokens.get(i)?.eq_ignore_ascii_case("unique") {
        i += 1;
    }
    if !tokens.get(i)?.eq_ignore_ascii_case("table")
        && !tokens.get(i)?.eq_ignore_ascii_case("index")
    {
        return None;
    }
    i += 1;
    for keyword in ["if", "not", "exists"] {
        if !tokens.get(i)?.eq_ignore_ascii_case(keyword) {
            return None;
        }
        i += 1;
    }
    tokens.get(i)?.split('(').next().filter(|name| !name.is_empty())
}

/// Whether a bootstrap DDL statement creates one of the retired objects and
/// must therefore be skipped by both current bootstrap phases.
pub(crate) fn is_retired_bootstrap_ddl(sql: &str) -> bool {
    create_header_object_name(sql).is_some_and(|name| {
        RETIRED_BOOTSTRAP_OBJECTS
            .iter()
            .any(|retired| retired.eq_ignore_ascii_case(name))
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::baseline::SQLITE_DDL_STATEMENTS;
    use std::collections::BTreeSet;

    #[test]
    fn retired_set_matches_frozen_baseline_exactly() {
        let matched: BTreeSet<String> = SQLITE_DDL_STATEMENTS
            .iter()
            .copied()
            .filter(|ddl| is_retired_bootstrap_ddl(ddl))
            .filter_map(|ddl| create_header_object_name(ddl))
            .map(str::to_string)
            .collect();
        let expected: BTreeSet<String> = RETIRED_BOOTSTRAP_OBJECTS
            .iter()
            .copied()
            .map(str::to_string)
            .collect();
        assert_eq!(matched, expected);
        assert_eq!(expected.len(), 8);
    }

    #[test]
    fn filter_never_touches_relations_edges_or_other_bootstrap_ddl() {
        for ddl in SQLITE_DDL_STATEMENTS.iter().copied() {
            if is_retired_bootstrap_ddl(ddl) {
                continue;
            }
            if let Some(name) = create_header_object_name(ddl) {
                assert!(
                    !RETIRED_BOOTSTRAP_OBJECTS
                        .iter()
                        .any(|retired| retired.eq_ignore_ascii_case(name)),
                    "non-retired object {name} must not be filtered"
                );
            }
        }
        for retained in [
            "CREATE TABLE IF NOT EXISTS bcs_actor_relations (id INTEGER PRIMARY KEY)",
            "CREATE INDEX IF NOT EXISTS idx_relations_from_env_creator ON bcs_actor_relations(from_id, env, is_creator)",
            "CREATE TABLE IF NOT EXISTS edge_grants (id INTEGER PRIMARY KEY)",
            "CREATE UNIQUE INDEX IF NOT EXISTS uk_edge_from_to_env_ref ON edge_grants(from_id)",
        ] {
            assert!(
                !is_retired_bootstrap_ddl(retained),
                "retained DDL must not be filtered: {retained}"
            );
        }
    }

    #[test]
    fn create_header_parsing_is_exact_not_substring() {
        assert_eq!(
            create_header_object_name("CREATE TABLE IF NOT EXISTS bcs_friendships (id INTEGER)"),
            Some("bcs_friendships")
        );
        assert_eq!(
            create_header_object_name("CREATE TABLE IF NOT EXISTS bcs_friendships(id INTEGER)"),
            Some("bcs_friendships")
        );
        assert_eq!(
            create_header_object_name("create unique index if not exists UK_FRIENDSHIPS_PAIR on t"),
            Some("UK_FRIENDSHIPS_PAIR")
        );
        // A friend-adjacent name that is NOT in the retired set never matches.
        assert!(!is_retired_bootstrap_ddl(
            "CREATE TABLE IF NOT EXISTS bcs_friendship_audit (id INTEGER)"
        ));
        for other in [
            "CREATE TABLE bcs_friendships",
            "CREATE INDEX uk_friendships_pair ON bcs_friendships(left_bot)",
            "ALTER TABLE bcs_friendships ADD COLUMN x",
            "DROP TABLE IF EXISTS bcs_friendships",
            "INSERT INTO bcs_friendships VALUES (1)",
            "CREATE TABLE IF EXISTS bcs_friendships (id INTEGER)",
        ] {
            assert_eq!(create_header_object_name(other), None, "{other}");
            assert!(!is_retired_bootstrap_ddl(other), "{other}");
        }
    }
}
