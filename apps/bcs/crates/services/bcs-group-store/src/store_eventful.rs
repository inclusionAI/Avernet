//! Transactional versioned (eventful) Group mutations for the MySQL-backed Group store.

use super::*;

impl MySqlGroupStore {

    pub(crate) async fn finalize_provisioning_sql(&self, command: FinalizeGroupProvisioning) -> ServiceResult<()> {
        if command.env != self.env || command.events.iter().any(|event| event.env != self.env) {
            return Err(ServiceError::InvalidOperation {
                message: "Group provisioning Event environment mismatch".to_string(),
                request_id: None,
            });
        }
        let group_query_sql = match self.flavor {
            DbSqlFlavor::Mysql => {
                "SELECT group_id FROM bcs_groups WHERE env = ? AND group_id = ? \
                 AND record_status = 'provisioning' FOR UPDATE"
            }
            DbSqlFlavor::Sqlite => {
                "SELECT group_id FROM bcs_groups WHERE env = ? AND group_id = ? \
                 AND record_status = 'provisioning'"
            }
        };
        let mut steps = vec![DbTransactionStep::Query(DbStatement::with_params(
            group_query_sql,
            vec![
                Value::from(self.env.as_str()),
                Value::from(command.group_id.as_str()),
            ],
        ))];
        steps.push(DbTransactionStep::Execute(
            DbStatement::with_transaction_params(
                "UPDATE bcs_groups SET record_status = 'active', gmt_modified = CURRENT_TIMESTAMP \
                 WHERE env = ? AND group_id = ? AND record_status = 'provisioning'",
                vec![
                    DbTransactionParam::value(self.env.as_str()),
                    DbTransactionParam::query_result(0, 0, "group_id"),
                ],
            ),
        ));
        let event_plan = GroupProvisioningEventTransactionPlan::build(
            &command.group_id,
            &command.subscription_ids,
            &command.actor,
            command.finalized_at_ms,
            &self.env,
            &command.events,
            self.flavor,
            steps.len(),
        )
        .map_err(|error| ServiceError::InternalError(error.to_string()))?;
        steps.extend(event_plan.steps);
        // CR fix (1205 rework, major): provisioning finalization embeds the
        // scope-epoch append plans, so it shares the bounded lock-wait
        // replay budget; its writes are CAS/keyed and replay only happens
        // after a statement phase 1205 rolled back fully.
        bcs_db_api::transaction_with_lock_wait_retry(
            self.db.plugin().as_ref(),
            steps,
            bcs_db_api::LockWaitRetryBudget::DEFAULT_GROUP_APPEND,
        )
        .await
        .map_err(|error| {
            ServiceError::InternalError(format!("Group provisioning finalization failed: {error}"))
        })?;
        if let Some(group) = self.cache.write().await.get_mut(&command.group_id) {
            group.record_status = "active".to_string();
        }
        Ok(())
    }

    pub(crate) async fn commit_eventful_mutation_sql(
        &self,
        command: CommitGroupEventfulMutation,
    ) -> ServiceResult<Group> {
        Ok(self.commit_eventful_mutation_snapshot_sql(command, false).await?.group)
    }

    pub(crate) async fn commit_eventful_mutation_snapshot_sql(
        &self,
        command: CommitGroupEventfulMutation,
        capture_labels: bool,
    ) -> ServiceResult<bcs_service_api::types::GroupMutationSnapshot> {
        if let Some(event) = command.event.as_ref()
            && (event.env != self.env
                || event.event.scope.group_id.as_deref() != Some(command.group_id.as_str()))
        {
            return Err(ServiceError::InvalidOperation {
                message: "Group mutation Event environment or scope mismatch".to_string(),
                request_id: None,
            });
        }
        let routing_policy_snapshot = match &command.mutation {
            GroupEventfulMutation::PatchMutableFields(patch)
                if patch.default_bot_final_delivery.is_some() =>
            {
                Some(
                    self.load_raw_routing_policy_json(&command.group_id)
                        .await?
                        .ok_or_else(|| ServiceError::GroupNotFound(command.group_id.clone()))?,
                )
            }
            _ => None,
        };
        let authoritative_routing_policy = routing_policy_snapshot
            .as_ref()
            .map(|stored_json| parse_stored_routing_policy_json(stored_json.as_deref()))
            .transpose()?;
        let deleting = matches!(&command.mutation, GroupEventfulMutation::Delete);
        // Move the former post-commit Group/participant read before the write.
        // A cached Group can contain display-only fields and timestamps that
        // differ from persistence; it must not become the committed response.
        // Delete never needed a post-commit read, so keep its existing path.
        let current = if deleting {
            self.try_get(&command.group_id).await?
        } else {
            self.load_group_from_mysql(&command.group_id).await?
        };
        let Some(current) = current else {
            self.cache.write().await.remove(&command.group_id);
            return Err(ServiceError::GroupNotFound(command.group_id.clone()));
        };
        if current.version != command.expected_version {
            self.cache.write().await.remove(&command.group_id);
            return Err(ServiceError::Conflict(format!(
                "Group '{}' expected version {}, found {}",
                command.group_id, command.expected_version, current.version
            )));
        }
        if deleting && command.event.is_some() {
            return Err(ServiceError::InvalidOperation {
                message: "Group deletion is not part of the public Event Catalog".to_string(),
                request_id: None,
            });
        }
        // Snapshot the pre-mutation state before the terminal candidate moves.
        // Only Bots participate in policy admission; the Driver counts when it
        // is a Bot participant.
        let was_public = current.visibility == "public";
        let before_bots = current
            .participants
            .iter()
            .filter(|participant| participant.is_bot())
            .map(|participant| participant.bot_uuid.clone())
            .collect::<Vec<_>>();
        let mut terminal = current;
        if let Some(policy) = authoritative_routing_policy {
            terminal.routing_policy = policy;
        }
        // Group metadata is read at whole-second precision in both SQL
        // dialects. Persist the same precision we return (also avoiding MySQL
        // fractional-second rounding); public Event timestamps retain millis.
        // Delete already returned its terminal candidate before this change.
        let persisted_at_ms = if deleting {
            command.mutated_at_ms
        } else {
            command.mutated_at_ms / 1000 * 1000
        };
        apply_db_group_mutation_candidate(&mut terminal, &command.mutation, persisted_at_ms)?;
        if let GroupEventfulMutation::PatchMutableFields(patch) = &command.mutation {
            if let Some(delivery) = patch.default_bot_final_delivery {
                // The SQL patch materializes a default policy even when only
                // another field changed and the requested delivery is default.
                terminal.routing_policy.get_or_insert_with(Default::default)
                    .default_bot_final_delivery = delivery;
            }
        }
        if let GroupEventfulMutation::AddParticipant { participant, .. } = &command.mutation {
            // Match this path's existing INSERT/read projection: names are
            // display-only, kind/mode are normalized, and tags are not inserted.
            if let Some(inserted) = terminal.participants.iter_mut()
                .find(|stored| stored.bot_uuid == participant.bot_uuid)
            {
                inserted.bot_name = None;
                inserted.kind = Some(ParticipantKind::Bot);
                inserted.mode = Some(inserted.effective_mode());
                inserted.tags.clear();
            }
        }
        let target_bots = terminal
            .participants
            .iter()
            .filter(|participant| participant.is_bot())
            .map(|participant| participant.bot_uuid.clone())
            .collect::<Vec<_>>();
        let admission_ids = bcs_service_api::types::bot_policy::admission_ids(
            Some((was_public, &before_bots)),
            !deleting && terminal.visibility == "public",
            &target_bots,
        );
        let mutated_at = db_timestamp_from_millis(persisted_at_ms)?;
        let routing_policy_guard = match self.flavor {
            DbSqlFlavor::Mysql if routing_policy_snapshot.is_some() => {
                " AND routing_policy_json <=> ?"
            }
            DbSqlFlavor::Sqlite if routing_policy_snapshot.is_some() => {
                " AND routing_policy_json IS ?"
            }
            _ => "",
        };
        let lock_sql = match self.flavor {
            DbSqlFlavor::Mysql => format!(
                "SELECT group_id FROM bcs_groups WHERE env = ? AND group_id = ? \
                 AND version = ? AND record_status = 'active'{routing_policy_guard} FOR UPDATE"
            ),
            DbSqlFlavor::Sqlite => format!(
                "SELECT group_id FROM bcs_groups WHERE env = ? AND group_id = ? \
                 AND version = ? AND record_status = 'active'{routing_policy_guard}"
            ),
        };
        let mut lock_params = vec![
            Value::from(self.env.as_str()),
            Value::from(command.group_id.as_str()),
            Value::from(command.expected_version),
        ];
        if let Some(stored_json) = &routing_policy_snapshot {
            lock_params.push(Value::from(stored_json.as_deref()));
        }
        let mut steps = Vec::new();
        let public_guard = if !deleting { self.public_provider_lock(&terminal)? } else { None };
        if let Some(lock) = &public_guard {
            steps.push(DbTransactionStep::Query(lock.clone()));
            steps.push(DbTransactionStep::Query(self.public_bot_lock(&terminal)));
        }
        let cas_step = steps.len();
        steps.push(DbTransactionStep::Query(DbStatement::with_params(lock_sql, lock_params)));
        let guard_step = if public_guard.is_some() {
            let guard = steps.len();
            steps.push(DbTransactionStep::Query(self.public_scope_assertion(&terminal, Some(cas_step))));
            Some(guard)
        } else { None };
        let group_id = DbTransactionParam::query_result(guard_step.unwrap_or(cas_step), 0, "group_id");

        match &command.mutation {
            GroupEventfulMutation::PatchMutableFields(patch) => {
                validate_catalog_labels(&terminal,patch.catalog_labels.as_ref())?;
                let mut assignments = Vec::new();
                let mut params = Vec::new();
                if let Some(label) = &patch.label {
                    assignments.push("label = ?".to_string());
                    params.push(DbTransactionParam::value(label.as_str()));
                }
                if let Some(context) = &patch.context {
                    assignments.push("context = ?".to_string());
                    params.push(DbTransactionParam::value(context.as_str()));
                }
                if let Some(opening_message) = &patch.opening_message {
                    let json = opening_message
                        .as_ref()
                        .map(serde_json::to_string)
                        .transpose()
                        .map_err(|error| {
                            ServiceError::InternalError(format!(
                                "serialize opening_message: {error}"
                            ))
                        })?;
                    assignments.push("opening_message_json = ?".to_string());
                    params.push(DbTransactionParam::value(json));
                }
                if let Some(visibility) = &patch.visibility {
                    assignments.push("visibility = ?".to_string());
                    params.push(DbTransactionParam::value(visibility.as_str()));
                }
                if let Some(delivery) = patch.default_bot_final_delivery {
                    let policy_json =
                        routing_policy_json(terminal.routing_policy.as_ref(), delivery);
                    assignments.push("routing_policy_json = ?".to_string());
                    params.push(DbTransactionParam::value(policy_json));
                }
                if let Some(mode) = patch.human_mention_notify_mode {
                    assignments.push("human_mention_notify_mode = ?".to_string());
                    params.push(DbTransactionParam::value(
                        Self::human_mention_notify_mode_to_str(mode),
                    ));
                }
                if assignments.is_empty() && patch.catalog_labels.is_none() {
                    return Err(ServiceError::Conflict(
                        "Group mutation contains no changed fields".to_string(),
                    ));
                }
                assignments.push("version = version + 1".to_string());
                assignments.push("gmt_modified = ?".to_string());
                params.push(DbTransactionParam::value(mutated_at.as_str()));
                params.push(DbTransactionParam::value(self.env.as_str()));
                params.push(group_id.clone());
                steps.push(DbTransactionStep::Execute(
                    DbStatement::with_transaction_params(
                        format!(
                            "UPDATE bcs_groups SET {} WHERE env = ? AND group_id = ?",
                            assignments.join(", ")
                        ),
                        params,
                    ),
                ));
            }
            GroupEventfulMutation::UpdateStatus(status) => {
                steps.push(DbTransactionStep::Execute(
                    DbStatement::with_transaction_params(
                        "UPDATE bcs_groups SET status = ?, version = version + 1, \
                         gmt_modified = ? WHERE env = ? AND group_id = ?",
                        vec![
                            DbTransactionParam::value(Self::status_to_str(status)),
                            DbTransactionParam::value(mutated_at.as_str()),
                            DbTransactionParam::value(self.env.as_str()),
                            group_id.clone(),
                        ],
                    ),
                ));
            }
            GroupEventfulMutation::AddParticipant {
                participant,
                actor_is_public,
            } => {
                if participant.is_bot() && terminal.visibility == "public" && !actor_is_public {
                    return Err(ServiceError::ExistNonPublicBots {
                        bots: vec![(participant.bot_uuid.clone(), participant.bot_name.clone())],
                    });
                }
                steps.push(DbTransactionStep::Execute(
                    DbStatement::with_transaction_params(
                        "INSERT INTO bcs_group_participants \
                         (group_id, bot_uuid, role, env, actor_kind, mode, message_view_scope) \
                         VALUES (?, ?, ?, ?, ?, ?, ?)",
                        vec![
                            group_id.clone(),
                            DbTransactionParam::value(participant.bot_uuid.as_str()),
                            DbTransactionParam::value(Self::role_to_str(&participant.role)),
                            DbTransactionParam::value(self.env.as_str()),
                            DbTransactionParam::value(Self::actor_kind_to_str(
                                participant.actor_kind,
                            )),
                            DbTransactionParam::value(Self::mode_to_str(
                                participant.effective_mode(),
                            )),
                            DbTransactionParam::value(Self::message_view_scope_to_str(
                                participant.message_view_scope,
                            )),
                        ],
                    ),
                ));
                steps.push(group_version_update_step(
                    &self.env,
                    group_id.clone(),
                    &mutated_at,
                ));
            }
            GroupEventfulMutation::RemoveParticipant { actor_id } => {
                let participant_query_step = steps.len();
                let participant_lock = match self.flavor {
                    DbSqlFlavor::Mysql => {
                        "SELECT bot_uuid FROM bcs_group_participants \
                         WHERE env = ? AND group_id = ? AND bot_uuid = ? FOR UPDATE"
                    }
                    DbSqlFlavor::Sqlite => {
                        "SELECT bot_uuid FROM bcs_group_participants \
                         WHERE env = ? AND group_id = ? AND bot_uuid = ?"
                    }
                };
                steps.push(DbTransactionStep::Query(
                    DbStatement::with_transaction_params(
                        participant_lock,
                        vec![
                            DbTransactionParam::value(self.env.as_str()),
                            group_id.clone(),
                            DbTransactionParam::value(actor_id.as_str()),
                        ],
                    ),
                ));
                steps.push(DbTransactionStep::Execute(
                    DbStatement::with_transaction_params(
                        "DELETE FROM bcs_group_participants \
                         WHERE env = ? AND group_id = ? AND bot_uuid = ?",
                        vec![
                            DbTransactionParam::value(self.env.as_str()),
                            group_id.clone(),
                            DbTransactionParam::query_result(participant_query_step, 0, "bot_uuid"),
                        ],
                    ),
                ));
                steps.push(group_version_update_step(
                    &self.env,
                    group_id.clone(),
                    &mutated_at,
                ));
            }
            GroupEventfulMutation::UpdateParticipantMode { actor_id, mode } => {
                let participant_query_step = steps.len();
                let participant_lock = match self.flavor {
                    DbSqlFlavor::Mysql => {
                        "SELECT bot_uuid FROM bcs_group_participants \
                         WHERE env = ? AND group_id = ? AND bot_uuid = ? FOR UPDATE"
                    }
                    DbSqlFlavor::Sqlite => {
                        "SELECT bot_uuid FROM bcs_group_participants \
                         WHERE env = ? AND group_id = ? AND bot_uuid = ?"
                    }
                };
                steps.push(DbTransactionStep::Query(
                    DbStatement::with_transaction_params(
                        participant_lock,
                        vec![
                            DbTransactionParam::value(self.env.as_str()),
                            group_id.clone(),
                            DbTransactionParam::value(actor_id.as_str()),
                        ],
                    ),
                ));
                steps.push(DbTransactionStep::Execute(
                    DbStatement::with_transaction_params(
                        "UPDATE bcs_group_participants SET mode = ? \
                         WHERE env = ? AND group_id = ? AND bot_uuid = ?",
                        vec![
                            DbTransactionParam::value(Self::mode_to_str(*mode)),
                            DbTransactionParam::value(self.env.as_str()),
                            group_id.clone(),
                            DbTransactionParam::query_result(participant_query_step, 0, "bot_uuid"),
                        ],
                    ),
                ));
                steps.push(group_version_update_step(
                    &self.env,
                    group_id.clone(),
                    &mutated_at,
                ));
            }
            GroupEventfulMutation::UpdateParticipantMessageViewScope {
                actor_id,
                message_view_scope,
                mode,
            } => {
                let participant_query_step = steps.len();
                let participant_lock = match self.flavor {
                    DbSqlFlavor::Mysql => {
                        "SELECT bot_uuid FROM bcs_group_participants \
                         WHERE env = ? AND group_id = ? AND bot_uuid = ? FOR UPDATE"
                    }
                    DbSqlFlavor::Sqlite => {
                        "SELECT bot_uuid FROM bcs_group_participants \
                         WHERE env = ? AND group_id = ? AND bot_uuid = ?"
                    }
                };
                steps.push(DbTransactionStep::Query(
                    DbStatement::with_transaction_params(
                        participant_lock,
                        vec![
                            DbTransactionParam::value(self.env.as_str()),
                            group_id.clone(),
                            DbTransactionParam::value(actor_id.as_str()),
                        ],
                    ),
                ));
                let (update_sql, update_params) = if let Some(mode) = mode {
                    (
                        "UPDATE bcs_group_participants \
                         SET message_view_scope = ?, mode = ? \
                         WHERE env = ? AND group_id = ? AND bot_uuid = ?",
                        vec![
                            DbTransactionParam::value(Self::message_view_scope_to_str(
                                *message_view_scope,
                            )),
                            DbTransactionParam::value(Self::mode_to_str(*mode)),
                            DbTransactionParam::value(self.env.as_str()),
                            group_id.clone(),
                            DbTransactionParam::query_result(participant_query_step, 0, "bot_uuid"),
                        ],
                    )
                } else {
                    (
                        "UPDATE bcs_group_participants SET message_view_scope = ? \
                         WHERE env = ? AND group_id = ? AND bot_uuid = ?",
                        vec![
                            DbTransactionParam::value(Self::message_view_scope_to_str(
                                *message_view_scope,
                            )),
                            DbTransactionParam::value(self.env.as_str()),
                            group_id.clone(),
                            DbTransactionParam::query_result(participant_query_step, 0, "bot_uuid"),
                        ],
                    )
                };
                steps.push(DbTransactionStep::Execute(
                    DbStatement::with_transaction_params(update_sql, update_params),
                ));
                steps.push(group_version_update_step(
                    &self.env,
                    group_id.clone(),
                    &mutated_at,
                ));
            }
            GroupEventfulMutation::UpdateRoutingPolicy(policy) => {
                let policy_json = serde_json::to_string(policy)
                    .map_err(|error| ServiceError::InternalError(error.to_string()))?;
                steps.push(DbTransactionStep::Execute(
                    DbStatement::with_transaction_params(
                        "UPDATE bcs_groups SET routing_policy_json = ?, version = version + 1, \
                         gmt_modified = ? WHERE env = ? AND group_id = ?",
                        vec![
                            DbTransactionParam::value(policy_json),
                            DbTransactionParam::value(mutated_at.as_str()),
                            DbTransactionParam::value(self.env.as_str()),
                            group_id.clone(),
                        ],
                    ),
                ));
            }
            GroupEventfulMutation::Delete => {}
        }

        // Independent must-consume admission checks sit after the Provider/Group
        // CAS guards and before Events, Cards and other trailing writes. The
        // indices are the actual positions in this same step vector.
        let admission_checks = if self.public_group_admission {
            self.append_admission(&mut steps, &admission_ids).await?
        } else {
            Vec::new()
        };
        // Card/label projections follow admission; they are not part of the
        // lock order and roll back with everything else on denial.
        if let GroupEventfulMutation::PatchMutableFields(patch) = &command.mutation {
            if patch.label.is_some() || patch.context.is_some() || patch.catalog_labels.is_some() {
                steps.push(self.card_template_upsert_step(&command.group_id)?);
            }
            if let Some(labels) = &patch.catalog_labels {
                steps.push(self.catalog_labels_step(&command.group_id, labels)?);
            }
        }

        if let Some(event) = command.event.as_ref() {
            let event_plan = EventAppendTransactionPlan::build(event, self.flavor, steps.len())
                .map_err(|error| ServiceError::InternalError(error.to_string()))?;
            steps.extend(event_plan.steps);
        }
        if deleting {
            let cleanup_plan = GroupDeletionEventTransactionPlan::build(
                &command.group_id,
                &self.env,
                command.mutated_at_ms,
                self.flavor,
            )
            .map_err(|error| ServiceError::InternalError(error.to_string()))?;
            steps.extend(cleanup_plan.steps);
            steps.push(DbTransactionStep::Execute(
                DbStatement::with_transaction_params(
                    "DELETE FROM bcs_group_participants WHERE env = ? AND group_id = ?",
                    vec![
                        DbTransactionParam::value(self.env.as_str()),
                        group_id.clone(),
                    ],
                ),
            ));
            steps.push(DbTransactionStep::Execute(
                DbStatement::with_transaction_params(
                    "DELETE FROM bcs_groups WHERE env = ? AND group_id = ?",
                    vec![DbTransactionParam::value(self.env.as_str()), group_id.clone()],
                ),
            ));
            steps.push(self.card_template_delete_step(group_id));
        }
        // The Group CAS lock is held until COMMIT. One indexed optional Card
        // row captures explicit, empty and omitted labels at that same version.
        let labels_step = if capture_labels && !deleting {
            let index = steps.len();
            let sql = match self.flavor {
                DbSqlFlavor::Mysql => "SELECT catalog_labels FROM bcs_group_agent_cards WHERE env = ? AND group_id = ? FOR UPDATE",
                DbSqlFlavor::Sqlite => "SELECT catalog_labels FROM bcs_group_agent_cards WHERE env = ? AND group_id = ?",
            };
            steps.push(DbTransactionStep::Query(DbStatement::with_params(
                sql,
                vec![Value::from(self.env.as_str()), Value::from(command.group_id.as_str())],
            )));
            Some(index)
        } else { None };
        // CR fix (1205 rework, major): this UoW embeds the group scope
        // shared-lock append plan, so it shares the db-api bounded lock-wait
        // replay budget. All other failure classes (admission denial, CAS
        // conflicts, commit outcomes) still fail closed through the original
        // mapping below after a single attempt.
        let results = match bcs_db_api::transaction_with_lock_wait_retry(
            self.db.plugin().as_ref(),
            steps,
            bcs_db_api::LockWaitRetryBudget::DEFAULT_GROUP_APPEND,
        )
        .await
        {
            Ok(results) => results,
            Err(error) => {
                // Identify this transaction's policy steps first: a policy
                // missing-row must never be read as a Provider or CAS denial.
                if public_group_admission::admission_denied(&error, &admission_checks) {
                    self.cache.write().await.remove(&command.group_id);
                    return Err(self.admission_denial_error(&admission_ids).await);
                }
                if provider_scope_guard::public_scope_denied(&error, guard_step) {
                    return Err(ServiceError::Forbidden("same_owner groups must remain private".into()));
                }
                if (cas_step == 0 && transaction_lock_row_is_missing(&error))
                    || provider_scope_guard::public_scope_denied(&error, Some(cas_step)) {
                    self.cache.write().await.remove(&command.group_id);
                    return Err(ServiceError::Conflict(format!(
                        "Group '{}' version or routing policy changed concurrently",
                        command.group_id
                    )));
                }
                return Err(ServiceError::InternalError(format!(
                    "Eventful Group mutation failed: {error}"
                )));
            }
        };
        let catalog_labels = match labels_step {
            Some(index) => match results.get(index) {
                Some(DbTransactionStepResult::Rows(rows)) => {
                    let raw = rows.first().map(|row| db_get_column_opt::<String>(row, "catalog_labels"))
                        .transpose().map_err(|e| ServiceError::InternalError(e.to_string()))?.flatten();
                    bcs_service_api::types::catalog_labels::CatalogLabels::from_storage(raw.as_deref())?
                }
                _ => return Err(ServiceError::InternalError("Group label transaction result missing".into())),
            },
            None => Default::default(),
        };
        self.cache.write().await.remove(&command.group_id);
        // The version-fenced candidate is the state just committed. A second
        // read can fail after COMMIT and prevent Core from notifying the catalog.
        // Keep the cache invalidated; later reads load current authoritative data.
        Ok(bcs_service_api::types::GroupMutationSnapshot { group: terminal, catalog_labels })
    }
}
