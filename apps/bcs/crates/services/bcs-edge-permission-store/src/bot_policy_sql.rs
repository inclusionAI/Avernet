//! Pure SQL builders for the dedicated `bot_policy` profile.
//!
//! The store assembles these statements; core/application callers never see
//! SQL. Everything caller-supplied is a positional parameter — IDs, the bound
//! environment and the canonical JSON texts are never interpolated. MySQL
//! keeps the indexable equality predicates and adds byte-exact residuals so a
//! retained case-insensitive / PAD SPACE collation cannot change which Bot or
//! profile a row belongs to.

use std::collections::HashSet;

use bcs_db_api::{DbRow, DbSqlFlavor, DbStatement, DbValue};
use bcs_service_api::types::bot_policy::{
    merge_policy, policy_value, BotPolicyFact, POLICY_NAME,
};
use bcs_service_api::ServiceResult;

use crate::mapping::sha256_hex;

fn in_placeholders(count: usize) -> String {
    if count == 0 {
        "NULL".to_string()
    } else {
        vec!["?"; count].join(", ")
    }
}

fn binary_in_placeholders(count: usize) -> String {
    if count == 0 {
        "NULL".to_string()
    } else {
        vec!["CAST(? AS BINARY)"; count].join(", ")
    }
}

/// `(bot_uuid, rules_template, status, is_default)` read for the requested live entity
/// Bots.
///
/// EVERY profile named exactly `bot_policy` joins regardless of flag or status:
/// a live Bot coexisting with a tombstoned or duplicate reserved-name row is
/// an integrity error, and filtering to `status='active'` would silently
/// admit it. [`decode_facts`] refuses those rows instead. The caller
/// deduplicates/sorts complete IDs and passes at most
/// [`POLICY_BATCH`](bcs_service_api::types::bot_policy::POLICY_BATCH) per
/// statement.
pub fn facts_statement(flavor: DbSqlFlavor, env: &str, ids: &[String]) -> DbStatement {
    let placeholders = in_placeholders(ids.len());
    let mut params = Vec::with_capacity(2 + ids.len() * 2);
    params.push(DbValue::from(env));
    params.extend(ids.iter().cloned().map(DbValue::from));

    let sql = match flavor {
        DbSqlFlavor::Sqlite => format!(
            "SELECT b.bot_uuid,p.rules_template,p.status,p.is_default \
             FROM bcs_bots b JOIN permission_profiles p \
               ON p.env=b.env AND p.bot_id=b.bot_uuid \
             WHERE b.env=? AND b.bot_uuid IN ({placeholders}) \
               AND b.actor_kind='bot' AND b.is_deleted=0 \
               AND p.name='{POLICY_NAME}' \
             ORDER BY b.bot_uuid"
        ),
        DbSqlFlavor::Mysql => {
            params.push(DbValue::from(env));
            params.extend(ids.iter().cloned().map(DbValue::from));
            format!(
                "SELECT b.bot_uuid,p.rules_template,p.status,p.is_default \
                 FROM bcs_bots b JOIN permission_profiles p \
                   ON p.env=b.env AND p.bot_id=b.bot_uuid \
                  AND CAST(p.env AS BINARY)=CAST(b.env AS BINARY) \
                  AND CAST(p.bot_id AS BINARY)=CAST(b.bot_uuid AS BINARY) \
                 WHERE b.env=? AND b.bot_uuid IN ({placeholders}) \
                   AND b.actor_kind='bot' AND b.is_deleted=0 \
                   AND p.name='{POLICY_NAME}' \
                   AND CAST(b.env AS BINARY)=CAST(? AS BINARY) \
                   AND CAST(b.bot_uuid AS BINARY) IN ({binary_placeholders}) \
                   AND CAST(b.actor_kind AS BINARY)=CAST('bot' AS BINARY) \
                   AND CAST(p.name AS BINARY)=CAST('{POLICY_NAME}' AS BINARY) \
                 ORDER BY b.bot_uuid",
                binary_placeholders = binary_in_placeholders(ids.len()),
            )
        }
    };
    DbStatement::with_params(sql, params)
}

/// Byte-exact in-transaction recheck for already-approved Bot admissions.
pub fn recheck_statement(
    flavor: DbSqlFlavor,
    env: &str,
    approved: &[(String, String)],
) -> DbStatement {
    let ids = approved.iter().map(|(id, _)| id.clone()).collect::<Vec<_>>();
    recheck_candidates(flavor, env, &ids, approved)
}

/// Recheck the full participant set, including legacy Human candidates.
///
/// Reuses the [`facts_statement`] JOIN, environment, liveness and active
/// `bot_policy` predicates, then requires every approved `(id, original text)`
/// pair to still match by exact bytes. The text must be the raw `rules_template`
/// value returned by the pre-read; callers never re-serialize it here. Legacy
/// Group rows defaulted to Bot even for Humans. A live Human registry row
/// satisfies the check without a policy; absent/deleted actors never do.
///
/// Only `b.bot_uuid` is projected and rows are ordered by ID. MySQL appends
/// `FOR UPDATE` so the recheck holds the policy rows through COMMIT.
pub fn recheck_candidates(
    flavor: DbSqlFlavor,
    env: &str,
    ids: &[String],
    approved: &[(String, String)],
) -> DbStatement {
    let placeholders = in_placeholders(ids.len());
    let cast = match flavor {
        DbSqlFlavor::Mysql => "BINARY",
        DbSqlFlavor::Sqlite => "BLOB",
    };
    let condition = if approved.is_empty() {
        "AND 1=0".to_string()
    } else {
        let clauses = approved
            .iter()
            .map(|_| {
                format!("(CAST(b.bot_uuid AS {cast})=CAST(? AS {cast}) AND CAST(p.rules_template AS {cast})=CAST(? AS {cast}))")
            })
            .collect::<Vec<_>>()
            .join(" OR ");
        format!("AND ({clauses})")
    };

    let mut params = Vec::with_capacity(2 + ids.len() * 2 + approved.len() * 2);
    params.push(DbValue::from(env));
    params.extend(ids.iter().cloned().map(DbValue::from));

    let residuals = match flavor {
        DbSqlFlavor::Mysql => {
            params.push(DbValue::from(env));
            params.extend(ids.iter().cloned().map(DbValue::from));
            format!(
                "AND CAST(b.env AS BINARY)=CAST(? AS BINARY) \
                 AND CAST(b.bot_uuid AS BINARY) IN ({binary_placeholders})",
                binary_placeholders = binary_in_placeholders(ids.len()),
            )
        }
        DbSqlFlavor::Sqlite => String::new(),
    };

    params.extend(
        approved
            .iter()
            .flat_map(|(id, raw)| [DbValue::from(id.clone()), DbValue::from(raw.clone())]),
    );

    let locking = match flavor {
        DbSqlFlavor::Mysql => " FOR UPDATE",
        DbSqlFlavor::Sqlite => "",
    };
    // A second reserved-name row may have appeared since the pre-read. Keep
    // the anti-join in this locking read; a status or flag filter would hide it.
    let sql = format!(
        "SELECT b.bot_uuid \
         FROM bcs_bots b LEFT JOIN permission_profiles p \
           ON p.env=b.env AND p.bot_id=b.bot_uuid \
          AND b.actor_kind='bot' AND p.name='{POLICY_NAME}' AND p.is_default=0 AND p.status='active' \
          AND CAST(p.env AS {cast})=CAST(b.env AS {cast}) \
          AND CAST(p.bot_id AS {cast})=CAST(b.bot_uuid AS {cast}) \
          AND CAST(p.name AS {cast})=CAST('{POLICY_NAME}' AS {cast}) \
          AND CAST(p.status AS {cast})=CAST('active' AS {cast}) \
         LEFT JOIN permission_profiles sibling \
           ON sibling.bot_id=p.bot_id AND sibling.env=p.env AND sibling.name=p.name \
          AND sibling.id<>p.id \
          AND CAST(sibling.bot_id AS {cast})=CAST(p.bot_id AS {cast}) \
          AND CAST(sibling.env AS {cast})=CAST(p.env AS {cast}) \
          AND CAST(sibling.name AS {cast})=CAST(p.name AS {cast}) \
         WHERE b.env=? AND b.bot_uuid IN ({placeholders}) \
           AND b.is_deleted=0 AND sibling.id IS NULL {residuals} \
           AND (CAST(b.actor_kind AS {cast})=CAST('human' AS {cast}) \
                OR (CAST(b.actor_kind AS {cast})=CAST('bot' AS {cast}) {condition})) \
         ORDER BY b.bot_uuid{locking}"
    );
    DbStatement::with_params(sql, params)
}

fn invalid_result() -> bcs_service_api::ServiceError {
    bcs_service_api::ServiceError::InternalError("invalid bot_policy result set".into())
}

/// Decodes `(bot_uuid, rules_template, status, is_default)` rows through the T1 policy
/// parser.
///
/// A duplicate ID, a missing column, corrupt policy text or a row that is
/// not exactly `active` (a retained tombstone or duplicate reserved-name
/// history) fails the whole batch; it never selects the first/last value
/// and never admits by picking the active sibling.
pub fn decode_facts(rows: &[DbRow]) -> ServiceResult<Vec<BotPolicyFact>> {
    let mut seen = HashSet::with_capacity(rows.len());
    let mut out = Vec::with_capacity(rows.len());
    for row in rows {
        let id = row
            .get_string("bot_uuid")
            .map_err(|_| invalid_result())?
            .ok_or_else(invalid_result)?;
        let raw = row
            .get_string("rules_template")
            .map_err(|_| invalid_result())?
            .ok_or_else(invalid_result)?;
        let status = row
            .get_string("status")
            .map_err(|_| invalid_result())?
            .ok_or_else(invalid_result)?;
        if status != "active" || row.get_i64("is_default").map_err(|_| invalid_result())? != Some(0) {
            return Err(invalid_result());
        }
        let granted = policy_value(Some(&raw))?.ok_or_else(invalid_result)?;
        if !seen.insert(id.clone()) {
            return Err(invalid_result());
        }
        out.push(BotPolicyFact { id, granted });
    }
    Ok(out)
}

/// Conditional initialization-only seed for the requested live entity Bots.
///
/// The two canonical texts (and their digests) come from [`merge_policy`] with
/// no previous text, so they are deterministic byte-for-byte. The
/// `LEFT JOIN ... p.id IS NULL` predicate makes the insert a no-op when a
/// policy already exists: there is no `REPLACE`, no overwrite upsert and no
/// visibility read for an existing record beyond the join predicate.
pub fn seed_statement(flavor: DbSqlFlavor, env: &str, ids: &[String]) -> DbStatement {
    let yes = merge_policy(None, true)
        .expect("valid deterministic bot_policy seed")
        .expect("a missing text always produces a seed");
    let no = merge_policy(None, false)
        .expect("valid deterministic bot_policy seed")
        .expect("a missing text always produces a seed");
    let yes_digest = sha256_hex(&yes);
    let no_digest = sha256_hex(&no);
    let placeholders = in_placeholders(ids.len());

    let mut params = Vec::with_capacity(6 + ids.len() * 2);
    params.push(DbValue::from(yes));
    params.push(DbValue::from(no));
    params.push(DbValue::from(yes_digest));
    params.push(DbValue::from(no_digest));
    params.push(DbValue::from(env));
    params.extend(ids.iter().cloned().map(DbValue::from));

    let sql = match flavor {
        DbSqlFlavor::Sqlite => format!(
            "INSERT INTO permission_profiles \
               (bot_id,env,name,is_default,status,rules_template,revision,digest,\
                created_by,updated_by) \
             SELECT b.bot_uuid,b.env,'{POLICY_NAME}',0,'active',\
                    CASE WHEN b.visibility='public' THEN ? ELSE ? END,1,\
                    CASE WHEN b.visibility='public' THEN ? ELSE ? END,\
                    'system','system' \
             FROM bcs_bots b LEFT JOIN permission_profiles p \
               ON p.env=b.env AND p.bot_id=b.bot_uuid \
              AND p.name='{POLICY_NAME}' AND p.is_default=0 \
             WHERE b.env=? AND b.bot_uuid IN ({placeholders}) \
               AND b.actor_kind='bot' AND b.is_deleted=0 AND p.id IS NULL"
        ),
        DbSqlFlavor::Mysql => {
            params.push(DbValue::from(env));
            params.extend(ids.iter().cloned().map(DbValue::from));
            format!(
                "INSERT INTO permission_profiles \
                   (bot_id,env,name,is_default,status,rules_template,revision,digest,\
                    created_by,updated_by) \
                 SELECT b.bot_uuid,b.env,'{POLICY_NAME}',0,'active',\
                        CASE WHEN CAST(b.visibility AS BINARY)=CAST('public' AS BINARY) \
                             THEN ? ELSE ? END,1,\
                        CASE WHEN CAST(b.visibility AS BINARY)=CAST('public' AS BINARY) \
                             THEN ? ELSE ? END,\
                        'system','system' \
                 FROM bcs_bots b LEFT JOIN permission_profiles p \
                   ON p.env=b.env AND p.bot_id=b.bot_uuid \
                  AND p.name='{POLICY_NAME}' AND p.is_default=0 \
                  AND CAST(p.env AS BINARY)=CAST(b.env AS BINARY) \
                  AND CAST(p.bot_id AS BINARY)=CAST(b.bot_uuid AS BINARY) \
                  AND CAST(p.name AS BINARY)=CAST('{POLICY_NAME}' AS BINARY) \
                 WHERE b.env=? AND b.bot_uuid IN ({placeholders}) \
                   AND b.actor_kind='bot' AND b.is_deleted=0 AND p.id IS NULL \
                   AND CAST(b.env AS BINARY)=CAST(? AS BINARY) \
                   AND CAST(b.bot_uuid AS BINARY) IN ({binary_placeholders}) \
                   AND CAST(b.actor_kind AS BINARY)=CAST('bot' AS BINARY)",
                binary_placeholders = binary_in_placeholders(ids.len()),
            )
        }
    };
    DbStatement::with_params(sql, params)
}
