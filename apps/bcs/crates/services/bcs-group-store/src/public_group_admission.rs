//! Exact incremental `bot_policy` admission inside SQL Group commits.
//!
//! The Store assembles transaction steps; it cannot run a Rust callback inside
//! the database transaction. For each ≤[`POLICY_BATCH`] batch of newly admitted
//! Bot ids it therefore:
//!
//! 1. pre-reads the raw `rules_template` rows once with the T4 batch query and
//!    strictly parses them with the T1 policy parser;
//! 2. appends one transaction-safe recheck query containing the approved
//!    `(full id, ORIGINAL JSON text)` pairs joined with `OR` (or `AND 1=0` when
//!    nothing was approved);
//! 3. appends one must-consume `SELECT ? AS admitted` binding that references
//!    the row index implied by the ORIGINAL candidate count. A short row set
//!    (missing policy, denied policy, or rewritten JSON text) therefore fails
//!    the whole transaction with `references missing row {row} from step
//!    {step}`, rolling back every earlier batch.
//!
//! `with_transaction_stop_on_no_rows` is never used here: it would commit the
//! preceding writes. Denials are recognised by the exact message suffix and
//! followed by a single diagnostic pass over the same ids.

use std::collections::{BTreeMap, BTreeSet, HashMap};

use super::*;
use bcs_edge_permission_store::bot_policy_sql::{decode_facts, facts_statement, recheck_candidates};
use bcs_service_api::types::bot_policy::{blocking_ids, POLICY_BATCH};

/// True when `error` is the exact must-consume failure of one admission check.
///
/// Only `DbError::InvalidInput` participates. The full suffix is compared so
/// `row 1 from step 10` can never be mistaken for `row 10 from step 1`.
pub fn admission_denied(error: &DbError, checks: &[(usize, usize)]) -> bool {
    let DbError::InvalidInput(message) = error else {
        return false;
    };
    checks.iter().any(|(step, row)| {
        message.ends_with(&format!("references missing row {row} from step {step}"))
    })
}

fn normalized_ids(ids: &[String]) -> Vec<String> {
    ids.iter().cloned().collect::<BTreeSet<_>>().into_iter().collect()
}

fn policy_internal(error: impl std::fmt::Display) -> ServiceError {
    ServiceError::InternalError(format!("bot_policy admission: {error}"))
}

impl MySqlGroupStore {
    /// Append the admission rechecks for `ids` and return the `(step, row)`
    /// pairs whose must-consume bindings identify a denial.
    ///
    /// An empty list adds no steps at all. One pre-read, one recheck query and
    /// one binding are added per non-empty batch.
    pub async fn append_admission(
        &self,
        steps: &mut Vec<DbTransactionStep>,
        ids: &[String],
    ) -> ServiceResult<Vec<(usize, usize)>> {
        if !self.public_group_admission {
            return Ok(Vec::new());
        }
        let ids = normalized_ids(ids);
        let mut checks = Vec::new();
        for chunk in ids.chunks(POLICY_BATCH) {
            let rows = self
                .db
                .plugin()
                .query(facts_statement(self.flavor, &self.env, chunk))
                .await
                .map_err(|error| policy_internal(format!("pre-read failed: {error}")))?;
            let facts = decode_facts(&rows)?;
            if facts.len() != rows.len() {
                return Err(policy_internal("pre-read row count mismatch"));
            }
            let requested = chunk.iter().map(String::as_str).collect::<BTreeSet<_>>();
            let mut raw_by_id = HashMap::with_capacity(rows.len());
            for row in &rows {
                let id = row
                    .get_string("bot_uuid")
                    .map_err(policy_internal)?
                    .ok_or_else(|| policy_internal("pre-read row without bot_uuid"))?;
                let raw = row
                    .get_string("rules_template")
                    .map_err(policy_internal)?
                    .ok_or_else(|| policy_internal("pre-read row without rules_template"))?;
                if !requested.contains(id.as_str()) {
                    return Err(policy_internal("pre-read returned an unrequested Bot id"));
                }
                raw_by_id.insert(id, raw);
            }
            // Only granted rows become OR branches. The ORIGINAL JSON text is
            // bound byte-for-byte; it is never re-serialized.
            let approved = facts
                .iter()
                .filter(|fact| fact.granted)
                .map(|fact| {
                    raw_by_id
                        .get(&fact.id)
                        .cloned()
                        .map(|raw| (fact.id.clone(), raw))
                        .ok_or_else(|| policy_internal("granted fact without raw text"))
                })
                .collect::<ServiceResult<Vec<_>>>()?;

            let index = steps.len();
            steps.push(DbTransactionStep::Query(recheck_candidates(
                self.flavor,
                &self.env,
                chunk,
                &approved,
            )));
            // The ORIGINAL candidate count, not the approved count, fixes the
            // row that must exist. Any shortfall is the denial signal.
            let last = chunk.len() - 1;
            checks.push((index, last));
            steps.push(DbTransactionStep::Query(DbStatement::with_transaction_params(
                "SELECT ? AS admitted",
                vec![DbTransactionParam::query_result(index, last, "bot_uuid")],
            )));
        }
        Ok(checks)
    }

    /// One diagnostic pass over exactly the denied ids.
    async fn admission_blockers(&self, ids: &[String]) -> ServiceResult<Vec<String>> {
        let ids = normalized_ids(ids);
        let mut blocking = Vec::new();
        for chunk in ids.chunks(POLICY_BATCH) {
            let rows = self
                .db
                .plugin()
                .query(facts_statement(self.flavor, &self.env, chunk))
                .await
                .map_err(|error| policy_internal(format!("diagnosis read failed: {error}")))?;
            let facts = decode_facts(&rows)?;
            let mut denied = blocking_ids(chunk, &facts);
            if facts.len() < chunk.len() {
                // No Bot grants supplied: only live Humans can match. Do not
                // report those legacy members alongside a real denial.
                let humans = self.db.plugin()
                    .query(recheck_candidates(self.flavor, &self.env, &denied, &[]))
                    .await.map_err(policy_internal)?;
                for row in humans {
                    let id: String = db_get_column(&row, "bot_uuid").map_err(policy_internal)?;
                    denied.retain(|candidate| candidate != &id);
                }
            }
            blocking.extend(denied);
        }
        Ok(blocking)
    }

    /// Map a transaction denial to the public error contract.
    ///
    /// Insufficient eligibility yields [`ServiceError::ExistNonPublicBots`]. If
    /// every id passes now (the policy changed again, or only the text changed)
    /// this is an ordinary [`ServiceError::Conflict`]; it never fabricates a
    /// blocking list and never pretends the write succeeded. Corrupt data or a
    /// failed diagnosis read stays a service error.
    pub(crate) async fn admission_denial_error(&self, ids: &[String]) -> ServiceError {
        match self.admission_blockers(ids).await {
            Ok(blocking) => {
                if blocking.is_empty() {
                    ServiceError::Conflict(
                        "public Group admission changed concurrently; retry".into(),
                    )
                } else {
                    ServiceError::ExistNonPublicBots {
                        bots: blocking.into_iter().map(|bot| (bot, None)).collect(),
                    }
                }
            }
            Err(error) => error,
        }
    }

    /// Policy-enabled upsert: full admission on insert, incremental + CAS on an
    /// existing Group. Only called when `public_group_admission` is enabled.
    pub(crate) async fn upsert_admitted_sql(
        &self,
        group: Group,
        labels: Option<bcs_service_api::types::catalog_labels::CatalogLabels>,
        create_only: bool,
    ) -> ServiceResult<()> {
        validate_catalog_labels(&group, labels.as_ref())?;
        let group_id = group.id.clone();
        let env = self.env.clone();
        let current = self.load_group_from_mysql(&group_id).await?;
        let inserting = current.is_none() || create_only;

        let target_ids = group
            .participants
            .iter()
            .filter(|participant| participant.is_bot())
            .map(|participant| participant.bot_uuid.clone())
            .collect::<Vec<_>>();
        let ids = if inserting {
            // A direct INSERT cannot bypass admission: every target Bot is new.
            bcs_service_api::types::bot_policy::admission_ids(
                None,
                group.visibility == "public",
                &target_ids,
            )
        } else {
            let before = current.as_ref().expect("existing Group");
            let before_ids = before
                .participants
                .iter()
                .filter(|participant| participant.is_bot())
                .map(|participant| participant.bot_uuid.clone())
                .collect::<Vec<_>>();
            bcs_service_api::types::bot_policy::admission_ids(
                Some((before.visibility == "public", &before_ids)),
                group.visibility == "public",
                &target_ids,
            )
        };

        // Serialize every column exactly like the legacy upsert.
        let status_str = Self::status_to_str(&group.status);
        let routing_policy_json = group
            .routing_policy
            .as_ref()
            .and_then(|policy| serde_json::to_string(policy).ok());
        let opening_message_json = group
            .opening_message
            .as_ref()
            .map(serde_json::to_string)
            .transpose()
            .map_err(|error| {
                ServiceError::InternalError(format!("serialize opening_message: {error}"))
            })?;
        let group_kind_str = Self::group_kind_to_str(group.group_kind);
        let group_strategy_str = Self::group_strategy_to_str(group.group_strategy);
        let notify_mode_str = Self::human_mention_notify_mode_to_str(group.human_mention_notify_mode);
        let participants = group
            .participants
            .iter()
            .map(|participant| {
                Ok((
                    participant.bot_uuid.clone(),
                    Self::role_to_str(&participant.role),
                    Self::actor_kind_to_str(participant.actor_kind),
                    Self::mode_to_str(participant.effective_mode()),
                    serde_json::to_string(&participant.tags).map_err(|error| {
                        ServiceError::InternalError(format!("participant tags: {error}"))
                    })?,
                    Self::message_view_scope_to_str(participant.message_view_scope),
                ))
            })
            .collect::<ServiceResult<Vec<_>>>()?;

        let mut steps = Vec::new();
        let guard_step = if let Some(lock) = self.public_provider_lock(&group)? {
            steps.push(DbTransactionStep::Query(lock));
            steps.push(DbTransactionStep::Query(self.public_bot_lock(&group)));
            let assertion = steps.len();
            steps.push(DbTransactionStep::Query(
                self.public_scope_assertion(&group, None),
            ));
            Some(assertion)
        } else {
            None
        };

        if inserting {
            // Strict INSERT: a concurrent create collides instead of being
            // overwritten. The write step consumes the Provider guard FIRST.
            let insert_step = steps.len();
            let sql = format!(
                "INSERT INTO bcs_groups (group_id, label, status, driver_bot, originator, env, \
                 routing_policy_json, context, opening_message_json, group_kind, dm_pair_key, \
                 group_strategy, service_group_uuid, service_mode, version, record_status, \
                 visibility, human_mention_notify_mode, gmt_create, gmt_modified) \
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, {now}, {now})",
                now = self.flavor.now(),
            );
            let params = vec![
                DbTransactionParam::value(group_id.as_str()),
                DbTransactionParam::value(group.label.as_deref()),
                DbTransactionParam::value(status_str),
                DbTransactionParam::value(group.driver_bot.as_str()),
                DbTransactionParam::value(group.originator.as_deref()),
                DbTransactionParam::value(env.as_str()),
                DbTransactionParam::value(routing_policy_json.as_deref()),
                DbTransactionParam::value(group.context.as_deref()),
                DbTransactionParam::value(opening_message_json.as_deref()),
                DbTransactionParam::value(group_kind_str),
                DbTransactionParam::value(group.dm_pair_key.as_deref()),
                DbTransactionParam::value(group_strategy_str),
                DbTransactionParam::value(group.service_group_uuid.as_deref()),
                DbTransactionParam::value(group.service_mode.as_deref()),
                DbTransactionParam::value(group.version as i64),
                DbTransactionParam::value(group.record_status.as_str()),
                DbTransactionParam::value(group.visibility.as_str()),
                DbTransactionParam::value(notify_mode_str),
            ];
            steps.push(DbTransactionStep::Execute(DbStatement::with_transaction_params(
                sql, params,
            )));
            if let Some(guard) = guard_step {
                // Bind the saved real write index (never a guessed
                // `guard + 1`) so the Provider guard is consumed FIRST, before
                // any admission binding, preserving rejection priority.
                if let DbTransactionStep::Execute(statement) = &steps[insert_step] {
                    let mut bound = statement
                        .params()
                        .iter()
                        .cloned()
                        .map(DbTransactionParam::Value)
                        .collect::<Vec<_>>();
                    bound[0] = DbTransactionParam::query_result(guard, 0, "group_id");
                    steps[insert_step] = DbTransactionStep::Execute(
                        DbStatement::with_transaction_params(statement.sql(), bound),
                    );
                }
            }
            // Create the group-scope epoch row in the SAME unit of work as
            // the group INSERT (CR round 3, QR P0-2): the append plan takes
            // the shared epoch lock as `QueryRequired` (min one row), so a
            // group born through this production-default admission path
            // without an epoch row would fail its first group-level append
            // with `DbError::QueryRowsMissing`. Mirrors store_writes.rs and
            // store_dm.rs; the upsert is idempotent and only takes the
            // exclusive lock at creation time, never on the append path.
            steps.push(bcs_event_store::group_scope_epoch_upsert_step(
                env.as_str(),
                group_id.as_str(),
                self.flavor,
            ));
            // Admission runs after the write, so a Provider rejection keeps
            // priority, but still inside the same transaction.
            let checks = self.append_admission(&mut steps, &ids).await?;
            let group_id_param = DbTransactionParam::value(group_id.as_str());
            for (bot_uuid, role, actor_kind, mode, tags, scope) in &participants {
                steps.push(DbTransactionStep::Execute(DbStatement::with_transaction_params(
                    "INSERT INTO bcs_group_participants \
                     (group_id, bot_uuid, role, env, actor_kind, mode, tags_json, message_view_scope) \
                     VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    vec![
                        group_id_param.clone(),
                        DbTransactionParam::value(bot_uuid.as_str()),
                        DbTransactionParam::value(*role),
                        DbTransactionParam::value(env.as_str()),
                        DbTransactionParam::value(*actor_kind),
                        DbTransactionParam::value(*mode),
                        DbTransactionParam::value(tags.as_str()),
                        DbTransactionParam::value(*scope),
                    ],
                )));
            }
            steps.push(self.card_template_upsert_step(&group_id)?);
            if let Some(labels) = &labels {
                steps.push(self.catalog_labels_step(&group_id, labels)?);
            }
            self.run_admitted_upsert(
                group_id,
                steps,
                checks,
                ids,
                guard_step,
                None,
                true,
            )
            .await
        } else {
            let before = current.expect("existing Group");
            // Provider guard is consumed first, then the Group CAS lock.
            if let Some(guard) = guard_step {
                steps.push(DbTransactionStep::Query(
                    DbStatement::with_transaction_params(
                        "SELECT ? AS permitted",
                        vec![DbTransactionParam::query_result(guard, 0, "group_id")],
                    ),
                ));
            }
            let cas_step = steps.len();
            let locking = match self.flavor {
                DbSqlFlavor::Mysql => " FOR UPDATE",
                DbSqlFlavor::Sqlite => "",
            };
            steps.push(DbTransactionStep::Query(DbStatement::with_params(
                format!(
                    "SELECT group_id FROM bcs_groups WHERE env = ? AND group_id = ? AND version = ?{locking}"
                ),
                vec![
                    Value::from(env.as_str()),
                    Value::from(group_id.as_str()),
                    Value::from(before.version),
                ],
            )));
            // The CAS snapshot version must still hold when the transaction
            // starts; a zero-row query rolls the whole commit back as Conflict.
            steps.push(DbTransactionStep::Query(
                DbStatement::with_transaction_params(
                    "SELECT ? AS current",
                    vec![DbTransactionParam::query_result(cas_step, 0, "group_id")],
                ),
            ));
            let checks = self.append_admission(&mut steps, &ids).await?;

            let fields_changed = mutable_fields_changed(&before, &group);
            let participants_changed =
                participant_membership_changed(&before.participants, &group.participants);
            let group_id_param = DbTransactionParam::query_result(cas_step, 0, "group_id");

            if fields_changed || participants_changed {
                let sql = format!(
                    "UPDATE bcs_groups SET label = ?, status = ?, driver_bot = ?, originator = ?, \
                     routing_policy_json = ?, context = ?, opening_message_json = ?, \
                     version = version + 1, gmt_modified = {now}, record_status = ?, visibility = ?, \
                     human_mention_notify_mode = ? \
                     WHERE env = ? AND group_id = ? AND version = ?",
                    now = self.flavor.now(),
                );
                steps.push(DbTransactionStep::ExecuteChecked {
                    statement: DbStatement::with_transaction_params(
                        sql,
                        vec![
                            DbTransactionParam::value(group.label.as_deref()),
                            DbTransactionParam::value(status_str),
                            DbTransactionParam::value(group.driver_bot.as_str()),
                            DbTransactionParam::value(group.originator.as_deref()),
                            DbTransactionParam::value(routing_policy_json.as_deref()),
                            DbTransactionParam::value(group.context.as_deref()),
                            DbTransactionParam::value(opening_message_json.as_deref()),
                            DbTransactionParam::value(group.record_status.as_str()),
                            DbTransactionParam::value(group.visibility.as_str()),
                            DbTransactionParam::value(notify_mode_str),
                            DbTransactionParam::value(env.as_str()),
                            group_id_param.clone(),
                            DbTransactionParam::value(before.version),
                        ],
                    ),
                    expected_affected_rows: 1,
                });
            }
            if participants_changed {
                steps.push(DbTransactionStep::Execute(DbStatement::with_transaction_params(
                    "DELETE FROM bcs_group_participants WHERE group_id = ? AND env = ?",
                    vec![group_id_param.clone(), DbTransactionParam::value(env.as_str())],
                )));
                for (bot_uuid, role, actor_kind, mode, tags, scope) in &participants {
                    steps.push(DbTransactionStep::Execute(DbStatement::with_transaction_params(
                        "INSERT INTO bcs_group_participants \
                         (group_id, bot_uuid, role, env, actor_kind, mode, tags_json, message_view_scope) \
                         VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        vec![
                            group_id_param.clone(),
                            DbTransactionParam::value(bot_uuid.as_str()),
                            DbTransactionParam::value(*role),
                            DbTransactionParam::value(env.as_str()),
                            DbTransactionParam::value(*actor_kind),
                            DbTransactionParam::value(*mode),
                            DbTransactionParam::value(tags.as_str()),
                            DbTransactionParam::value(*scope),
                        ],
                    )));
                }
            }
            if fields_changed || participants_changed || labels.is_some() {
                steps.push(self.card_template_upsert_step(&group_id)?);
            }
            if let Some(labels) = &labels {
                steps.push(self.catalog_labels_step(&group_id, labels)?);
            }
            self.run_admitted_upsert(
                group_id,
                steps,
                checks,
                ids,
                guard_step,
                Some(cas_step),
                false,
            )
            .await
        }
    }

    #[allow(clippy::too_many_arguments)]
    async fn run_admitted_upsert(
        &self,
        group_id: String,
        steps: Vec<DbTransactionStep>,
        checks: Vec<(usize, usize)>,
        ids: Vec<String>,
        guard_step: Option<usize>,
        cas_step: Option<usize>,
        duplicate_is_conflict: bool,
    ) -> ServiceResult<()> {
        match self.db.plugin().transaction(steps).await {
            Ok(_) => {}
            Err(error) => {
                self.cache.write().await.remove(&group_id);
                if admission_denied(&error, &checks) {
                    return Err(self.admission_denial_error(&ids).await);
                }
                if provider_scope_guard::public_scope_denied(&error, guard_step) {
                    return Err(ServiceError::Forbidden(
                        "same_owner groups must remain private".into(),
                    ));
                }
                if let Some(cas_step) = cas_step
                    && transaction_row_is_missing_at(&error, cas_step)
                {
                    return Err(ServiceError::Conflict(format!(
                        "Group '{group_id}' changed concurrently"
                    )));
                }
                if duplicate_is_conflict && error.is_duplicate_key() {
                    return Err(ServiceError::Conflict("Group identity already exists".into()));
                }
                warn!(group_id = %group_id, error = %error, "admitted upsert transaction failed");
                return Err(ServiceError::InternalError(error.to_string()));
            }
        }
        // Never publish a cached candidate. A failure removed the entry above;
        // success invalidates so the next read observes authoritative state.
        self.cache.write().await.remove(&group_id);
        Ok(())
    }
}

fn routing_policy_text(group: &Group) -> String {
    serde_json::to_string(&group.routing_policy).unwrap_or_default()
}

/// Compare the mutable Group columns the policy-enabled update writes.
///
/// Immutable identity (`group_kind`, `dm_pair_key`, `group_strategy`,
/// `service_group_uuid`, `service_mode`) is preserved, matching the legacy
/// conflict update.
fn mutable_fields_changed(current: &Group, candidate: &Group) -> bool {
    current.label != candidate.label
        || current.status != candidate.status
        || current.driver_bot != candidate.driver_bot
        || current.originator != candidate.originator
        || routing_policy_text(current) != routing_policy_text(candidate)
        || current.context != candidate.context
        || current.opening_message != candidate.opening_message
        || current.record_status != candidate.record_status
        || current.visibility != candidate.visibility
        || current.human_mention_notify_mode != candidate.human_mention_notify_mode
}

fn participant_membership_changed(current: &[Participant], candidate: &[Participant]) -> bool {
    fn snapshot(
        participants: &[Participant],
    ) -> BTreeMap<String, (ParticipantRole, ActorKind, ParticipantMode, Vec<String>, MessageViewScope)>
    {
        participants
            .iter()
            .map(|participant| {
                (
                    participant.bot_uuid.clone(),
                    (
                        participant.role,
                        participant.actor_kind,
                        participant.effective_mode(),
                        participant.tags.clone(),
                        participant.message_view_scope,
                    ),
                )
            })
            .collect()
    }
    snapshot(current) != snapshot(candidate)
}
