//! SQL Provider tombstone reactivation with fresh credentials and authority.

use super::*;
use bcs_db_api::DbTransactionStep;
use bcs_edge_permission_store::bot_policy_sql::seed_statement;
use bcs_service_api::bot_provider::{BotConnectionMode, BotProviderRecord};
use bcs_service_api::port::repo::bot_provider::BotProviderRepoPort;
use bcs_service_api::types::bot_policy::{initial_usage, merge_policy};

fn sha256_hex(input: &str) -> String {
    use sha2::{Digest, Sha256};
    hex::encode(Sha256::digest(input.as_bytes()))
}

/// The policy step of a Provider reactivation.
enum PolicyRestore {
    /// No historical row: initialize exactly like a new registration.
    Seed,
    /// The retained tombstone row: reuse its id, bump revision and rebuild
    /// the object from the NEW registration's visibility (old keys never
    /// come back).
    Reactivate {
        id: i64,
        revision: i64,
        raw: String,
        digest: String,
    },
}

fn built_policy(visibility: &str) -> ServiceResult<(String, String)> {
    let raw = merge_policy(None, initial_usage(visibility))?
        .ok_or_else(|| ServiceError::InternalError("invalid bot_policy seed".into()))?;
    let digest = sha256_hex(&raw);
    Ok((raw, digest))
}

impl DbProviderStore {
    /// Read the SAME-KEY historical policy of a restorable tombstone.
    ///
    /// A residual ACTIVE row is never adopted (that would resurrect an old
    /// value); more than one retained row is corrupt state. Both refuse the
    /// whole transaction.
    async fn read_policy_restore(
        &self,
        env: &str,
        bot_id: &str,
        visibility: &str,
    ) -> ServiceResult<PolicyRestore> {
        let (sql, params) = match self.flavor {
            DbSqlFlavor::Sqlite => (
                "SELECT id, revision, status FROM permission_profiles \
                 WHERE env = ? AND bot_id = ? AND name = 'bot_policy' \
                   AND is_default = 0 ORDER BY id",
                vec![DbValue::from(env), DbValue::from(bot_id)],
            ),
            DbSqlFlavor::Mysql => (
                "SELECT id, revision, status FROM permission_profiles \
                 WHERE env = ? AND bot_id = ? \
                   AND CAST(env AS BINARY)=CAST(? AS BINARY) \
                   AND CAST(bot_id AS BINARY)=CAST(? AS BINARY) \
                   AND CAST(name AS BINARY)=CAST('bot_policy' AS BINARY) \
                   AND is_default = 0 ORDER BY id",
                vec![
                    DbValue::from(env),
                    DbValue::from(bot_id),
                    DbValue::from(env),
                    DbValue::from(bot_id),
                ],
            ),
        };
        let rows = self
            .db
            .query(DbStatement::with_params(sql, params))
            .await
            .map_err(bot_storage::storage_error)?;
        match rows.as_slice() {
            [] => Ok(PolicyRestore::Seed),
            [row] => {
                let status: String = bcs_db_api::db_get_column(row, "status")
                    .map_err(bot_storage::storage_error)?;
                if status != "deleted" {
                    return Err(ServiceError::Conflict(
                        "same-ID reactivation cannot adopt a residual active bot_policy"
                            .into(),
                    ));
                }
                let (raw, digest) = built_policy(visibility)?;
                Ok(PolicyRestore::Reactivate {
                    id: bcs_db_api::db_get_column(row, "id")
                        .map_err(bot_storage::storage_error)?,
                    revision: bcs_db_api::db_get_column(row, "revision")
                        .map_err(bot_storage::storage_error)?,
                    raw,
                    digest,
                })
            }
            _ => Err(ServiceError::Conflict(
                "multiple retained bot_policy rows block same-ID reactivation"
                    .into(),
            )),
        }
    }

    /// Conditional reactivation of the retained policy row: same id, active
    /// again only while it is STILL deleted at the observed revision.
    fn reactivate_policy_statement(
        &self,
        env: &str,
        bot_id: &str,
        id: i64,
        revision: i64,
        raw: &str,
        digest: &str,
    ) -> DbStatement {
        match self.flavor {
            DbSqlFlavor::Sqlite => DbStatement::with_params(
                "UPDATE permission_profiles \
                 SET status='active',rules_template=?,digest=?,\
                     revision=revision+1,updated_by='system',\
                     gmt_modified=CURRENT_TIMESTAMP \
                 WHERE id=? AND env=? AND bot_id=? AND name='bot_policy' \
                   AND is_default=0 AND status='deleted' AND revision=?",
                vec![
                    DbValue::from(raw),
                    DbValue::from(digest),
                    DbValue::from(id),
                    DbValue::from(env),
                    DbValue::from(bot_id),
                    DbValue::from(revision),
                ],
            ),
            DbSqlFlavor::Mysql => DbStatement::with_params(
                "UPDATE permission_profiles \
                 SET status='active',rules_template=?,digest=?,\
                     revision=revision+1,updated_by='system',\
                     gmt_modified=CURRENT_TIMESTAMP \
                 WHERE id=? AND env=? AND bot_id=? \
                   AND CAST(env AS BINARY)=CAST(? AS BINARY) \
                   AND CAST(bot_id AS BINARY)=CAST(? AS BINARY) \
                   AND CAST(name AS BINARY)=CAST('bot_policy' AS BINARY) \
                   AND is_default=0 \
                   AND CAST(status AS BINARY)=CAST('deleted' AS BINARY) \
                   AND revision=?",
                vec![
                    DbValue::from(raw),
                    DbValue::from(digest),
                    DbValue::from(id),
                    DbValue::from(env),
                    DbValue::from(bot_id),
                    DbValue::from(env),
                    DbValue::from(bot_id),
                    DbValue::from(revision),
                ],
            ),
        }
    }


    pub(crate) async fn restore_provider_bot_composite(
        &self,
        record: BotProviderRecord,
        capabilities: BotCapabilities,
        owner: &str,
        token: &str,
        initialization: &bcs_service_api::types::bot_authority::OwnershipInitialization,
        generated: Option<&serde_json::Value>,
    ) -> ServiceResult<()> {
        bot_storage::validate_record(&record)?;
        if owner.trim().is_empty() || token.is_empty() || owner.trim() != initialization.owner_user_id {
            return Err(ServiceError::InvalidOperation {
                message: "Bot owner and runtime credential are required".into(),
                request_id: None,
            });
        }
        let previous = self
            .get_provider_bot_by_ref(&record.provider_id, &record.provider_bot_ref)
            .await?;
        if let Some(previous) = previous {
            if !previous.is_deleted || previous.bot_uuid != record.bot_uuid {
                return Err(ServiceError::Conflict(
                    "Provider Bot is not a restorable tombstone".into(),
                ));
            }
        } else {
            // Legacy single-owner Gateway registrations have no Provider
            // metadata row. Their disabled binding identifies the tombstone;
            // the checked Bot update below still requires is_deleted = 1.
            self.get_binding_by_provider_ref(&record.provider_id, &record.provider_bot_ref)
                .await?
                .filter(|binding| binding.disabled && binding.bot_uuid == record.bot_uuid)
                .ok_or_else(|| ServiceError::Conflict(
                    "Provider Bot is not a restorable tombstone".into(),
                ))?;
        }
        if let Some(binding) = self.get_binding_by_bot_uuid(&record.bot_uuid).await? {
            if binding.provider_id != record.provider_id
                || binding.provider_bot_ref != record.provider_bot_ref
            {
                return Err(ServiceError::Conflict(
                    "gateway projection differs from Bot membership".into(),
                ));
            }
        }

        let env = resolve_env();
        crate::a2a::ensure_provider_name_available(
            self.db.as_ref(),
            self.flavor,
            &env,
            &record.provider_id,
            capabilities.name.as_deref().unwrap_or(&record.bot_uuid),
            Some(&record.bot_uuid),
        )
        .await?;
        let info = serde_json::to_string(&capabilities)
            .map_err(|_| ServiceError::InternalError("Bot capability serialization failed".into()))?;
        // Reactivation is a NEW registration for policy purposes: the old
        // value is never inherited. Pre-read only prepares the conditional
        // statement; the same-key deleted row is re-checked in-transaction.
        let policy_restore =
            self.read_policy_restore(&env, &record.bot_uuid, &capabilities.visibility)
                .await?;
        let mode = record.connection_mode.as_str();
        let mut steps = vec![DbTransactionStep::Execute(DbStatement::with_params(
            "DELETE FROM bcs_provider_bot_bindings \
             WHERE bot_uuid = ? AND env = ? AND provider_id = ? AND provider_bot_ref = ?",
            vec![
                record.bot_uuid.as_str().into(),
                env.as_str().into(),
                record.provider_id.as_str().into(),
                record.provider_bot_ref.as_str().into(),
            ],
        ))];
        // Keep the retirement lock order: binding first, then the physical Bot.
        if record.connection_mode == BotConnectionMode::Gateway {
            steps.push(DbTransactionStep::Execute(DbStatement::with_params(
                Self::insert_binding_sql(),
                vec![
                    record.bot_uuid.as_str().into(),
                    record.provider_id.as_str().into(),
                    record.provider_bot_ref.as_str().into(),
                    env.as_str().into(),
                    false.into(),
                    record.webhook_url.clone().into(),
                ],
            )));
        }
        steps.push(DbTransactionStep::ExecuteChecked {
            statement: DbStatement::with_params(
                "UPDATE bcs_bots SET name = ?, bot_info = ?, session_token = ?, created_by = ?, \
                 visibility = ?, agent_code = ?, provider_id = ?, provider_bot_ref = ?, \
                 connection_mode = ?, webhook_url = ?, is_deleted = 0, status = 'online', \
                 ownership_version = 1, updated_at = CURRENT_TIMESTAMP \
                 WHERE bot_uuid = ? AND env = ? AND is_deleted = 1",
                vec![
                    capabilities.name.as_deref().unwrap_or(&record.bot_uuid).into(),
                    info.into(),
                    token.into(),
                    owner.into(),
                    capabilities.visibility.as_str().into(),
                    capabilities.agent_code.clone().into(),
                    record.provider_id.as_str().into(),
                    record.provider_bot_ref.as_str().into(),
                    mode.into(),
                    record.webhook_url.clone().into(),
                    record.bot_uuid.as_str().into(),
                    env.as_str().into(),
                ],
            ),
            expected_affected_rows: 1,
        });
        // Rebuild the policy in the SAME registration transaction: reuse the
        // retained deleted row ID when present, otherwise seed from the new
        // registration's visibility. A mismatch (residual active row or a
        // changed revision) rolls the whole reactivation back.
        steps.push(DbTransactionStep::ExecuteChecked {
            statement: match &policy_restore {
                PolicyRestore::Seed => seed_statement(
                    self.flavor,
                    &env,
                    &[record.bot_uuid.clone()],
                ),
                PolicyRestore::Reactivate {
                    id,
                    revision,
                    raw,
                    digest,
                } => self.reactivate_policy_statement(
                    &env,
                    &record.bot_uuid,
                    *id,
                    *revision,
                    raw,
                    digest,
                ),
            },
            expected_affected_rows: 1,
        });
        if let Some(generated) = generated {
            steps.push(DbTransactionStep::ExecuteChecked {
                statement: DbStatement::with_params(
                    "UPDATE bcs_bots SET agent_card = ?, agent_card_revision = agent_card_revision + 1, gmt_modified = CURRENT_TIMESTAMP \
                     WHERE bot_uuid = ? AND env = ? AND provider_id = ? AND provider_bot_ref = ? AND is_deleted = 0 \
                     AND agent_card_revision < 9223372036854775807",
                    vec![serde_json::to_string(generated).map_err(|_| ServiceError::InternalError("Card serialization failed".into()))?.into(),
                        record.bot_uuid.as_str().into(), env.as_str().into(), record.provider_id.as_str().into(), record.provider_bot_ref.as_str().into()],
                ), expected_affected_rows: 1,
            });
        }
        // Retired edges cannot be revived with INSERT IGNORE. Start the new
        // owner/manager snapshot from a clean slate, retaining runtime edges.
        steps.push(DbTransactionStep::Execute(DbStatement::with_params(
            "DELETE FROM edge_grants WHERE env = ? AND to_id = ? \
             AND grant_kind IN ('owner', 'manager') AND grant_ref_id = 0 AND rules IS NULL",
            vec![env.as_str().into(), record.bot_uuid.as_str().into()],
        )));
        steps.push(DbTransactionStep::Execute(DbStatement::with_params(
            "DELETE FROM bot_ownership_transfers WHERE env = ? AND bot_id = ?",
            vec![env.as_str().into(), record.bot_uuid.as_str().into()],
        )));

        let human_session_token = uuid::Uuid::new_v4().to_string();
        let ownership_steps = crate::ownership::provider_ownership_authorization_steps(
            self.flavor,
            &env,
            &record.bot_uuid,
            &record.provider_id,
            initialization,
            &human_session_token,
            steps.len(),
        )?;
        steps.extend(ownership_steps.steps);
        steps.push(ownership_steps.final_guard);

        match self
            .db
            .transaction_with_options(steps, crate::ownership::transaction_options())
            .await
        {
            Ok(_) => {}
            Err(DbError::Timeout) => {
                return Err(ServiceError::InternalError(format!(
                    "{}: the Provider reactivation transaction exceeded the deadline; \
                     per contract it rolled back and the caller must not auto-retry",
                    bcs_service_api::application::v1::bot_authority::ERROR_BOT_TX_OUTCOME_UNCERTAIN
                )));
            }
            Err(error) => return Err(bot_storage::storage_error(error)),
        }
        self.bindings.invalidate(&format!("{env}:{}", record.bot_uuid));
        Ok(())
    }
}
