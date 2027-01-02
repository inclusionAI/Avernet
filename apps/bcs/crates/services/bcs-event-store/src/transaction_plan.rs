//! Store-owned Event append transaction fragment.
//!
//! Persistent business repositories may prepend their mutation steps and then
//! append this fragment to the same `DbPlugin::transaction` call. The fragment
//! type intentionally lives in this implementation crate rather than the
//! application-facing Service API.

use bcs_db_api::{DbSqlFlavor, DbStatement, DbTransactionParam, DbTransactionStep, DbValue};
use bcs_service_api::port::repo::{AppendEventRecord, EventRepoError};
use bcs_service_api::types::{EventActor, EventActorType};

use crate::timestamp::{
    sql_with_timestamp_params, timestamp_value_from_ms, timestamp_value_from_rfc3339,
};

/// A composable set of Event append steps plus the result positions needed to
/// interpret the committed Event.
#[derive(Debug)]
pub struct EventAppendTransactionPlan {
    pub steps: Vec<DbTransactionStep>,
    pub sequence_query_step: usize,
    pub event_insert_step: usize,
    pub target_query_step: usize,
}

/// Event-store-owned half of Group provisioning finalization.
///
/// The Group repository prepends its locked availability transition, then
/// appends these steps to activate the pending inline subscriptions, snapshot
/// Events produced during the pending provisioning window, and write the
/// ordered creation Events in the same database transaction.
#[derive(Debug)]
pub struct GroupProvisioningEventTransactionPlan {
    pub steps: Vec<DbTransactionStep>,
}

/// Event-store-owned cleanup performed in the same transaction that deletes
/// a Group. It disables direct Group subscriptions and cancels work that has
/// not started, while leaving in-flight HTTP requests to finish normally.
#[derive(Debug)]
pub struct GroupDeletionEventTransactionPlan {
    pub steps: Vec<DbTransactionStep>,
}

impl GroupDeletionEventTransactionPlan {
    pub fn build(
        group_id: &str,
        env: &str,
        deleted_at_ms: u64,
        flavor: DbSqlFlavor,
    ) -> Result<Self, EventRepoError> {
        if group_id.is_empty() || env.is_empty() {
            return Err(EventRepoError::InvalidInput(
                "Group deletion group id and env must be non-empty".to_string(),
            ));
        }
        let deleted_at = timestamp_value_from_ms(flavor, deleted_at_ms)?;
        let audit_id_expression = match flavor {
            DbSqlFlavor::Mysql => "UUID()",
            DbSqlFlavor::Sqlite => "lower(hex(randomblob(16)))",
        };
        let mut steps = vec![
            DbTransactionStep::Execute(DbStatement::with_params(
                scope_epoch_insert_sql(flavor),
                vec![
                    DbValue::from(env),
                    DbValue::from("group"),
                    DbValue::from(group_id),
                ],
            )),
            DbTransactionStep::Query(DbStatement::with_params(
                scope_epoch_lock_sql(flavor),
                vec![
                    DbValue::from(env),
                    DbValue::from("group"),
                    DbValue::from(group_id),
                ],
            )),
        ];
        steps.push(DbTransactionStep::Execute(DbStatement::with_params(
            sql_with_timestamp_params(flavor, &format!(
                "INSERT INTO bcs_event_subscription_audits \
                 (audit_id, subscription_id, revision, action, actor_type, actor_id, reason, \
                  details_json, created_at, env) \
                 SELECT {audit_id_expression}, subscription_id, current_revision, 'disabled', \
                        'system', 'group-deletion', 'scope_deleted', NULL, \
                        __bcs_timestamp_ms__, env \
                 FROM bcs_event_subscriptions \
                 WHERE env = ? AND scope_type = 'group' AND scope_id = ? AND status = 'active'"
            )),
            vec![
                deleted_at.clone(),
                DbValue::from(env),
                DbValue::from(group_id),
            ],
        )));
        steps.push(DbTransactionStep::Execute(DbStatement::with_params(
            sql_with_timestamp_params(flavor, "UPDATE bcs_event_deliveries SET status = \
             'cancelled', cancelled_at = __bcs_timestamp_ms__, \
             next_attempt_at = NULL, lease_owner = NULL, lease_until = NULL \
             WHERE env = ? AND status IN ('pending', 'retry_wait') AND subscription_id IN (\
               SELECT subscription_id FROM bcs_event_subscriptions \
               WHERE env = ? AND scope_type = 'group' AND scope_id = ? AND status = 'active'\
             )"),
            vec![
                deleted_at.clone(),
                DbValue::from(env),
                DbValue::from(env),
                DbValue::from(group_id),
            ],
        )));
        steps.push(DbTransactionStep::Execute(DbStatement::with_params(
            sql_with_timestamp_params(flavor, "UPDATE bcs_event_fanout_targets SET status = \
             'cancelled', cancelled_at = __bcs_timestamp_ms__, \
             lease_owner = NULL, lease_until = NULL \
             WHERE env = ? AND status = 'pending' AND subscription_id IN (\
               SELECT subscription_id FROM bcs_event_subscriptions \
               WHERE env = ? AND scope_type = 'group' AND scope_id = ? AND status = 'active'\
             )"),
            vec![
                deleted_at.clone(),
                DbValue::from(env),
                DbValue::from(env),
                DbValue::from(group_id),
            ],
        )));
        steps.push(DbTransactionStep::Execute(DbStatement::with_params(
            "UPDATE bcs_events SET fanout_status = 'completed' WHERE env = ? \
             AND fanout_status = 'pending' AND NOT EXISTS (\
               SELECT 1 FROM bcs_event_fanout_targets target \
               WHERE target.env = bcs_events.env AND target.event_id = bcs_events.event_id \
                 AND target.status = 'pending'\
             )",
            vec![DbValue::from(env)],
        )));
        steps.push(DbTransactionStep::Execute(DbStatement::with_params(
            sql_with_timestamp_params(flavor, "UPDATE bcs_event_subscriptions SET status = \
             'disabled', updated_at = __bcs_timestamp_ms__ WHERE env = ? AND scope_type = 'group' \
             AND scope_id = ? AND status = 'active'"),
            vec![
                deleted_at,
                DbValue::from(env),
                DbValue::from(group_id),
            ],
        )));
        steps.push(DbTransactionStep::Execute(DbStatement::with_params(
            "UPDATE bcs_event_scope_epochs SET epoch = epoch + 1 \
             WHERE env = ? AND scope_type = 'group' AND scope_id = ?",
            vec![DbValue::from(env), DbValue::from(group_id)],
        )));
        Ok(Self { steps })
    }
}

impl GroupProvisioningEventTransactionPlan {
    #[allow(clippy::too_many_arguments)]
    pub fn build(
        group_id: &str,
        subscription_ids: &[String],
        actor: &EventActor,
        finalized_at_ms: u64,
        env: &str,
        events: &[AppendEventRecord],
        flavor: DbSqlFlavor,
        preceding_step_count: usize,
    ) -> Result<Self, EventRepoError> {
        if group_id.is_empty() || env.is_empty() {
            return Err(EventRepoError::InvalidInput(
                "Group provisioning group id and env must be non-empty".to_string(),
            ));
        }
        if events.iter().any(|event| {
            event.env != env || event.event.scope.group_id.as_deref() != Some(group_id)
        }) {
            return Err(EventRepoError::InvalidInput(
                "Group provisioning Events must use the finalized Group scope and environment"
                    .to_string(),
            ));
        }
        let finalized_at = timestamp_value_from_ms(flavor, finalized_at_ms)?;
        let mut steps = vec![
            DbTransactionStep::Execute(DbStatement::with_params(
                scope_epoch_insert_sql(flavor),
                vec![
                    DbValue::from(env),
                    DbValue::from("group"),
                    DbValue::from(group_id),
                ],
            )),
            DbTransactionStep::Query(DbStatement::with_params(
                scope_epoch_lock_sql(flavor),
                vec![
                    DbValue::from(env),
                    DbValue::from("group"),
                    DbValue::from(group_id),
                ],
            )),
        ];

        for subscription_id in subscription_ids {
            let query_step = preceding_step_count + steps.len();
            steps.push(DbTransactionStep::Query(DbStatement::with_params(
                pending_subscription_lock_sql(flavor),
                vec![
                    DbValue::from(env),
                    DbValue::from(subscription_id.as_str()),
                    DbValue::from(group_id),
                ],
            )));
            let subscription_binding =
                DbTransactionParam::query_result(query_step, 0, "subscription_id");
            steps.push(DbTransactionStep::Execute(
                DbStatement::with_transaction_params(
                    sql_with_timestamp_params(flavor, "UPDATE bcs_event_subscriptions SET \
                     status = 'active', updated_at = __bcs_timestamp_ms__ WHERE env = ? \
                     AND subscription_id = ? AND status = 'pending'"),
                    vec![
                        value(finalized_at.clone()),
                        value(env),
                        subscription_binding.clone(),
                    ],
                ),
            ));
            steps.push(DbTransactionStep::Execute(
                DbStatement::with_transaction_params(
                    sql_with_timestamp_params(flavor, "UPDATE bcs_event_subscription_revisions \
                     SET activated_at = __bcs_timestamp_ms__ WHERE env = ? \
                     AND subscription_id = ? AND revision = 1"),
                    vec![
                        value(finalized_at.clone()),
                        value(env),
                        subscription_binding.clone(),
                    ],
                ),
            ));
            steps.push(DbTransactionStep::Execute(
                DbStatement::with_transaction_params(
                    sql_with_timestamp_params(flavor, "INSERT INTO bcs_event_subscription_audits \
                     (audit_id, subscription_id, revision, action, actor_type, actor_id, reason, \
                      details_json, created_at, env) \
                     VALUES (?, ?, 1, 'provisioning_activated', ?, ?, \
                             'group_provisioning_finalized', NULL, __bcs_timestamp_ms__, ?)"),
                    vec![
                        value(uuid::Uuid::new_v4().to_string()),
                        subscription_binding.clone(),
                        value(event_actor_type_name(actor.actor_type)),
                        value(actor.id.as_str()),
                        value(finalized_at.clone()),
                        value(env),
                    ],
                ),
            ));
            steps.push(DbTransactionStep::Execute(
                DbStatement::with_transaction_params(
                    provisioning_target_backfill_sql(flavor),
                    vec![
                        value(env),
                        subscription_binding.clone(),
                        value(group_id),
                    ],
                ),
            ));
            steps.push(DbTransactionStep::Execute(
                DbStatement::with_transaction_params(
                    provisioning_causal_target_backfill_sql(flavor),
                    vec![
                        value(env),
                        subscription_binding.clone(),
                        value(group_id),
                    ],
                ),
            ));
            steps.push(DbTransactionStep::Execute(
                DbStatement::with_transaction_params(
                    provisioning_causal_dependency_sql(flavor),
                    vec![
                        value(env),
                        subscription_binding.clone(),
                        value(group_id),
                    ],
                ),
            ));
            steps.push(DbTransactionStep::Execute(
                DbStatement::with_transaction_params(
                    "UPDATE bcs_events SET fanout_status = 'pending' WHERE env = ? \
                     AND EXISTS (SELECT 1 FROM bcs_event_fanout_targets target \
                       WHERE target.env = bcs_events.env AND target.event_id = bcs_events.event_id \
                         AND target.subscription_id = ? AND target.status = 'pending')",
                    vec![value(env), subscription_binding],
                ),
            ));
        }
        if !subscription_ids.is_empty() {
            steps.push(DbTransactionStep::Execute(DbStatement::with_params(
                "UPDATE bcs_event_scope_epochs SET epoch = epoch + 1 \
                 WHERE env = ? AND scope_type = 'group' AND scope_id = ?",
                vec![DbValue::from(env), DbValue::from(group_id)],
            )));
        }
        for event in events {
            let plan = EventAppendTransactionPlan::build(
                event,
                flavor,
                preceding_step_count + steps.len(),
            )?;
            steps.extend(plan.steps);
        }
        Ok(Self { steps })
    }
}

fn pending_subscription_lock_sql(flavor: DbSqlFlavor) -> &'static str {
    match flavor {
        DbSqlFlavor::Mysql => {
            "SELECT subscription_id FROM bcs_event_subscriptions \
             WHERE env = ? AND subscription_id = ? AND scope_type = 'group' \
               AND scope_id = ? AND status = 'pending' FOR UPDATE"
        }
        DbSqlFlavor::Sqlite => {
            "SELECT subscription_id FROM bcs_event_subscriptions \
             WHERE env = ? AND subscription_id = ? AND scope_type = 'group' \
               AND scope_id = ? AND status = 'pending'"
        }
    }
}

fn provisioning_target_backfill_sql(flavor: DbSqlFlavor) -> &'static str {
    match flavor {
        DbSqlFlavor::Mysql => {
            "INSERT IGNORE INTO bcs_event_fanout_targets (target_id, event_id, subscription_id, \
             subscription_revision, purpose, replay_request_id, replay_of_delivery_id, \
             depends_on_target_id, status, lease_owner, lease_until, created_at, materialized_at, \
             cancelled_at, env) SELECT UUID(), event.event_id, subscription.subscription_id, \
             subscription.current_revision, 'normal', '', NULL, NULL, 'pending', NULL, NULL, \
             event.recorded_at, NULL, NULL, event.env FROM bcs_event_subscriptions subscription \
             JOIN bcs_event_subscription_revisions revision \
               ON revision.env = subscription.env \
              AND revision.subscription_id = subscription.subscription_id \
              AND revision.revision = subscription.current_revision \
             JOIN bcs_events event ON event.env = subscription.env \
              AND event.group_id = subscription.scope_id \
             WHERE subscription.env = ? AND subscription.subscription_id = ? \
               AND subscription.status = 'active' AND subscription.scope_type = 'group' \
               AND event.group_id = ? AND event.recorded_at >= subscription.created_at \
               AND event.recorded_at <= revision.activated_at \
               AND event.retention_until > revision.activated_at \
               AND (JSON_CONTAINS(revision.event_filters_json, JSON_QUOTE(event.event_type), '$') \
                    OR EXISTS (SELECT 1 FROM JSON_TABLE(revision.event_filters_json, '$[*]' \
                       COLUMNS(filter_value VARCHAR(128) PATH '$')) filters \
                       WHERE RIGHT(filters.filter_value, 2) = '.*' \
                         AND BINARY event.event_type LIKE CONCAT(LEFT(BINARY filters.filter_value, \
                             CHAR_LENGTH(filters.filter_value) - 1), '%'))) \
               AND NOT EXISTS (SELECT 1 FROM bcs_event_fanout_targets existing \
                 WHERE existing.env = event.env AND existing.event_id = event.event_id \
                   AND existing.subscription_id = subscription.subscription_id \
                   AND existing.subscription_revision = subscription.current_revision \
                   AND existing.purpose = 'normal') \
             ORDER BY event.recorded_at, event.stream_key, event.sequence, event.event_id"
        }
        DbSqlFlavor::Sqlite => {
            "INSERT OR IGNORE INTO bcs_event_fanout_targets (target_id, event_id, subscription_id, \
             subscription_revision, purpose, replay_request_id, replay_of_delivery_id, \
             depends_on_target_id, status, lease_owner, lease_until, created_at, materialized_at, \
             cancelled_at, env) SELECT lower(hex(randomblob(16))), event.event_id, \
             subscription.subscription_id, subscription.current_revision, 'normal', '', NULL, \
             NULL, 'pending', NULL, NULL, event.recorded_at, NULL, NULL, event.env \
             FROM bcs_event_subscriptions subscription JOIN bcs_event_subscription_revisions revision \
               ON revision.env = subscription.env \
              AND revision.subscription_id = subscription.subscription_id \
              AND revision.revision = subscription.current_revision \
             JOIN bcs_events event ON event.env = subscription.env \
              AND event.group_id = subscription.scope_id \
             WHERE subscription.env = ? AND subscription.subscription_id = ? \
               AND subscription.status = 'active' AND subscription.scope_type = 'group' \
               AND event.group_id = ? AND event.recorded_at >= subscription.created_at \
               AND event.recorded_at <= revision.activated_at \
               AND event.retention_until > revision.activated_at \
               AND EXISTS (SELECT 1 FROM json_each(revision.event_filters_json) filters \
                 WHERE filters.value = event.event_type OR (substr(filters.value, -2) = '.*' \
                   AND event.event_type LIKE substr(filters.value, 1, length(filters.value) - 1) || '%')) \
               AND NOT EXISTS (SELECT 1 FROM bcs_event_fanout_targets existing \
                 WHERE existing.env = event.env AND existing.event_id = event.event_id \
                   AND existing.subscription_id = subscription.subscription_id \
                   AND existing.subscription_revision = subscription.current_revision \
                   AND existing.purpose = 'normal') \
             ORDER BY event.recorded_at, event.stream_key, event.sequence, event.event_id"
        }
    }
}

fn provisioning_causal_target_backfill_sql(flavor: DbSqlFlavor) -> &'static str {
    match flavor {
        DbSqlFlavor::Mysql => {
            "INSERT IGNORE INTO bcs_event_fanout_targets (target_id, event_id, subscription_id, \
             subscription_revision, purpose, replay_request_id, replay_of_delivery_id, \
             depends_on_target_id, status, lease_owner, lease_until, created_at, materialized_at, \
             cancelled_at, env) SELECT UUID(), cause.event_id, effect.subscription_id, \
             effect.subscription_revision, 'causal_prerequisite', '', NULL, NULL, 'pending', \
             NULL, NULL, effect.created_at, NULL, NULL, effect.env \
             FROM bcs_event_fanout_targets effect \
             JOIN bcs_events effect_event ON effect_event.env = effect.env \
              AND effect_event.event_id = effect.event_id \
             JOIN bcs_event_subscriptions subscription ON subscription.env = effect.env \
              AND subscription.subscription_id = effect.subscription_id \
             JOIN bcs_event_subscription_revisions revision ON revision.env = effect.env \
              AND revision.subscription_id = effect.subscription_id \
              AND revision.revision = effect.subscription_revision \
             JOIN bcs_events cause ON cause.env = effect.env \
              AND cause.event_id = effect_event.causation_event_id \
             WHERE effect.env = ? AND effect.subscription_id = ? \
               AND effect_event.group_id = ? AND effect.purpose = 'normal' \
               AND effect.status <> 'cancelled' AND subscription.status = 'active' \
               AND subscription.current_revision = effect.subscription_revision \
               AND effect_event.recorded_at >= subscription.created_at \
               AND effect_event.recorded_at <= revision.activated_at \
               AND (JSON_CONTAINS(revision.event_filters_json, JSON_QUOTE(cause.event_type), '$') \
                    OR EXISTS (SELECT 1 FROM JSON_TABLE(revision.event_filters_json, '$[*]' \
                       COLUMNS(filter_value VARCHAR(128) PATH '$')) filters \
                       WHERE RIGHT(filters.filter_value, 2) = '.*' \
                         AND BINARY cause.event_type LIKE CONCAT(LEFT(BINARY filters.filter_value, \
                             CHAR_LENGTH(filters.filter_value) - 1), '%'))) \
               AND NOT EXISTS (SELECT 1 FROM bcs_event_fanout_targets existing \
                 WHERE existing.env = effect.env AND existing.event_id = cause.event_id \
                   AND existing.subscription_id = effect.subscription_id \
                   AND existing.subscription_revision = effect.subscription_revision \
                   AND existing.purpose IN ('normal', 'causal_prerequisite') \
                   AND existing.status <> 'cancelled')"
        }
        DbSqlFlavor::Sqlite => {
            "INSERT OR IGNORE INTO bcs_event_fanout_targets (target_id, event_id, subscription_id, \
             subscription_revision, purpose, replay_request_id, replay_of_delivery_id, \
             depends_on_target_id, status, lease_owner, lease_until, created_at, materialized_at, \
             cancelled_at, env) SELECT lower(hex(randomblob(16))), cause.event_id, \
             effect.subscription_id, effect.subscription_revision, 'causal_prerequisite', '', \
             NULL, NULL, 'pending', NULL, NULL, effect.created_at, NULL, NULL, effect.env \
             FROM bcs_event_fanout_targets effect \
             JOIN bcs_events effect_event ON effect_event.env = effect.env \
              AND effect_event.event_id = effect.event_id \
             JOIN bcs_event_subscriptions subscription ON subscription.env = effect.env \
              AND subscription.subscription_id = effect.subscription_id \
             JOIN bcs_event_subscription_revisions revision ON revision.env = effect.env \
              AND revision.subscription_id = effect.subscription_id \
              AND revision.revision = effect.subscription_revision \
             JOIN bcs_events cause ON cause.env = effect.env \
              AND cause.event_id = effect_event.causation_event_id \
             WHERE effect.env = ? AND effect.subscription_id = ? \
               AND effect_event.group_id = ? AND effect.purpose = 'normal' \
               AND effect.status <> 'cancelled' AND subscription.status = 'active' \
               AND subscription.current_revision = effect.subscription_revision \
               AND effect_event.recorded_at >= subscription.created_at \
               AND effect_event.recorded_at <= revision.activated_at \
               AND EXISTS (SELECT 1 FROM json_each(revision.event_filters_json) filters \
                 WHERE filters.value = cause.event_type OR (substr(filters.value, -2) = '.*' \
                   AND cause.event_type LIKE substr(filters.value, 1, length(filters.value) - 1) || '%')) \
               AND NOT EXISTS (SELECT 1 FROM bcs_event_fanout_targets existing \
                 WHERE existing.env = effect.env AND existing.event_id = cause.event_id \
                   AND existing.subscription_id = effect.subscription_id \
                   AND existing.subscription_revision = effect.subscription_revision \
                   AND existing.purpose IN ('normal', 'causal_prerequisite') \
                   AND existing.status <> 'cancelled')"
        }
    }
}

fn provisioning_causal_dependency_sql(flavor: DbSqlFlavor) -> &'static str {
    match flavor {
        DbSqlFlavor::Mysql => {
            "UPDATE bcs_event_fanout_targets effect \
             JOIN bcs_events effect_event ON effect_event.env = effect.env \
              AND effect_event.event_id = effect.event_id \
             JOIN bcs_event_fanout_targets cause ON cause.env = effect.env \
              AND cause.event_id = effect_event.causation_event_id \
              AND cause.subscription_id = effect.subscription_id \
              AND cause.subscription_revision = effect.subscription_revision \
              AND cause.purpose IN ('normal', 'causal_prerequisite') \
              AND cause.status <> 'cancelled' \
             SET effect.depends_on_target_id = cause.target_id \
             WHERE effect.env = ? AND effect.subscription_id = ? \
               AND effect_event.group_id = ? AND effect.purpose = 'normal' \
               AND effect.depends_on_target_id IS NULL"
        }
        DbSqlFlavor::Sqlite => {
            "UPDATE bcs_event_fanout_targets AS effect SET depends_on_target_id = (\
               SELECT cause.target_id FROM bcs_events effect_event \
               JOIN bcs_event_fanout_targets cause ON cause.env = effect.env \
                AND cause.event_id = effect_event.causation_event_id \
                AND cause.subscription_id = effect.subscription_id \
                AND cause.subscription_revision = effect.subscription_revision \
                AND cause.purpose IN ('normal', 'causal_prerequisite') \
                AND cause.status <> 'cancelled' \
               WHERE effect_event.env = effect.env AND effect_event.event_id = effect.event_id \
               ORDER BY CASE cause.purpose WHEN 'normal' THEN 0 ELSE 1 END \
               LIMIT 1) \
             WHERE effect.env = ? AND effect.subscription_id = ? AND effect.purpose = 'normal' \
               AND effect.depends_on_target_id IS NULL \
               AND EXISTS (SELECT 1 FROM bcs_events effect_event \
                 JOIN bcs_event_fanout_targets cause ON cause.env = effect.env \
                  AND cause.event_id = effect_event.causation_event_id \
                  AND cause.subscription_id = effect.subscription_id \
                  AND cause.subscription_revision = effect.subscription_revision \
                 AND cause.purpose IN ('normal', 'causal_prerequisite') \
                 AND cause.status <> 'cancelled' \
                 WHERE effect_event.env = effect.env AND effect_event.event_id = effect.event_id \
                   AND effect_event.group_id = ?)"
        }
    }
}

fn event_actor_type_name(actor_type: EventActorType) -> &'static str {
    match actor_type {
        EventActorType::Human => "human",
        EventActorType::Bot => "bot",
        EventActorType::App => "app",
        EventActorType::System => "system",
    }
}

impl EventAppendTransactionPlan {
    pub fn build(
        command: &AppendEventRecord,
        flavor: DbSqlFlavor,
        preceding_step_count: usize,
    ) -> Result<Self, EventRepoError> {
        if command.event.causation_event_id.as_deref() == Some(command.event.event_id.as_str()) {
            return Err(EventRepoError::CausationViolation(
                "event cannot cause itself".to_string(),
            ));
        }
        let occurred_at = timestamp_value_from_rfc3339(flavor, &command.event.occurred_at)?;
        let recorded_at = timestamp_value_from_rfc3339(flavor, &command.recorded_at)?;
        let retention_until = timestamp_value_from_ms(flavor, command.retention_until_ms)?;
        let actor_json = command
            .event
            .actor
            .as_ref()
            .map(serde_json::to_string)
            .transpose()
            .map_err(|error| EventRepoError::InvalidInput(format!("serialize actor: {error}")))?;
        let data_json = serde_json::to_string(&command.event.data).map_err(|error| {
            EventRepoError::InvalidInput(format!("serialize Event data: {error}"))
        })?;

        let mut steps = scope_epoch_shared_lock_steps(command, flavor);
        let causation_param = if let Some(cause_id) = command.event.causation_event_id.as_ref() {
            let cause_query_step = preceding_step_count + steps.len();
            steps.push(DbTransactionStep::Query(DbStatement::with_params(
                "SELECT event_id FROM bcs_events WHERE env = ? AND event_id = ?",
                vec![
                    DbValue::from(command.env.as_str()),
                    DbValue::from(cause_id.as_str()),
                ],
            )));
            DbTransactionParam::query_result(cause_query_step, 0, "event_id")
        } else {
            value(DbValue::Null)
        };
        steps.push(DbTransactionStep::Execute(DbStatement::with_params(
            stream_insert_sql(flavor),
            vec![
                DbValue::from(command.env.as_str()),
                DbValue::from(command.event.stream_key.as_str()),
            ],
        )));
        steps.push(DbTransactionStep::Execute(DbStatement::with_params(
            "UPDATE bcs_event_streams SET last_sequence = last_sequence + 1, \
             updated_at = CURRENT_TIMESTAMP WHERE env = ? AND stream_key = ?",
            vec![
                DbValue::from(command.env.as_str()),
                DbValue::from(command.event.stream_key.as_str()),
            ],
        )));
        let sequence_query_step = preceding_step_count + steps.len();
        steps.push(DbTransactionStep::Query(DbStatement::with_params(
            stream_sequence_sql(flavor),
            vec![
                DbValue::from(command.env.as_str()),
                DbValue::from(command.event.stream_key.as_str()),
            ],
        )));

        let event_insert_step = preceding_step_count + steps.len();
        steps.push(DbTransactionStep::Execute(
            DbStatement::with_transaction_params(
                sql_with_timestamp_params(flavor, "INSERT INTO bcs_events \
                 (event_id, event_type, schema_version, producer, \
                 producer_key, subject_type, subject_id, group_id, \
                 session_id, task_id, run_id, stream_key, sequence, actor_json, correlation_id, \
                 causation_event_id, trace_id, data_json, occurred_at, recorded_at, fanout_status, \
                 retention_until, env) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, \
                 ?, ?, __bcs_timestamp_ms__, __bcs_timestamp_ms__, ?, \
                 __bcs_timestamp_ms__, ?)"),
                vec![
                    value(command.event.event_id.as_str()),
                    value(command.event.event_type.as_str()),
                    value(command.event.schema_version.as_str()),
                    value(command.event.producer.as_str()),
                    value(command.event.producer_key.as_str()),
                    value(command.event.subject.subject_type.as_str()),
                    value(command.event.subject.id.as_str()),
                    optional_value(command.event.scope.group_id.as_deref()),
                    optional_value(command.event.scope.session_id.as_deref()),
                    optional_value(command.event.scope.task_id.as_deref()),
                    optional_value(command.event.scope.run_id.as_deref()),
                    value(command.event.stream_key.as_str()),
                    DbTransactionParam::query_result(sequence_query_step, 0, "sequence"),
                    optional_owned_value(actor_json),
                    optional_value(command.event.correlation_id.as_deref()),
                    causation_param,
                    optional_value(command.event.trace_id.as_deref()),
                    value(data_json),
                    value(occurred_at),
                    value(recorded_at.clone()),
                    value("pending"),
                    value(retention_until),
                    value(command.env.as_str()),
                ],
            ),
        ));

        steps.push(DbTransactionStep::Execute(DbStatement::with_params(
            target_snapshot_sql(flavor),
            target_snapshot_params(command, &recorded_at),
        )));
        if let Some(cause_event_id) = command.event.causation_event_id.as_deref() {
            steps.push(DbTransactionStep::Execute(DbStatement::with_params(
                causal_target_snapshot_sql(flavor),
                vec![
                    recorded_at.clone(),
                    DbValue::from(cause_event_id),
                    DbValue::from(command.env.as_str()),
                    DbValue::from(command.event.event_id.as_str()),
                ],
            )));
            steps.push(DbTransactionStep::Execute(DbStatement::with_params(
                causal_dependency_update_sql(flavor),
                vec![
                    DbValue::from(cause_event_id),
                    DbValue::from(command.env.as_str()),
                    DbValue::from(command.event.event_id.as_str()),
                ],
            )));
            steps.push(DbTransactionStep::Execute(DbStatement::with_params(
                "UPDATE bcs_events SET fanout_status = 'pending' WHERE env = ? AND event_id = ? \
                 AND EXISTS (SELECT 1 FROM bcs_event_fanout_targets \
                   WHERE env = ? AND event_id = ? AND purpose = 'causal_prerequisite' \
                     AND status = 'pending')",
                vec![
                    DbValue::from(command.env.as_str()),
                    DbValue::from(cause_event_id),
                    DbValue::from(command.env.as_str()),
                    DbValue::from(cause_event_id),
                ],
            )));
        }
        steps.push(DbTransactionStep::Execute(DbStatement::with_params(
            "UPDATE bcs_events SET fanout_status = 'completed' \
             WHERE env = ? AND event_id = ? AND NOT EXISTS (\
               SELECT 1 FROM bcs_event_fanout_targets \
               WHERE env = ? AND event_id = ?\
             )",
            vec![
                DbValue::from(command.env.as_str()),
                DbValue::from(command.event.event_id.as_str()),
                DbValue::from(command.env.as_str()),
                DbValue::from(command.event.event_id.as_str()),
            ],
        )));
        let target_query_step = preceding_step_count + steps.len();
        steps.push(DbTransactionStep::Query(DbStatement::with_params(
            "SELECT target_id FROM bcs_event_fanout_targets \
             WHERE env = ? AND event_id = ? ORDER BY target_id",
            vec![
                DbValue::from(command.env.as_str()),
                DbValue::from(command.event.event_id.as_str()),
            ],
        )));

        Ok(Self {
            steps,
            sequence_query_step,
            event_insert_step,
            target_query_step,
        })
    }
}

// CR fix (1205 rework, info): only the exclusive-lock mutation plans run in
// production appends; this helper exists for the plan-shape unit tests below
// (its historical production caller was removed alongside the prelocking
// upsert), so scope it to the test build to stop shipping dead code.
#[cfg(test)]
fn scope_epoch_lock_steps(
    command: &AppendEventRecord,
    flavor: DbSqlFlavor,
) -> Vec<DbTransactionStep> {
    let mut steps = Vec::new();
    if let Some(scope_id) = command.event.scope.group_id.as_deref() {
        steps.push(DbTransactionStep::Execute(DbStatement::with_params(
            scope_epoch_insert_sql(flavor),
            vec![
                DbValue::from(command.env.as_str()),
                DbValue::from("group"),
                DbValue::from(scope_id),
            ],
        )));
        steps.push(DbTransactionStep::Query(DbStatement::with_params(
            scope_epoch_lock_sql(flavor),
            vec![
                DbValue::from(command.env.as_str()),
                DbValue::from("group"),
                DbValue::from(scope_id),
            ],
        )));
    }
    steps
}

/// Event append's scope lock, kept separate from the mutation lock above.
///
/// The subscription webhook design (§19.2) linearizes Subscription and Group
/// mutations against Event appends through the scope epoch row: mutations
/// take the exclusive lock, while every Event append in the scope chain only
/// needs a *shared* lock held to the end of its transaction. Appends must
/// not run the `INSERT ... ON DUPLICATE KEY UPDATE epoch = epoch` upsert here:
/// the row is created in the group creation Unit of Work (§18.3, covering the
/// plain/DM store paths) and backfilled idempotently for existing groups by
/// the dedicated migration; on MySQL-compatible backends the no-op upsert
/// grabs an exclusive row lock on the very first step, serializing all
/// concurrent appends for the same group for the whole transaction and
/// surfacing as `Lock wait timeout exceeded` (HY000 1205) under bursts.
///
/// CR fix (1205 rework, blocker): the shared lock read is `QueryRequired`,
/// not a plain `Query`. A zero-row read used to silently skip the lock —
/// dropping the append/mutation linearization for any group without an
/// epoch row and self-skipping the shared lock under RC — so a missing row
/// now fails closed with `DbError::QueryRowsMissing` and the whole
/// transaction rolls back before commit.
fn scope_epoch_shared_lock_steps(
    command: &AppendEventRecord,
    flavor: DbSqlFlavor,
) -> Vec<DbTransactionStep> {
    let mut steps = Vec::new();
    if let Some(scope_id) = command.event.scope.group_id.as_deref() {
        steps.push(DbTransactionStep::QueryRequired {
            statement: DbStatement::with_params(
                scope_epoch_shared_lock_sql(flavor),
                vec![
                    DbValue::from(command.env.as_str()),
                    DbValue::from("group"),
                    DbValue::from(scope_id),
                ],
            ),
            min_rows: 1,
        });
    }
    steps
}

fn scope_epoch_shared_lock_sql(flavor: DbSqlFlavor) -> &'static str {
    match flavor {
        DbSqlFlavor::Mysql => {
            "SELECT epoch FROM bcs_event_scope_epochs \
             WHERE env = ? AND scope_type = ? AND scope_id = ? LOCK IN SHARE MODE"
        }
        DbSqlFlavor::Sqlite => {
            "SELECT epoch FROM bcs_event_scope_epochs \
             WHERE env = ? AND scope_type = ? AND scope_id = ?"
        }
    }
}

fn scope_epoch_insert_sql(flavor: DbSqlFlavor) -> &'static str {
    match flavor {
        DbSqlFlavor::Mysql => {
            "INSERT INTO bcs_event_scope_epochs (env, scope_type, scope_id, epoch) \
             VALUES (?, ?, ?, 0) ON DUPLICATE KEY UPDATE epoch = epoch"
        }
        DbSqlFlavor::Sqlite => {
            "INSERT INTO bcs_event_scope_epochs (env, scope_type, scope_id, epoch) \
             VALUES (?, ?, ?, 0) ON CONFLICT(env, scope_type, scope_id) DO NOTHING"
        }
    }
}

/// Insert-only (non-locking-on-duplicate) scope-epoch creation SQL for the
/// group-store create/update units of work. Unlike [`scope_epoch_insert_sql`]
/// (used by the subscription/group-change/delete mutations, which take the
/// epoch row's exclusive `FOR UPDATE` lock as their linearization point), this
/// variant deliberately avoids the exclusive lock on an existing row.
///
/// `INSERT IGNORE` (MySQL) / `ON CONFLICT DO NOTHING` (SQLite) inserts the row
/// only at creation — the exclusive lock is held only while the row is actually
/// being inserted (the creation-time linearization point). When the row
/// already exists (a group UPDATE, or a legacy backfilled row), it acquires at
/// most a shared lock and modifies nothing, so a later group update does NOT
/// serialize against a concurrent append's shared lock (`SELECT ... LOCK IN
/// SHARE MODE`) on the same row and does not re-introduce the 1205 lock-wait
/// the append shared-lock change removed. The step stays idempotent: a
/// duplicate key (including a backfilled legacy row) is silently ignored and
/// the existing epoch is preserved.
fn scope_epoch_insert_ignore_sql(flavor: DbSqlFlavor) -> &'static str {
    match flavor {
        DbSqlFlavor::Mysql => {
            "INSERT IGNORE INTO bcs_event_scope_epochs (env, scope_type, scope_id, epoch) \
             VALUES (?, ?, ?, 0)"
        }
        DbSqlFlavor::Sqlite => {
            "INSERT INTO bcs_event_scope_epochs (env, scope_type, scope_id, epoch) \
             VALUES (?, ?, ?, 0) ON CONFLICT(env, scope_type, scope_id) DO NOTHING"
        }
    }
}

/// Idempotent group-scope epoch row creation, exported for the group-store
/// creation and update units of work (CR fix, 1205 rework blocker).
///
/// G1 closure: every group creation entry point must create the epoch row
/// in the SAME transaction as the group row itself (§18.3), so the append
/// shared lock (`QueryRequired`, min one row) can never hit a missing row
/// for groups born after this change. Existing groups are backfilled by the
/// dedicated migration; this step keeps the invariant true for new ones.
/// Unlike the append plan, this step is the group-store create/update row
/// creation: on MySQL `INSERT IGNORE` takes an exclusive lock only while the
/// row is actually being inserted (the intended creation-time linearization),
/// and acquires at most a shared lock when the row already exists, so a group
/// UPDATE never takes an exclusive epoch-row lock that would serialize against
/// a concurrent append's shared lock on the same row (and re-introduce 1205); it
/// is NOT a per-append serialization. Mutation plans use the exclusive
/// [`scope_epoch_insert_sql`] form; see [`scope_epoch_insert_ignore_sql`].
pub fn group_scope_epoch_upsert_step(
    env: &str,
    group_id: &str,
    flavor: DbSqlFlavor,
) -> DbTransactionStep {
    DbTransactionStep::Execute(DbStatement::with_params(
        scope_epoch_insert_ignore_sql(flavor),
        vec![
            DbValue::from(env),
            DbValue::from("group"),
            DbValue::from(group_id),
        ],
    ))
}

/// Guarded group-scope epoch row creation for the DM creation path.
///
/// Unlike `group_scope_epoch_upsert_step`, this only inserts the epoch row
/// when the caller's candidate `group_id` actually became the canonical DM
/// group row in the SAME transaction (it SELECTs from `bcs_groups` guarded
/// by `group_id`, `env` and `dm_pair_key`, mirroring the participant-insert
/// guard). A pair-key race loser — whose candidate `group_id` never wins the
/// unique index — therefore writes no epoch row at all, instead of leaving
/// an orphan `bcs_event_scope_epochs` row for a nonexistent group. The
/// winner sees its own just-inserted group row within the transaction and
/// inserts exactly one epoch row.
///
/// CR fix (1205 rework, P3 alignment): like the group-store create/update
/// step ([`group_scope_epoch_upsert_step`]), this is insert-only on both
/// backends — `INSERT IGNORE` (MySQL) / `ON CONFLICT DO NOTHING` (SQLite).
/// The earlier MySQL `... ON DUPLICATE KEY UPDATE epoch = epoch` form was a
/// no-op write that still upgrades to an exclusive (X) lock on an *existing*
/// epoch row; the DM creation unit of work does not route through the bounded
/// lock-wait retry, so that X lock could wait out — and re-introduce the HY000
/// 1205 against — a concurrent append's shared lock (`LOCK IN SHARE MODE`)
/// on the same scope epoch row. The insert-only form holds an exclusive lock
/// only while the row is actually being inserted (the creation-time
/// linearization point) and acquires at most a shared lock when the row
/// already exists (a legacy/backfilled row, or a DM recreated under the same
/// pair key), which is compatible with a concurrent append and preserves the
/// existing epoch. The `bcs_groups` race guard is unchanged: a loser whose
/// candidate row was never inserted still selects zero rows and writes
/// nothing, so no orphan epoch row is left for a nonexistent group.
pub fn group_scope_epoch_upsert_dm_creation_step(
    env: &str,
    group_id: &str,
    dm_pair_key: &str,
    flavor: DbSqlFlavor,
) -> DbTransactionStep {
    DbTransactionStep::Execute(DbStatement::with_params(
        scope_epoch_insert_dm_creation_sql(flavor),
        vec![
            DbValue::from(group_id),
            DbValue::from(env),
            DbValue::from(dm_pair_key),
        ],
    ))
}

fn scope_epoch_insert_dm_creation_sql(flavor: DbSqlFlavor) -> &'static str {
    match flavor {
        DbSqlFlavor::Mysql => {
            "INSERT IGNORE INTO bcs_event_scope_epochs (env, scope_type, scope_id, epoch) \
             SELECT env, 'group', group_id, 0 FROM bcs_groups \
             WHERE group_id = ? AND env = ? AND dm_pair_key = ?"
        }
        DbSqlFlavor::Sqlite => {
            "INSERT INTO bcs_event_scope_epochs (env, scope_type, scope_id, epoch) \
             SELECT env, 'group', group_id, 0 FROM bcs_groups \
             WHERE group_id = ? AND env = ? AND dm_pair_key = ? \
             ON CONFLICT(env, scope_type, scope_id) DO NOTHING"
        }
    }
}

fn scope_epoch_lock_sql(flavor: DbSqlFlavor) -> &'static str {
    match flavor {
        DbSqlFlavor::Mysql => {
            "SELECT epoch FROM bcs_event_scope_epochs \
             WHERE env = ? AND scope_type = ? AND scope_id = ? FOR UPDATE"
        }
        DbSqlFlavor::Sqlite => {
            "SELECT epoch FROM bcs_event_scope_epochs \
             WHERE env = ? AND scope_type = ? AND scope_id = ?"
        }
    }
}

fn stream_insert_sql(flavor: DbSqlFlavor) -> &'static str {
    match flavor {
        DbSqlFlavor::Mysql => {
            "INSERT INTO bcs_event_streams (env, stream_key, last_sequence) VALUES (?, ?, 0) \
             ON DUPLICATE KEY UPDATE stream_key = stream_key"
        }
        DbSqlFlavor::Sqlite => {
            "INSERT INTO bcs_event_streams (env, stream_key, last_sequence) VALUES (?, ?, 0) \
             ON CONFLICT(env, stream_key) DO NOTHING"
        }
    }
}

fn stream_sequence_sql(flavor: DbSqlFlavor) -> &'static str {
    match flavor {
        DbSqlFlavor::Mysql => {
            "SELECT last_sequence AS sequence FROM bcs_event_streams \
             WHERE env = ? AND stream_key = ? FOR UPDATE"
        }
        DbSqlFlavor::Sqlite => {
            "SELECT last_sequence AS sequence FROM bcs_event_streams \
             WHERE env = ? AND stream_key = ?"
        }
    }
}

fn target_snapshot_sql(flavor: DbSqlFlavor) -> String {
    sql_with_timestamp_params(flavor, match flavor {
        DbSqlFlavor::Mysql => {
            "INSERT INTO bcs_event_fanout_targets (target_id, event_id, subscription_id, \
             subscription_revision, purpose, replay_request_id, replay_of_delivery_id, \
             depends_on_target_id, status, lease_owner, lease_until, created_at, materialized_at, \
             cancelled_at, env) SELECT UUID(), ?, s.subscription_id, s.current_revision, 'normal', \
             '', NULL, NULL, 'pending', NULL, NULL, __bcs_timestamp_ms__, NULL, NULL, ? \
             FROM bcs_event_subscriptions s JOIN bcs_event_subscription_revisions r \
               ON r.subscription_id = s.subscription_id AND r.revision = s.current_revision \
              AND r.env = s.env \
             WHERE s.env = ? AND s.status = 'active' \
               AND (JSON_CONTAINS(r.event_filters_json, JSON_QUOTE(?), '$') \
                    OR EXISTS (SELECT 1 FROM JSON_TABLE(r.event_filters_json, '$[*]' \
                       COLUMNS(filter_value VARCHAR(128) PATH '$')) filters \
                       WHERE RIGHT(filters.filter_value, 2) = '.*' \
                         AND BINARY ? LIKE CONCAT(LEFT(BINARY filters.filter_value, \
                             CHAR_LENGTH(filters.filter_value) - 1), '%'))) \
               AND s.scope_type = 'group' AND s.scope_id = ?"
        }
        DbSqlFlavor::Sqlite => {
            "INSERT INTO bcs_event_fanout_targets (target_id, event_id, subscription_id, \
             subscription_revision, purpose, replay_request_id, replay_of_delivery_id, \
             depends_on_target_id, status, lease_owner, lease_until, created_at, materialized_at, \
             cancelled_at, env) SELECT lower(hex(randomblob(16))), ?, s.subscription_id, \
             s.current_revision, 'normal', '', NULL, NULL, 'pending', NULL, NULL, \
             __bcs_timestamp_ms__, NULL, NULL, ? \
             FROM bcs_event_subscriptions s JOIN bcs_event_subscription_revisions r \
               ON r.subscription_id = s.subscription_id AND r.revision = s.current_revision \
              AND r.env = s.env \
             WHERE s.env = ? AND s.status = 'active' \
               AND EXISTS (SELECT 1 FROM json_each(r.event_filters_json) filters \
                   WHERE filters.value = ? OR (substr(filters.value, -2) = '.*' \
                     AND ? LIKE substr(filters.value, 1, length(filters.value) - 1) || '%')) \
               AND s.scope_type = 'group' AND s.scope_id = ?"
        }
    })
}

fn target_snapshot_params(command: &AppendEventRecord, recorded_at: &DbValue) -> Vec<DbValue> {
    vec![
        DbValue::from(command.event.event_id.as_str()),
        recorded_at.clone(),
        DbValue::from(command.env.as_str()),
        DbValue::from(command.env.as_str()),
        DbValue::from(command.event.event_type.as_str()),
        DbValue::from(command.event.event_type.as_str()),
        DbValue::from(command.event.scope.group_id.as_deref()),
    ]
}

fn causal_target_snapshot_sql(flavor: DbSqlFlavor) -> String {
    sql_with_timestamp_params(flavor, match flavor {
        DbSqlFlavor::Mysql => {
            "INSERT IGNORE INTO bcs_event_fanout_targets (target_id, event_id, subscription_id, \
             subscription_revision, purpose, replay_request_id, replay_of_delivery_id, \
             depends_on_target_id, status, lease_owner, lease_until, created_at, materialized_at, \
             cancelled_at, env) SELECT UUID(), cause.event_id, effect.subscription_id, \
             effect.subscription_revision, 'causal_prerequisite', '', NULL, NULL, 'pending', \
             NULL, NULL, __bcs_timestamp_ms__, NULL, NULL, effect.env \
             FROM bcs_event_fanout_targets effect JOIN bcs_events cause \
               ON cause.env = effect.env AND cause.event_id = ? \
             JOIN bcs_event_subscription_revisions revision \
               ON revision.env = effect.env \
              AND revision.subscription_id = effect.subscription_id \
              AND revision.revision = effect.subscription_revision \
             WHERE effect.env = ? AND effect.event_id = ? AND effect.purpose = 'normal' \
               AND effect.status <> 'cancelled' \
               AND (JSON_CONTAINS(revision.event_filters_json, JSON_QUOTE(cause.event_type), '$') \
                    OR EXISTS (SELECT 1 FROM JSON_TABLE(revision.event_filters_json, '$[*]' \
                       COLUMNS(filter_value VARCHAR(128) PATH '$')) filters \
                       WHERE RIGHT(filters.filter_value, 2) = '.*' \
                         AND BINARY cause.event_type LIKE CONCAT(LEFT(BINARY filters.filter_value, \
                             CHAR_LENGTH(filters.filter_value) - 1), '%'))) \
               AND NOT EXISTS (SELECT 1 FROM bcs_event_fanout_targets existing \
                 WHERE existing.env = effect.env AND existing.event_id = cause.event_id \
                   AND existing.subscription_id = effect.subscription_id \
                   AND existing.subscription_revision = effect.subscription_revision \
                   AND existing.purpose IN ('normal', 'causal_prerequisite') \
                   AND existing.status <> 'cancelled')"
        }
        DbSqlFlavor::Sqlite => {
            "INSERT OR IGNORE INTO bcs_event_fanout_targets (target_id, event_id, subscription_id, \
             subscription_revision, purpose, replay_request_id, replay_of_delivery_id, \
             depends_on_target_id, status, lease_owner, lease_until, created_at, materialized_at, \
             cancelled_at, env) SELECT lower(hex(randomblob(16))), cause.event_id, \
             effect.subscription_id, effect.subscription_revision, 'causal_prerequisite', '', \
             NULL, NULL, 'pending', NULL, NULL, __bcs_timestamp_ms__, NULL, NULL, effect.env \
             FROM bcs_event_fanout_targets effect JOIN bcs_events cause \
               ON cause.env = effect.env AND cause.event_id = ? \
             JOIN bcs_event_subscription_revisions revision \
               ON revision.env = effect.env \
              AND revision.subscription_id = effect.subscription_id \
              AND revision.revision = effect.subscription_revision \
             WHERE effect.env = ? AND effect.event_id = ? AND effect.purpose = 'normal' \
               AND effect.status <> 'cancelled' \
               AND EXISTS (SELECT 1 FROM json_each(revision.event_filters_json) filters \
                 WHERE filters.value = cause.event_type \
                    OR (substr(filters.value, -2) = '.*' \
                      AND cause.event_type LIKE \
                        substr(filters.value, 1, length(filters.value) - 1) || '%')) \
               AND NOT EXISTS (SELECT 1 FROM bcs_event_fanout_targets existing \
                 WHERE existing.env = effect.env AND existing.event_id = cause.event_id \
                   AND existing.subscription_id = effect.subscription_id \
                   AND existing.subscription_revision = effect.subscription_revision \
                   AND existing.purpose IN ('normal', 'causal_prerequisite') \
                   AND existing.status <> 'cancelled')"
        }
    })
}

fn causal_dependency_update_sql(flavor: DbSqlFlavor) -> &'static str {
    match flavor {
        DbSqlFlavor::Mysql => {
            "UPDATE bcs_event_fanout_targets AS effect \
             JOIN bcs_event_fanout_targets AS cause_target \
               ON cause_target.env = effect.env AND cause_target.event_id = ? \
              AND cause_target.subscription_id = effect.subscription_id \
              AND cause_target.subscription_revision = effect.subscription_revision \
              AND cause_target.purpose IN ('normal', 'causal_prerequisite') \
              AND cause_target.status <> 'cancelled' \
             SET effect.depends_on_target_id = cause_target.target_id \
             WHERE effect.env = ? AND effect.event_id = ? AND effect.purpose = 'normal'"
        }
        DbSqlFlavor::Sqlite => {
            "UPDATE bcs_event_fanout_targets AS effect SET depends_on_target_id = (\
               SELECT cause_target.target_id FROM bcs_event_fanout_targets cause_target \
               WHERE cause_target.env = effect.env AND cause_target.event_id = ? \
                 AND cause_target.subscription_id = effect.subscription_id \
                 AND cause_target.subscription_revision = effect.subscription_revision \
                 AND cause_target.purpose IN ('normal', 'causal_prerequisite') \
                 AND cause_target.status <> 'cancelled' \
               ORDER BY CASE cause_target.purpose WHEN 'normal' THEN 0 ELSE 1 END LIMIT 1\
             ) WHERE effect.env = ? AND effect.event_id = ? AND effect.purpose = 'normal'"
        }
    }
}

fn value(value: impl Into<DbValue>) -> DbTransactionParam {
    DbTransactionParam::Value(value.into())
}

fn optional_value(value: Option<&str>) -> DbTransactionParam {
    DbTransactionParam::Value(DbValue::from(value))
}

fn optional_owned_value(value: Option<String>) -> DbTransactionParam {
    DbTransactionParam::Value(DbValue::from(value))
}

#[cfg(test)]
#[allow(clippy::expect_used)]
mod tests {
    use std::collections::BTreeMap;

    use bcs_service_api::port::NewEvent;
    use bcs_service_api::types::{EVENT_SCHEMA_VERSION_V1, EventScope, EventSubject};

    use super::*;

    #[test]
    fn mysql_and_sqlite_plans_bind_every_placeholder_without_global_scope_row() {
        for flavor in [DbSqlFlavor::Mysql, DbSqlFlavor::Sqlite] {
            let plan = EventAppendTransactionPlan::build(&command(), flavor, 3)
                .expect("build Event transaction plan");
            let mut locked_scope_ids = Vec::new();
            for step in &plan.steps {
                let statement = match step {
                    DbTransactionStep::Query(statement)
                    | DbTransactionStep::QueryRequired { statement, .. }
                    | DbTransactionStep::Execute(statement)
                    | DbTransactionStep::ExecuteChecked { statement, .. } => {
                        statement
                    }
                    // DbTransactionStep is #[non_exhaustive]; the plan
                    // builder only emits the variants above, so any other
                    // variant here is a programming error.
                    _ => unreachable!("unsupported DbTransactionStep variant in plan step inspection"),
                };
                assert_eq!(
                    statement.sql().matches('?').count(),
                    statement.params().len(),
                    "placeholder mismatch in {}",
                    statement.sql()
                );
                if statement.sql().contains("bcs_event_scope_epochs") {
                    locked_scope_ids.extend(
                        statement
                            .params()
                            .iter()
                            .filter_map(DbValue::as_str)
                            .map(str::to_string),
                    );
                }
            }
            assert!(
                locked_scope_ids
                    .iter()
                    .any(|value| value == "group-contract")
            );
            assert!(!locked_scope_ids.iter().any(|value| value == "__system__"));
            assert!(plan.sequence_query_step >= 3);
            assert!(plan.event_insert_step > plan.sequence_query_step);
            assert!(plan.target_query_step > plan.event_insert_step);
        }
    }

    fn step_sql(step: &DbTransactionStep) -> &str {
        match step {
            DbTransactionStep::Query(statement)
            | DbTransactionStep::QueryRequired { statement, .. }
            | DbTransactionStep::Execute(statement)
            | DbTransactionStep::ExecuteChecked { statement, .. } => statement.sql(),
            _ => unreachable!("unsupported DbTransactionStep variant in step_sql helper"),
        }
    }

    #[test]
    fn group_append_takes_shared_scope_epoch_lock_without_prelocking_upsert() {
        // Design §19.2: Event append holds a *shared* scope lock to commit.
        // The previous shape ran the no-op epoch upsert plus FOR UPDATE as
        // the first fragment steps, taking an exclusive row lock that
        // serialized every concurrent append for the same group — the root
        // cause of OceanBase HY000 1205 lock wait timeouts under bursts.
        let mysql = EventAppendTransactionPlan::build(&command(), DbSqlFlavor::Mysql, 3)
            .expect("build mysql append plan");
        let epoch_steps: Vec<&DbTransactionStep> = mysql
            .steps
            .iter()
            .filter(|step| step_sql(step).contains("bcs_event_scope_epochs"))
            .collect();
        assert_eq!(
            epoch_steps.len(),
            1,
            "group-scoped append keeps exactly one scope epoch step"
        );
        assert!(step_sql(epoch_steps[0]).contains("LOCK IN SHARE MODE"));
        assert!(!step_sql(epoch_steps[0]).contains("FOR UPDATE"), "{}", step_sql(epoch_steps[0]));
        assert!(
            !step_sql(epoch_steps[0]).contains("ON DUPLICATE KEY UPDATE epoch = epoch"),
            "{}",
            step_sql(epoch_steps[0])
        );

        let sqlite = EventAppendTransactionPlan::build(&command(), DbSqlFlavor::Sqlite, 3)
            .expect("build sqlite append plan");
        let sqlite_epoch_sql: Vec<&str> = sqlite
            .steps
            .iter()
            .map(step_sql)
            .filter(|sql| sql.contains("bcs_event_scope_epochs"))
            .collect();
        assert_eq!(sqlite_epoch_sql.len(), 1);
        assert!(
            !sqlite_epoch_sql[0].contains("DO NOTHING"),
            "{}",
            sqlite_epoch_sql[0]
        );
        assert!(
            !sqlite_epoch_sql[0].contains("INSERT"),
            "{}",
            sqlite_epoch_sql[0]
        );
    }

    #[test]
    fn group_append_shared_lock_fails_closed_when_the_scope_epoch_row_is_missing() {
        // CR fix (1205 rework, blocker): a zero-row shared-lock read used to
        // silently take no lock; the step must now be QueryRequired{min_rows: 1}
        // on both flavors so a missing epoch row rolls the whole append back
        // instead of self-skipping the §19.2 linearization point.
        for flavor in [DbSqlFlavor::Mysql, DbSqlFlavor::Sqlite] {
            let plan = EventAppendTransactionPlan::build(&command(), flavor, 3)
                .expect("build append plan");
            let required = plan
                .steps
                .iter()
                .filter_map(|step| match step {
                    DbTransactionStep::QueryRequired { statement, min_rows } => {
                        Some((statement.sql().to_string(), *min_rows))
                    }
                    _ => None,
                })
                .collect::<Vec<_>>();
            assert_eq!(
                required.len(),
                1,
                "the shared scope lock must be the only required-query step ({flavor:?})"
            );
            assert!(required[0].0.contains("bcs_event_scope_epochs"));
            assert_eq!(required[0].1, 1, "min_rows must be exactly one ({flavor:?})");
        }
    }

    #[test]
    fn group_mutations_keep_exclusive_scope_epoch_lock_and_row_creation() {
        // Negative counterexample: Subscription/Group mutations are the
        // linearization point (§18.3/§19.2) and must keep the exclusive
        // epoch lock plus the provisioning-time row creation upsert.
        let deletion = GroupDeletionEventTransactionPlan::build(
            "group-contract",
            "dev",
            0,
            DbSqlFlavor::Mysql,
        )
        .expect("build deletion plan");
        let deletion_sql: Vec<&str> = deletion.steps.iter().map(step_sql).collect();
        assert!(
            deletion_sql
                .iter()
                .any(|sql| sql.contains("ON DUPLICATE KEY UPDATE epoch = epoch")),
            "deletion must keep the epoch row creation upsert"
        );
        assert!(deletion_sql.iter().any(|sql| sql.contains("FOR UPDATE")));

        let helper_steps = scope_epoch_lock_steps(&command(), DbSqlFlavor::Mysql);
        assert_eq!(helper_steps.len(), 2);
        assert!(step_sql(&helper_steps[0]).contains("ON DUPLICATE KEY UPDATE epoch = epoch"));
        assert!(step_sql(&helper_steps[1]).contains("FOR UPDATE"));
    }

    #[test]
    fn group_write_scope_epoch_step_is_insert_only_for_both_backends() {
        // 1205 rework regression (P2, both backends): the group-store create/
        // update unit of work creates the scope epoch row through
        // [`group_scope_epoch_upsert_step`]. It must NOT use the no-op
        // `INSERT ... ON DUPLICATE KEY UPDATE epoch = epoch` that the mutation
        // plans keep as their exclusive linearization point — that no-op
        // upgrades to an exclusive (X) lock on an existing row, so a later
        // group UPDATE (which does not route through the bounded lock-wait
        // retry) would serialize against — and wait out — a concurrent
        // append's shared lock (`SELECT ... LOCK IN SHARE MODE`) on the SAME
        // row, re-introducing the 1205 lock-wait the append shared-lock change
        // removed. Pin the insert-only shape for both flavors: MySQL
        // `INSERT IGNORE` and SQLite `ON CONFLICT(env, scope_type, scope_id)
        // DO NOTHING`, neither of which writes `epoch` on an existing row, so
        // a group UPDATE keeps the existing epoch and takes at most a shared
        // lock that is compatible with a concurrent append.
        let mysql = step_sql(&group_scope_epoch_upsert_step(
            "dev",
            "group-write",
            DbSqlFlavor::Mysql,
        ))
        .to_string();
        assert!(mysql.contains("INSERT IGNORE"), "{mysql}");
        assert!(mysql.contains("bcs_event_scope_epochs"), "{mysql}");
        assert!(
            !mysql.contains("ON DUPLICATE KEY UPDATE"),
            "group write must not take an exclusive epoch row lock: {mysql}"
        );

        let sqlite = step_sql(&group_scope_epoch_upsert_step(
            "dev",
            "group-write",
            DbSqlFlavor::Sqlite,
        ))
        .to_string();
        assert!(
            sqlite.contains("ON CONFLICT(env, scope_type, scope_id) DO NOTHING"),
            "{sqlite}"
        );
        assert!(sqlite.contains("bcs_event_scope_epochs"), "{sqlite}");
        assert!(
            !sqlite.contains("DO UPDATE"),
            "group write must not take an exclusive epoch row lock: {sqlite}"
        );
    }

    #[test]
    fn dm_creation_scope_epoch_step_is_insert_only_for_both_backends() {
        // 1205 rework regression (P3, DM group-creation path): the DM
        // creation unit of work creates the scope epoch row through
        // [`group_scope_epoch_upsert_dm_creation_step`], guarded by the
        // caller's canonical `bcs_groups` row (only the unique-index winner
        // inserts an epoch row). It must be insert-only on both backends for
        // the same reason as the group-store create/update step: the MySQL
        // `... ON DUPLICATE KEY UPDATE epoch = epoch` no-op upgrades to an
        // exclusive (X) lock on an *existing* epoch row (a legacy backfilled
        // row, or a DM recreated under the same pair key), and the DM creation
        // unit of work does not route through the bounded lock-wait retry, so
        // that X lock would wait out — and re-introduce HY000 1205 against — a
        // concurrent append's shared lock (`LOCK IN SHARE MODE`) on the same
        // scope epoch row. Pin the insert-only shape for both flavors: MySQL
        // `INSERT IGNORE` and SQLite `ON CONFLICT DO NOTHING`, neither of which
        // writes `epoch` on an existing row, while still carrying the
        // `bcs_groups` race guard (a loser selects zero rows and writes
        // nothing, so no orphan epoch row is left for a nonexistent group).
        let mysql = step_sql(&group_scope_epoch_upsert_dm_creation_step(
            "dev",
            "dm-group",
            "dm:bot-a|bot-b",
            DbSqlFlavor::Mysql,
        ))
        .to_string();
        assert!(mysql.contains("INSERT IGNORE"), "{mysql}");
        assert!(mysql.contains("FROM bcs_groups"), "guard must reflect the canonical row: {mysql}");
        assert!(mysql.contains("dm_pair_key = ?"), "race guard must survive: {mysql}");
        assert!(
            !mysql.contains("ON DUPLICATE KEY UPDATE"),
            "DM creation must not take an exclusive epoch row lock: {mysql}"
        );

        let sqlite = step_sql(&group_scope_epoch_upsert_dm_creation_step(
            "dev",
            "dm-group",
            "dm:bot-a|bot-b",
            DbSqlFlavor::Sqlite,
        ))
        .to_string();
        assert!(
            sqlite.contains("ON CONFLICT(env, scope_type, scope_id) DO NOTHING"),
            "{sqlite}"
        );
        assert!(sqlite.contains("FROM bcs_groups"), "guard must reflect the canonical row: {sqlite}");
        assert!(sqlite.contains("dm_pair_key = ?"), "race guard must survive: {sqlite}");
        assert!(
            !sqlite.contains("DO UPDATE"),
            "DM creation must not take an exclusive epoch row lock: {sqlite}"
        );
    }

    #[test]
    fn plan_rejects_self_causation_before_building_steps() {
        let mut command = command();
        command.event.causation_event_id = Some(command.event.event_id.clone());
        assert!(matches!(
            EventAppendTransactionPlan::build(&command, DbSqlFlavor::Sqlite, 0),
            Err(EventRepoError::CausationViolation(_))
        ));
    }

    #[test]
    fn causal_dependency_update_uses_backend_compatible_sql() {
        let mysql = causal_dependency_update_sql(DbSqlFlavor::Mysql);
        assert!(mysql.contains("JOIN bcs_event_fanout_targets AS cause_target"));
        assert!(!mysql.contains("SET depends_on_target_id = ("));

        let sqlite = causal_dependency_update_sql(DbSqlFlavor::Sqlite);
        assert!(sqlite.contains("SET depends_on_target_id = ("));
        assert!(!sqlite.contains("JOIN bcs_event_fanout_targets AS cause_target"));
    }

    #[test]
    fn provisioning_backfill_uses_backend_compatible_idempotent_sql() {
        let mysql = provisioning_target_backfill_sql(DbSqlFlavor::Mysql);
        assert!(mysql.starts_with("INSERT IGNORE"));
        assert!(mysql.contains("event.recorded_at >= subscription.created_at"));
        assert_eq!(mysql.matches('?').count(), 3);

        let sqlite = provisioning_target_backfill_sql(DbSqlFlavor::Sqlite);
        assert!(sqlite.starts_with("INSERT OR IGNORE"));
        assert!(sqlite.contains("event.recorded_at >= subscription.created_at"));
        assert_eq!(sqlite.matches('?').count(), 3);

        let mysql_causal = provisioning_causal_target_backfill_sql(DbSqlFlavor::Mysql);
        assert!(mysql_causal.starts_with("INSERT IGNORE"));
        assert!(mysql_causal.contains("'causal_prerequisite'"));
        assert_eq!(mysql_causal.matches('?').count(), 3);

        let sqlite_causal = provisioning_causal_target_backfill_sql(DbSqlFlavor::Sqlite);
        assert!(sqlite_causal.starts_with("INSERT OR IGNORE"));
        assert!(sqlite_causal.contains("'causal_prerequisite'"));
        assert_eq!(sqlite_causal.matches('?').count(), 3);

        assert_eq!(
            provisioning_causal_dependency_sql(DbSqlFlavor::Mysql)
                .matches('?')
                .count(),
            3
        );
        assert_eq!(
            provisioning_causal_dependency_sql(DbSqlFlavor::Sqlite)
                .matches('?')
                .count(),
            3
        );
    }

    fn command() -> AppendEventRecord {
        AppendEventRecord {
            event: NewEvent {
                event_id: "evt-plan".to_string(),
                event_type: "group.created".to_string(),
                schema_version: EVENT_SCHEMA_VERSION_V1.to_string(),
                producer: "plan-test".to_string(),
                producer_key: "group:created".to_string(),
                occurred_at: "2026-08-19T00:00:00.000Z".to_string(),
                subject: EventSubject {
                    subject_type: "group".to_string(),
                    id: "group-contract".to_string(),
                },
                scope: EventScope {
                    group_id: Some("group-contract".to_string()),
                    ..EventScope::default()
                },
                stream_key: "group:group-contract".to_string(),
                actor: None,
                correlation_id: None,
                causation_event_id: None,
                trace_id: None,
                data: BTreeMap::new(),
            },
            recorded_at: "2026-08-19T00:00:01.000Z".to_string(),
            retention_until_ms: 2_000_000_000_000,
            env: "contract".to_string(),
        }
    }
}
