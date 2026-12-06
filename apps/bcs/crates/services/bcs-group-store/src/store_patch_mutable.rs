//! Direct mutable-fields PATCH for the SQL/MySQL-backed Group store.
//!
//! Validate `support_a2a` against the committed visibility; legacy visibility
//! updates do not advance Group.version, so enablement needs a row predicate.

use super::*;

impl MySqlGroupStore {
    pub(crate) async fn patch_mutable_fields_sql(
        &self,
        id: &str,
        patch: GroupMutableFieldsPatch,
    ) -> ServiceResult<()> {
        if self.provider_scope_guard && patch.visibility.is_some() {
            return self.guarded_legacy_mutation(id, GroupEventfulMutation::PatchMutableFields(patch)).await;
        }
        let routing_policy_snapshot = match patch.default_bot_final_delivery {
            Some(delivery) => Some((
                delivery,
                self.load_raw_routing_policy_json(id)
                    .await?
                    .ok_or_else(|| ServiceError::GroupNotFound(id.to_string()))?,
            )),
            None => {
                self.try_get(id)
                    .await?
                    .ok_or_else(|| ServiceError::GroupNotFound(id.to_string()))?;
                None
            }
        };

        if let Some(labels)=&patch.catalog_labels {
            let current=self.try_get(id).await?.ok_or_else(||ServiceError::GroupNotFound(id.into()))?;
            validate_catalog_labels(&current,Some(labels))?;
        }
        // Spec §3 / evaluation rule 1: an explicit switch or visibility PATCH
        // re-decides eligibility against one authoritative master read (the
        // linearization point of a no-op result), never the display cache.
        // The same read decides per-field change detection, so identical-value
        // writes stay true no-ops: no row rewrite.
        // Delivery-only PATCHes decide against the raw routing-policy load
        // and never pay this extra read.
        let patch_sensitive = patch.label.is_some()
            || patch.context.is_some()
            || patch.opening_message.is_some()
            || patch.visibility.is_some()
            || patch.support_a2a.is_some()
            || patch.human_mention_notify_mode.is_some();
        let patch_current = if patch_sensitive {
            Some(
                self.load_group_from_mysql(id)
                    .await?
                    .ok_or_else(|| ServiceError::GroupNotFound(id.to_string()))?,
            )
        } else {
            None
        };
        let changed_from = |value: Option<bool>| value.unwrap_or(true);
        if let Some(support) = patch.support_a2a {
            if let Some(current) = &patch_current {
                if support {
                    if current.id != id || !bcs_service_api::types::is_supported_a2a_group_id(&current.id) {
                        return Err(ServiceError::InvalidOperation { message: "group_a2a_id_unsupported".into(), request_id: None });
                    }
                    let effective_visibility =
                        patch.visibility.as_deref().unwrap_or(&current.visibility);
                    if current.group_kind != bcs_service_api::GroupKind::Normal
                        || effective_visibility != "public"
                    {
                        return Err(ServiceError::InvalidOperation {
                            message: "support_a2a requires a public normal collaboration group"
                                .to_string(),
                            request_id: None,
                        });
                    }
                }
            }
        }
        let updates_card = patch.label.is_some() || patch.context.is_some() || patch.catalog_labels.is_some();
        let mut assignments = Vec::new();
        let mut params = Vec::new();
        if let Some(label) = patch.label {
            let changed = changed_from(
                patch_current
                    .as_ref()
                    .map(|current| current.label.as_deref() != Some(label.as_str())),
            );
            if changed {
                assignments.push("label = ?".to_string());
                params.push(Value::from(label.as_str()));
            }
        }
        if let Some(context) = patch.context {
            let changed = changed_from(
                patch_current
                    .as_ref()
                    .map(|current| current.context.as_deref() != Some(context.as_str())),
            );
            if changed {
                assignments.push("context = ?".to_string());
                params.push(Value::from(context.as_str()));
            }
        }
        if let Some(opening_message) = &patch.opening_message {
            let changed = changed_opening_message(
                patch_current.as_ref().and_then(|current| current.opening_message.as_ref()),
                opening_message.as_ref(),
            )?;
            if changed {
                let json = opening_message
                    .as_ref()
                    .map(serde_json::to_string)
                    .transpose()
                    .map_err(|error| {
                        ServiceError::InternalError(format!("serialize opening_message: {error}"))
                    })?;
                assignments.push("opening_message_json = ?".to_string());
                params.push(Value::from(json.as_deref()));
            }
        }
        let visibility_flips_private = patch.visibility.as_deref() == Some("private");
        // The visibility value this UPDATE actually writes, if it writes one.
        // An identical (unchanged) value is change-detected away above, so an
        // enable riding a redundant "public" visibility must not treat the
        // visibility write as if it were present.
        let mut visibility_write_value: Option<&str> = None;
        if let Some(visibility) = &patch.visibility {
            let changed = changed_from(
                patch_current
                    .as_ref()
                    .map(|current| &current.visibility != visibility),
            );
            if changed {
                assignments.push("visibility = ?".to_string());
                params.push(Value::from(visibility.as_str()));
                visibility_write_value = Some(visibility);
                if visibility_flips_private {
                    // Turning private in the same PATCH clears the switch (the
                    // explicit true + private combination was rejected above).
                    assignments.push("support_a2a = 0".to_string());
                }
            }
        }
        if let Some(mode) = patch.human_mention_notify_mode {
            let changed = changed_from(
                patch_current
                    .as_ref()
                    .map(|current| current.human_mention_notify_mode != mode),
            );
            if changed {
                assignments.push("human_mention_notify_mode = ?".to_string());
                params.push(Value::from(Self::human_mention_notify_mode_to_str(mode)));
            }
        }
        // Assign the explicit switch only when it changes the authoritative
        // value: an unchanged switch PATCH is a no-op. A visibility flip to private
        // already assigned the cleared value above.
        let mut switch_enables = false;
        if let Some(support) = patch.support_a2a {
            let current_support = patch_current
                .as_ref()
                .map(|current| current.support_a2a)
                .unwrap_or(false);
            let cleared_by_visibility = patch.visibility.as_deref() == Some("private") && !support;
            if current_support != support && !cleared_by_visibility {
                assignments.push("support_a2a = ?".to_string());
                params.push(Value::from(support));
                switch_enables = switch_enables || support;
            }
        }
        // An enable must stay attested on the row its UPDATE locks: a
        // concurrent legacy visibility PUT does not bump Group.version, so
        // neither the pre-read nor a version CAS can prove the row is still
        // public. The only self-attesting exception is a PATCH whose UPDATE
        // itself (re)writes visibility to `public` — that write forces the
        // committed row publishable, including after redundant or racing
        // `private` visibility commits. A redundant unchanged "public" is
        // change-detected away and does NOT count as that write.
        let support_guard_required =
            switch_enables && visibility_write_value != Some("public");
        let mut guard_routing_policy = false;
        if let Some((delivery, stored_json)) = &routing_policy_snapshot {
            let policy_json = patch_stored_routing_policy_json(stored_json.as_deref(), *delivery)?;
            if stored_json.as_deref() != Some(policy_json.as_str()) {
                assignments.push("routing_policy_json = ?".to_string());
                params.push(Value::from(policy_json));
                guard_routing_policy = true;
            }
        }
        if assignments.is_empty() && patch.catalog_labels.is_none() {
            if routing_policy_snapshot.is_some() {
                self.cache.write().await.remove(id);
            }
            return Ok(());
        }
        assignments.push(self.flavor.set_modified_now().to_string());
        params.push(Value::from(id));
        params.push(Value::from(self.env.as_str()));
        let mut sql = format!(
            "UPDATE bcs_groups SET {} WHERE group_id = ? AND env = ?",
            assignments.join(", ")
        );
        if guard_routing_policy {
            sql.push_str(match self.flavor {
                DbSqlFlavor::Mysql => " AND routing_policy_json <=> ?",
                DbSqlFlavor::Sqlite => " AND routing_policy_json IS ?",
            });
            let stored_json = routing_policy_snapshot
                .as_ref()
                .and_then(|(_, stored_json)| stored_json.as_deref());
            params.push(Value::from(stored_json));
        }
        if support_guard_required {
            // The locked candidate row must still be a publishable public
            // normal group; a concurrent legacy visibility PUT does not bump
            // Group.version, so the guard cannot be replaced by a version CAS.
            sql.push_str(" AND group_kind = 'normal' AND visibility = 'public'");
        }
        let affected_rows = {
            let statement = DbStatement::with_params(&sql, params);
            // Either CAS guard alone must hold: a 0-row write rolls the whole
            // transaction back, so rejected enables and routing conflicts cannot partially apply.
            let write = if guard_routing_policy || support_guard_required {
                DbTransactionStep::ExecuteChecked { statement, expected_affected_rows: 1 }
            } else {
                DbTransactionStep::Execute(statement)
            };
            let mut steps = vec![write];
            if updates_card {
                steps.push(self.card_template_upsert_step(id)?);
                if let Some(labels)=&patch.catalog_labels { steps.push(self.catalog_labels_step(id,labels)?); }
            }
            match self.db.plugin().transaction(steps).await {
                Ok(results) => match results.first() {
                    Some(DbTransactionStepResult::Executed(result)) => result.affected_rows,
                    _ => return Err(ServiceError::InternalError("Missing Group patch result".into())),
                },
                // The transaction has rolled back. Reuse the zero-row path
                // below to invalidate cache and distinguish deletion from CAS conflict.
                Err(DbError::ConditionFailed { .. })
                    if guard_routing_policy || support_guard_required =>
                    0,
                Err(error) => return Err(ServiceError::InternalError(error.to_string())),
            }
        };

        // Invalidate instead of reconstructing the row so hidden routing fields
        // changed concurrently are always reloaded from the authoritative store.
        self.cache.write().await.remove(id);
        if affected_rows == 0 && self.try_get(id).await?.is_none() {
            return Err(ServiceError::GroupNotFound(id.to_string()));
        }
        if affected_rows == 0 && support_guard_required {
            // The guarded UPDATE locked nothing: classify strictly from one
            // authoritative read instead of guessing between drift states.
            let current = self.load_group_from_mysql(id).await?;
            let eligible = current.as_ref().is_some_and(|group| {
                group.group_kind == bcs_service_api::GroupKind::Normal && group.visibility == "public"
            });
            if !eligible {
                return Err(ServiceError::InvalidOperation {
                    message: "support_a2a requires a public normal collaboration group".to_string(),
                    request_id: None,
                });
            }
            return Err(ServiceError::Conflict(format!(
                "Group '{id}' changed during support_a2a patch"
            )));
        }
        if affected_rows == 0 && guard_routing_policy {
            return Err(ServiceError::Conflict(format!(
                "Group '{id}' routing policy changed concurrently"
            )));
        }
        Ok(())
    }
}
