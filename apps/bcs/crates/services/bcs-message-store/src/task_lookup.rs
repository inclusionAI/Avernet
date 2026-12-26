//! Compatibility lookup for short references and deliveries with historical random keys.
use bcs_db_api::{DbStatement, db_get_column};
use bcs_domain::message_delivery::PersistedMessageDelivery;
use bcs_service_api::port::repo::message_delivery::{MessageDeliveryRepoError as Error, TASK_HANDLE_HISTORY_LIMIT};
use crate::MySqlMessageStore;

pub(crate) fn valid_prefix(prefix: &str) -> bool {
    (8..=32).contains(&prefix.len()) && prefix.bytes().all(|b| b.is_ascii_hexdigit())
        || prefix.starts_with("apss_") && (8..=64).contains(&prefix.len())
            && prefix[5..].bytes().all(|b| b.is_ascii_hexdigit())
}

pub(crate) async fn lookup(repo: &MySqlMessageStore, prefix: &str, cutoff: i64, legacy_intents: &[String]) -> Result<Vec<PersistedMessageDelivery>, Error> {
    lookup_batch(repo, &[prefix.to_owned()], cutoff, legacy_intents).await
}

pub(crate) async fn lookup_batch(repo: &MySqlMessageStore, prefixes: &[String], cutoff: i64, legacy_intents: &[String]) -> Result<Vec<PersistedMessageDelivery>, Error> {
    if prefixes.is_empty() || prefixes.len() > 20 || prefixes.iter().any(|p| !valid_prefix(p)) {
        return Err(Error::Invalid("task lookup requires 1..20 task prefixes".into()));
    }
    validate_legacy(legacy_intents)?;
    let mut params: Vec<bcs_db_api::DbValue> = Vec::new();
    let prefixes: std::collections::BTreeSet<_> = prefixes.iter().map(|p| p.to_ascii_lowercase()).collect();
    for prefix in &prefixes {
        params.extend([prefix.as_str().into(), format!("{prefix}g").into()]);
    }
    let selectors = vec!["SELECT ? AS prefix_key, ? AS upper_key"; prefixes.len()].join(" UNION ALL ");
    let legacy = if legacy_intents.is_empty() { "SELECT NULL AS intent WHERE 0=1".to_owned() }
        else { vec!["SELECT ? AS intent"; legacy_intents.len()].join(" UNION ALL ") };
    params.extend(legacy_intents.iter().map(|id| bcs_db_api::DbValue::from(id.as_str())));
    params.extend([repo.env.as_str().into(), cutoff.into(), cutoff.into(), repo.env.as_str().into(), repo.env.as_str().into()]);

    // Only static JSON paths are interpolated. Prefixes, environments and cutoffs are bound.
    let extract = |path: &str| {
        let json = format!("JSON_EXTRACT(semantic_projection_json, '{path}')");
        if repo.flavor == bcs_db_api::DbSqlFlavor::Mysql { format!("JSON_UNQUOTE({json})") } else { json }
    };
    let sql = format!(include_str!("task_lookup.sql"), selectors = selectors, legacy = legacy,
        history_limit = TASK_HANDLE_HISTORY_LIMIT, probe_limit = TASK_HANDLE_HISTORY_LIMIT + 1,
        leg = extract("$.task.leg"), task_id = extract("$.task.task_id"),
        intent_id = extract("$.task.assignment_intent_id"), rejected = extract("$.task_rejected_id"),
        uncertain = extract("$.task_uncertain_id"));
    let rows = repo.db.query(DbStatement::with_params(sql, params)).await.map_err(|e| Error::Storage(e.to_string()))?;
    rows.into_iter().map(|row| {
        let exceeded: i64 = db_get_column(&row, "history_exceeded").map_err(|e| Error::Storage(e.to_string()))?;
        if exceeded != 0 { return Err(Error::TaskHistoryLimit); }
        crate::delivery::row_to_delivery(row)
    }).collect()
}

pub(crate) fn memory(rows: &[PersistedMessageDelivery], prefix: &str, cutoff: i64, legacy_intents: &[String]) -> Result<Vec<PersistedMessageDelivery>, Error> {
    if !valid_prefix(prefix) { return Err(Error::Invalid("invalid task prefix".into())); }
    validate_legacy(legacy_intents)?;
    let prefix = prefix.to_ascii_lowercase();
    let mut tasks = std::collections::BTreeMap::<String, PersistedMessageDelivery>::new();
    let mut known_intents = std::collections::BTreeSet::new();
    for row in rows {
        let task = &row.semantic_projection_json["task"];
        if let Some(id) = row.semantic_projection_json["task_rejected_id"].as_str().or_else(||
            task["assignment_intent_id"].as_str().and_then(|id| id.strip_prefix("bcs_intent_"))) {
            known_intents.insert(id.to_owned());
        }
        if row.flow_kind == bcs_domain::message_delivery::DeliveryFlowKind::Task && task["leg"] == "dispatch" {
            if let Some(id) = task["task_id"].as_str() { known_intents.insert(id.replace('-', "").to_ascii_lowercase()); }
        }
    }
    for row in rows {
        if let Some(id) = row.semantic_projection_json["task_uncertain_id"].as_str() {
            if known_intents.contains(id) || legacy_intents.iter().any(|known| known == id) { continue; }
            if id.starts_with(&prefix) { tasks.insert(format!("unknown:{id}"), row.clone()); }
            continue;
        }
        if row.terminal_at_ms.is_some_and(|t| t < cutoff) && !(row.state.status == bcs_domain::message_delivery::MessageDeliveryStatus::Expired && row.state.may_have_been_sent) { continue; }
        if let Some(id) = row.semantic_projection_json["task_rejected_id"].as_str() {
            if row.created_at_ms >= cutoff && id.starts_with(&prefix) { tasks.insert(id.into(), row.clone()); }
            continue;
        }
        if row.flow_kind != bcs_domain::message_delivery::DeliveryFlowKind::Task { continue; }
        let task = &row.semantic_projection_json["task"];
        if task["leg"] != "dispatch" { continue; }
        let Some(id) = task["task_id"].as_str() else { continue; };
        let id = id.replace('-', "").to_ascii_lowercase();
        let intent = task["assignment_intent_id"].as_str().unwrap_or("").trim_start_matches("bcs_intent_").to_ascii_lowercase();
        if !id.starts_with(&prefix) && !intent.starts_with(&prefix) { continue; }
        if tasks.get(&id).is_none_or(|old| (row.state.state_version, row.updated_at_ms) > (old.state.state_version, old.updated_at_ms)) {
            tasks.insert(id, row.clone());
        }
    }
    let mut known = 0; let mut unknown = 0;
    Ok(tasks.into_iter().filter_map(|(id, row)| {
        let count = if id.starts_with("unknown:") { &mut unknown } else { &mut known };
        *count += 1; (*count <= 2).then_some(row)
    }).collect())
}

fn validate_legacy(intents: &[String]) -> Result<(), Error> {
    if intents.len() > 256 || intents.iter().any(|id| id.len() != 32 || !valid_prefix(id)) {
        return Err(Error::Invalid("legacy correlation budget exceeded or invalid".into()));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn apss_prefix_is_valid() {
        assert!(valid_prefix("apss_18d"));
        assert!(valid_prefix(&format!("apss_{}", "a".repeat(32))));
        assert!(!valid_prefix("apss_"));
        assert!(!valid_prefix("apss_xyz"));
        assert!(valid_prefix("abcdef12"));
    }
}
