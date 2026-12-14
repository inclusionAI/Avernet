//! Atomic directed default-profile relationship management. No migrations or mirrors.
use std::sync::Arc;
use async_trait::async_trait;
use bcs_edge_log_context::current_edge_log_context;
use bcs_db_api::{DbError, DbPlugin, DbRow, DbSqlFlavor, DbStatement, DbTransactionParam as Param,
    DbTransactionStep as Step, DbTransactionStepResult as StepResult, DbValue};
use bcs_service_api::{ServiceError, ServiceResult};
use bcs_service_api::port::repo::directed_edge::DirectedEdgeRepoPort;
use bcs_service_api::types::directed_edge::*;
use super::mapping::{required_string, required_u64, optional_string, WILDCARD_ALLOW, sha256_hex};

mod transaction;

pub struct DbDirectedEdgeStore {
    db: Arc<dyn DbPlugin>,
    flavor: DbSqlFlavor,
    env: String,
}

#[derive(Debug)]
struct Snapshot {
    /// Both rows are retained for the in-transaction liveness/identity guard.
    bots: Vec<(String, bool)>,
    profile: Option<u64>,
    edge: Option<u64>,
    state: DirectedEdgeState,
}

impl DbDirectedEdgeStore {
    pub fn new(db: Arc<dyn DbPlugin>, flavor: DbSqlFlavor, env: String) -> Self {
        Self { db, flavor, env }
    }

    fn lock_suffix(&self) -> &'static str {
        match self.flavor { DbSqlFlavor::Mysql => " FOR UPDATE", DbSqlFlavor::Sqlite => "" }
    }

    /// Indexed point lookup followed by a byte-exact residual on MySQL.
    /// The plain `=` keeps the column index usable (the write transaction runs
    /// while holding Bot locks); the CAST only disambiguates case variants that
    /// the default collation would collapse. Bind the plain value first, then
    /// the exact one — see `point_params`.
    fn point_lookup(&self, column: &str) -> String {
        match self.flavor {
            DbSqlFlavor::Mysql => format!("{column} = ? AND CAST({column} AS BINARY) = CAST(? AS BINARY)"),
            DbSqlFlavor::Sqlite => format!("{column} = ?"),
        }
    }

    /// Column-to-column join with the same plain-then-exact shape, no binds.
    fn join_lookup(&self, left: &str, right: &str) -> String {
        match self.flavor {
            DbSqlFlavor::Mysql => format!("{left} = {right} AND CAST({left} AS BINARY) = CAST({right} AS BINARY)"),
            DbSqlFlavor::Sqlite => format!("{left} = {right}"),
        }
    }

    /// Parameters for one `point_lookup`, in placeholder order.
    fn point_params(&self, value: &str) -> Vec<DbValue> {
        match self.flavor {
            DbSqlFlavor::Mysql => vec![DbValue::from(value), DbValue::from(value)],
            DbSqlFlavor::Sqlite => vec![DbValue::from(value)],
        }
    }

    /// Keep every profile status visible except the exact lowercase tombstone.
    /// `utf8mb4_0900_ai_ci` makes 'DELETED' = 'deleted', so a plain `<>` would
    /// still hide an unknown case variant before the parser can report it.
    fn profile_status_visible(&self, column: &str) -> String {
        match self.flavor {
            DbSqlFlavor::Mysql => format!("NOT (CAST({column} AS BINARY) = CAST('deleted' AS BINARY))"),
            DbSqlFlavor::Sqlite => format!("{column} <> 'deleted'"),
        }
    }

    fn db_error(&self, c: &DirectedEdgeCommand, operation: &str, action: DirectedEdgeAction, error: &DbError) -> ServiceError {
        // GET failures propagate normally but do not enter relationship audit output.
        if action == DirectedEdgeAction::Get {
            return ServiceError::InternalError("directed relationship storage operation failed".into());
        }
        // Never publish raw SQL/driver errors or bound values to callers/logs.
        let context = current_edge_log_context();
        tracing::warn!(target: "bcs_edge_grants", operation, env = %self.env, from_id = %c.from_bot_id, to_id = %c.to_bot_id,
            traceId = %super::logging::edge_trace_id(&context), request_id = context.request_id(),
            actor_id = %context.actor_id(), caller_type = context.caller_type(), providerId = %context.provider_id(),
            error_kind = %db_error_kind(error), result = "failed", "directed edge storage failed");
        ServiceError::InternalError("directed relationship storage operation failed".into())
    }

    async fn snapshot(&self, c: &DirectedEdgeCommand, action: DirectedEdgeAction) -> ServiceResult<Snapshot> {
        // Keep the indexed prefilters and add byte-exact residuals on MySQL.
        // A case-insensitive near-match is an unavailable endpoint, not corruption.
        let (bot_exact, binding_exact, profile_exact, edge_exact, invalid_ref) = match self.flavor {
            DbSqlFlavor::Mysql => (
                " AND CAST(b.env AS BINARY) = CAST(? AS BINARY) AND CAST(b.bot_uuid AS BINARY) IN (CAST(? AS BINARY), CAST(? AS BINARY))",
                " AND CAST(x.bot_uuid AS BINARY) = CAST(b.bot_uuid AS BINARY) AND CAST(x.env AS BINARY) = CAST(b.env AS BINARY)",
                " AND CAST(bot_id AS BINARY) = CAST(? AS BINARY) AND CAST(env AS BINARY) = CAST(? AS BINARY)",
                " AND CAST(g.from_id AS BINARY) = CAST(? AS BINARY) AND CAST(g.to_id AS BINARY) = CAST(? AS BINARY) AND CAST(g.env AS BINARY) = CAST(? AS BINARY)",
                "p.id IS NULL OR CAST(p.bot_id AS BINARY) <> CAST(g.to_id AS BINARY) OR CAST(p.env AS BINARY) <> CAST(g.env AS BINARY)",
            ),
            DbSqlFlavor::Sqlite => ("", "", "", "", "p.id IS NULL OR p.bot_id <> g.to_id OR p.env <> g.env"),
        };
        let (profile_visible, ref_visible) = (self.profile_status_visible("status"), self.profile_status_visible("p.status"));
        let mut bot_params = vec![self.env.clone().into(), c.from_bot_id.clone().into(), c.to_bot_id.clone().into()];
        let mut profile_params = vec![c.to_bot_id.clone().into(), self.env.clone().into()];
        let mut edge_params = vec![c.from_bot_id.clone().into(), c.to_bot_id.clone().into(), self.env.clone().into()];
        if self.flavor == DbSqlFlavor::Mysql {
            bot_params.extend(bot_params.clone());
            profile_params.extend(profile_params.clone());
            edge_params.extend(edge_params.clone());
        }
        // A consistent read transaction; no ensure-profile or other hidden write.
        let steps = vec![
            Step::Query(DbStatement::with_params(format!(
                "SELECT b.bot_uuid, b.env, b.provider_id, b.provider_bot_ref, b.actor_kind, b.is_deleted, \
                    x.provider_id AS binding_provider, x.provider_bot_ref AS binding_ref, x.disabled AS binding_disabled \
                 FROM bcs_bots b LEFT JOIN bcs_provider_bot_bindings x ON x.bot_uuid = b.bot_uuid AND x.env = b.env{binding_exact} \
                 WHERE b.env = ? AND b.bot_uuid IN (?, ?){bot_exact} ORDER BY b.bot_uuid LIMIT 3"), bot_params)),
            // Skip only the legitimate `deleted` history: an unknown status stays
            // visible so the row parser reports it instead of hiding the row.
            Step::Query(DbStatement::with_params(format!(
                "SELECT * FROM permission_profiles WHERE bot_id = ? AND env = ? AND is_default = 1 AND {profile_visible}{profile_exact} LIMIT 2"), profile_params)),
            // Select the current default, but keep broken references visible
            // even when the referenced profile is deleted or non-default.
            Step::Query(DbStatement::with_params(format!(
                "SELECT g.id, g.from_id, g.to_id, g.env, g.grant_ref_id, g.status, g.rules, \
                    g.originator_policy_type, g.originator_policy_data, p.id AS profile_id, \
                    p.bot_id AS profile_bot, p.env AS profile_env, p.status AS profile_status \
                 FROM edge_grants g LEFT JOIN permission_profiles p ON p.id = g.grant_ref_id \
                 WHERE g.from_id = ? AND g.to_id = ? AND g.env = ? AND g.grant_kind = 'permission_profile'{edge_exact} \
                   AND ({invalid_ref} OR (p.is_default = 1 AND {ref_visible})) LIMIT 2"), edge_params)),
        ];
        let results = self.db.transaction(steps).await.map_err(|e| self.db_error(c, "read", action, &e))?;
        let bots = rows(&results, 0)?;
        if bots.len() != 2 { return Err(endpoint_unavailable()); }
        // Check both scopes before lifecycle/integrity details of either endpoint.
        for b in bots {
            if optional_string(b, "provider_id")?.as_deref() != Some(c.provider_id.as_str()) {
                return Err(endpoint_unavailable());
            }
        }
        let mut endpoints = Vec::with_capacity(2);
        for b in bots {
            let id = required_string(b, "bot_uuid")?;
            if (id != c.from_bot_id && id != c.to_bot_id) || required_string(b, "env")? != self.env
                || required_string(b, "actor_kind")? != "bot" {
                return Err(invalid_record());
            }
            let retired = integer(b, "is_deleted")? != 0;
            if let Some(provider) = optional_string(b, "binding_provider")? {
                if provider != c.provider_id || optional_string(b, "binding_ref")? != optional_string(b, "provider_bot_ref")? {
                    return Err(invalid_record());
                }
                if !retired && integer(b, "binding_disabled")? != 0 {
                    return Err(ServiceError::Forbidden("Bot Provider binding is disabled".into()));
                }
            }
            if retired && action == DirectedEdgeAction::Grant {
                return Err(ServiceError::Forbidden("Cannot establish authorization for a retired Bot".into()));
            }
            endpoints.push((id, retired));
        }
        let profiles = rows(&results, 1)?;
        if profiles.len() > 1 { return Err(invalid_record()); }
        let profile = if let Some(p) = profiles.first() {
            let parsed = super::mapping::row_to_permission_profile(p)?;
            if parsed.bot_id != c.to_bot_id || parsed.env != self.env { return Err(invalid_record()); }
            Some(parsed.permission_profile_id)
        } else { None };
        let edges = rows(&results, 2)?;
        if edges.len() > 1 { return Err(invalid_record()); }
        let (edge, state) = if let Some(g) = edges.first() {
            if required_string(g, "from_id")? != c.from_bot_id || required_string(g, "to_id")? != c.to_bot_id
                || required_string(g, "env")? != self.env
                || profile != Some(required_u64(g, "grant_ref_id")?)
                || optional_string(g, "profile_bot")?.as_deref() != Some(c.to_bot_id.as_str())
                || optional_string(g, "profile_env")?.as_deref() != Some(self.env.as_str())
                || optional_string(g, "profile_status")?.as_deref() != Some("active")
                || optional_string(g, "rules")?.is_some() || optional_string(g, "originator_policy_data")?.is_some()
                || required_string(g, "originator_policy_type")? != "any" { return Err(invalid_record()); }
            let state = match required_string(g, "status")?.as_str() {
                "approved" => DirectedEdgeState::Approved, "revoked" => DirectedEdgeState::Revoked,
                _ => return Err(invalid_record()),
            };
            (Some(required_u64(g, "id")?), state)
        } else { (None, DirectedEdgeState::Absent) };
        Ok(Snapshot { bots: endpoints, profile, edge, state })
    }
}

#[async_trait]
impl DirectedEdgeRepoPort for DbDirectedEdgeStore {
    async fn execute(&self, c: &DirectedEdgeCommand, action: DirectedEdgeAction) -> ServiceResult<DirectedEdgeResult> {
        for attempt in 0..3 {
            let snapshot = self.snapshot(c, action).await?;
            if action == DirectedEdgeAction::Get {
                return Ok(DirectedEdgeResult { env: self.env.clone(), state: snapshot.state, outcome: None });
            }
            let steps = self.mutation(c, action, &snapshot);
            match self.db.transaction(steps).await {
                Ok(_) => {
                    let (state, outcome) = outcome(action, snapshot.state);
                    let context = current_edge_log_context();
                    tracing::info!(target: "bcs_edge_grants", operation = action.as_str(),
                        from_id = %c.from_bot_id, to_id = %c.to_bot_id, env = %self.env,
                        providerId = %context.provider_id(), actor_id = %context.actor_id(), caller_type = context.caller_type(),
                        request_id = context.request_id(), traceId = %super::logging::edge_trace_id(&context),
                        previous_status = snapshot.state.as_str(), status = state.as_str(), change = outcome.as_str(),
                        default_created = (action == DirectedEdgeAction::Grant && snapshot.profile.is_none()),
                        result = "committed", "directed edge transaction committed");
                    return Ok(DirectedEdgeResult { env: self.env.clone(), state, outcome: Some(outcome) });
                }
                // Query-result guards report InvalidInput when the expected row is
                // absent. Like authority::managers, retry these local rollbacks,
                // not Timeout/backend errors whose commit outcome may be unknown.
                Err(e) if attempt < 2 && (matches!(e, DbError::ConditionFailed { .. } | DbError::InvalidInput(_)) || e.is_duplicate_key()) => continue,
                Err(e) => return Err(self.db_error(c, "mutate", action, &e)),
            }
        }
        Err(ServiceError::InternalError("directed relationship concurrent update".into()))
    }
}

fn outcome(action: DirectedEdgeAction, state: DirectedEdgeState) -> (DirectedEdgeState, DirectedEdgeOutcome) {
    use DirectedEdgeOutcome as O;
    use DirectedEdgeState as S;
    match (action, state) {
        (DirectedEdgeAction::Grant, S::Absent) => (S::Approved, O::Created),
        (DirectedEdgeAction::Grant, S::Revoked) => (S::Approved, O::Reactivated),
        (DirectedEdgeAction::Grant, S::Approved) => (S::Approved, O::Unchanged),
        (DirectedEdgeAction::Revoke, S::Approved) => (S::Revoked, O::Revoked),
        (_, S::Revoked) => (S::Revoked, O::Unchanged),
        _ => (S::Absent, O::Absent),
    }
}
fn endpoint_unavailable() -> ServiceError {
    ServiceError::Forbidden("Endpoints are unavailable to this Provider".into())
}
fn invalid_record() -> ServiceError { ServiceError::InternalError("Invalid directed relationship record".into()) }
fn rows(results: &[StepResult], i: usize) -> ServiceResult<&[DbRow]> {
    match results.get(i) { Some(StepResult::Rows(rows)) => Ok(rows), _ => Err(invalid_record()) }
}
fn integer(row: &DbRow, name: &str) -> ServiceResult<i64> {
    row.get_i64(name).map_err(|_| invalid_record())?.ok_or_else(invalid_record)
}
fn db_error_kind(e: &DbError) -> &'static str {
    match e { DbError::ConditionFailed {..} => "condition", DbError::InvalidInput(_) => "input",
        DbError::Conversion(_) => "decode", DbError::Timeout => "timeout", DbError::Unsupported(_) => "unsupported",
        DbError::Backend(_) => "backend" }
}
