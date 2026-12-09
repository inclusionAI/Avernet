//! Shared SQL for edge-owned friendship reads.

use bcs_db_api::{DbSqlFlavor, DbStatement, DbValue};

pub(crate) const FRIEND_QUERY_CHUNK: usize = 100;

/// Build the common active-default friend relation. Candidate IDs, when
/// present, must be a non-empty chunk of at most [`FRIEND_QUERY_CHUNK`] IDs.
/// Every identity enters through placeholders; only SQL syntax is formatted.
pub fn friend_peers_cte(
    flavor: DbSqlFlavor,
    actor: &str,
    env: &str,
    candidate_ids: Option<&[String]>,
) -> (String, Vec<DbValue>) {
    assert!(candidate_ids.is_none_or(|ids| !ids.is_empty() && ids.len() <= FRIEND_QUERY_CHUNK));

    let (outbound_id, inbound_id) = match flavor {
        DbSqlFlavor::Mysql => ("CAST(g.to_id AS BINARY)", "CAST(g.from_id AS BINARY)"),
        DbSqlFlavor::Sqlite => ("g.to_id COLLATE BINARY", "g.from_id COLLATE BINARY"),
    };
    let placeholders = candidate_ids.map(|ids| vec!["?"; ids.len()].join(", "));
    let binary_placeholders = candidate_ids.map(|ids| vec!["CAST(? AS BINARY)"; ids.len()].join(", "));
    let outbound_candidates = placeholders.as_ref().map(|values| format!(" AND g.to_id IN ({values})"));
    let inbound_candidates = placeholders.map(|values| format!(" AND g.from_id IN ({values})"));

    let mut params = Vec::new();
    let mut push_branch = || {
        params.push(DbValue::from(actor));
        params.push(DbValue::from(env));
        if let Some(ids) = candidate_ids {
            params.extend(ids.iter().map(|id| DbValue::from(id.as_str())));
        }
        if flavor == DbSqlFlavor::Mysql {
            // The plain predicates above remain indexable on legacy
            // case-insensitive collations. Binary residuals restore exact ID
            // semantics for actor, environment and profile ownership.
            params.push(DbValue::from(actor));
            params.push(DbValue::from(env));
            if let Some(ids) = candidate_ids {
                params.extend(ids.iter().map(|id| DbValue::from(id.as_str())));
            }
        }
    };
    let human = actor.starts_with("human_");
    push_branch();
    if !human {
        push_branch();
    }

    let exact = |outbound: bool| {
        if flavor != DbSqlFlavor::Mysql {
            return String::new();
        }
        let actor_column = if outbound { "from_id" } else { "to_id" };
        let peer_column = if outbound { "to_id" } else { "from_id" };
        let candidates = binary_placeholders.as_ref().map(|values| {
            format!(" AND CAST(g.{peer_column} AS BINARY) IN ({values})")
        }).unwrap_or_default();
        format!(
            " AND CAST(g.{actor_column} AS BINARY) = CAST(? AS BINARY) \
               AND CAST(g.env AS BINARY) = CAST(? AS BINARY) \
               AND CAST(p.env AS BINARY) = CAST(g.env AS BINARY) \
               AND CAST(p.bot_id AS BINARY) = CAST(g.to_id AS BINARY){candidates}"
        )
    };
    let live_edge = "FROM edge_grants g JOIN permission_profiles p ON p.id = g.grant_ref_id
        AND p.env = g.env AND p.bot_id = g.to_id AND p.is_default = 1 AND p.status = 'active'";
    let valid = "g.status = 'approved' AND g.grant_kind = 'permission_profile'";
    let human_peer = human_peer_predicate(flavor);
    let outbound = format!("SELECT {outbound_id} AS peer_id, 1 AS outgoing {live_edge}
        WHERE g.from_id = ? AND g.env = ? AND {valid}{}{}",
        outbound_candidates.unwrap_or_default(), exact(true));
    let peers = if human {
        // Human→Bot is sufficient. Never manufacture a friendship targeting a Human.
        format!("SELECT DISTINCT peer_id FROM ({outbound}) outbound WHERE NOT ({human_peer})")
    } else {
        let inbound = format!("SELECT {inbound_id} AS peer_id, 0 AS outgoing {live_edge}
            WHERE g.to_id = ? AND g.env = ? AND {valid}{}{}",
            inbound_candidates.unwrap_or_default(), exact(false));
        // For a Bot peer require an actual edge in each direction, not two rows
        // in one direction. Human peers only need the incoming Human→Bot edge.
        format!("SELECT peer_id FROM (
            {outbound} AND {outbound_id} != {inbound_id}
            UNION ALL {inbound}
        ) directions GROUP BY peer_id
        HAVING MIN(outgoing) = 0 AND (MAX(outgoing) = 1 OR {human_peer})")
    };
    (format!("WITH friend_ids(peer_id) AS ({peers})"), params)
}

/// `peer_id` uses byte-exact identity; the reserved Human prefix is case-sensitive.
pub(super) fn human_peer_predicate(flavor: DbSqlFlavor) -> &'static str {
    match flavor {
        DbSqlFlavor::Mysql => "SUBSTR(peer_id, 1, 6) = CAST('human_' AS BINARY)",
        DbSqlFlavor::Sqlite => "SUBSTR(peer_id, 1, 6) COLLATE BINARY = 'human_'",
    }
}

/// Build the directed Human→Bot lookup against each target's active default profile.
pub fn human_friend_bots_statement(
    flavor: DbSqlFlavor,
    human_id: &str,
    env: &str,
    bot_ids: &[String],
) -> DbStatement {
    assert!(!bot_ids.is_empty() && bot_ids.len() <= FRIEND_QUERY_CHUNK);
    let placeholders = vec!["?"; bot_ids.len()].join(", ");
    let mut params = vec![DbValue::from(human_id), DbValue::from(env)];
    params.extend(bot_ids.iter().map(|id| DbValue::from(id.as_str())));
    let (peer, exact) = match flavor {
        DbSqlFlavor::Sqlite => ("g.to_id COLLATE BINARY", String::new()),
        DbSqlFlavor::Mysql => {
            let binary_ids = vec!["CAST(? AS BINARY)"; bot_ids.len()].join(", ");
            params.push(DbValue::from(human_id));
            params.push(DbValue::from(env));
            params.extend(bot_ids.iter().map(|id| DbValue::from(id.as_str())));
            ("CAST(g.to_id AS BINARY)", format!(
                " AND CAST(g.from_id AS BINARY) = CAST(? AS BINARY) \
                   AND CAST(g.env AS BINARY) = CAST(? AS BINARY) \
                   AND CAST(g.to_id AS BINARY) IN ({binary_ids}) \
                   AND CAST(p.env AS BINARY) = CAST(g.env AS BINARY) \
                   AND CAST(p.bot_id AS BINARY) = CAST(g.to_id AS BINARY)"
            ))
        }
    };
    DbStatement::with_params(format!(
        "SELECT DISTINCT {peer} AS peer_id FROM edge_grants g \
         JOIN permission_profiles p ON p.id = g.grant_ref_id \
           AND p.bot_id = g.to_id AND p.env = g.env \
           AND p.is_default = 1 AND p.status = 'active' \
         WHERE g.from_id = ? AND g.env = ? AND g.to_id IN ({placeholders}) \
           AND g.status = 'approved' AND g.grant_kind = 'permission_profile'{exact}"
    ), params)
}
