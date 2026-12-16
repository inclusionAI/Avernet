use bcs_db_api::{DbSqlFlavor, DbStatement, DbValue};
use bcs_service_api::{ServiceError, ServiceResult};
use bcs_service_api::port::repo::a2a_bot::GeneratedCardSource;
use bcs_service_api::bot_provider::BotConnectionMode;

use super::{error, DbA2aBotStore};

fn absent(value: Option<&str>) -> bool {
    value.is_none_or(|value| value.trim().is_empty())
}

impl DbA2aBotStore {
    pub(super) async fn read_generated_card_source(
        &self, provider_id: &str, bot_uuid: &str,
    ) -> ServiceResult<Option<GeneratedCardSource>> {
        // Both tables have unique (bot_uuid, env) keys: one bounded read, no
        // per-item follow-up lookup. Read legacy affiliation without repairing it.
        let (identity_match, binding_identity_match) = match self.flavor {
            DbSqlFlavor::Mysql => (
                "CAST(b.bot_uuid AS BINARY)=CAST(? AS BINARY)",
                "CAST(p.bot_uuid AS BINARY)=CAST(b.bot_uuid AS BINARY)",
            ),
            DbSqlFlavor::Sqlite => (
                "b.bot_uuid=? COLLATE BINARY", "p.bot_uuid=b.bot_uuid COLLATE BINARY",
            ),
        };
        let rows = self.db.query(DbStatement::with_params(format!(
            "SELECT b.bot_uuid,b.provider_id,b.provider_bot_ref,b.connection_mode,b.name,b.bot_info,b.agent_card_revision, \
             p.provider_id AS binding_provider_id,p.provider_bot_ref AS binding_provider_bot_ref \
             FROM bcs_bots b LEFT JOIN bcs_provider_bot_bindings p ON p.env=b.env AND p.bot_uuid=b.bot_uuid \
             AND {binding_identity_match} AND p.disabled=0 \
             WHERE b.bot_uuid=? AND b.env=? AND {identity_match} AND b.is_deleted=0 AND b.actor_kind='bot' LIMIT 1"
        ), vec![bot_uuid.into(),self.env.clone().into(),bot_uuid.into()]))
            .await.map_err(error)?;
        let Some(row) = rows.first() else { return Ok(None); };
        let stored_provider_id = row.get_string("provider_id").map_err(error)?;
        let stored_provider_bot_ref = row.get_string("provider_bot_ref").map_err(error)?;
        let stored_connection_mode = row.get_string("connection_mode").map_err(error)?;
        let binding_id = row.get_string("binding_provider_id").map_err(error)?;
        let binding_ref = row.get_string("binding_provider_bot_ref").map_err(error)?;
        let fallback = absent(stored_provider_id.as_deref());
        let (resolved_id, resolved_ref) = if fallback {
            // A populated canonical reference must agree; never assemble a new
            // affiliation from contradictory halves of two records.
            if !absent(stored_provider_bot_ref.as_deref()) && stored_provider_bot_ref != binding_ref {
                return Ok(None);
            }
            (binding_id.as_deref(), binding_ref.as_deref())
        } else {
            (stored_provider_id.as_deref(), stored_provider_bot_ref.as_deref())
        };
        let (Some(resolved_id), Some(resolved_ref)) = (resolved_id, resolved_ref) else { return Ok(None); };
        if resolved_id != provider_id || resolved_id.trim().is_empty() || resolved_ref.trim().is_empty() {
            return Ok(None);
        }
        let connection_mode = match stored_connection_mode.as_deref() {
            Some("plugin") => BotConnectionMode::Plugin,
            Some("gateway") => BotConnectionMode::Gateway,
            value if fallback && absent(value) => BotConnectionMode::Gateway,
            _ => return Ok(None),
        };
        if (fallback || connection_mode == BotConnectionMode::Gateway)
            && (binding_id.as_deref() != Some(resolved_id) || binding_ref.as_deref() != Some(resolved_ref)) {
            return Ok(None);
        }
        let required = |column| row.get_string(column).map_err(error)?.ok_or_else(||error(format!("missing {column}")));
        Ok(Some(GeneratedCardSource {
            bot_uuid: required("bot_uuid")?, provider_id: resolved_id.into(), provider_bot_ref: resolved_ref.into(),
            stored_provider_id, stored_provider_bot_ref, stored_connection_mode, connection_mode,
            name: required("name")?, bot_info: row.get_string("bot_info").map_err(error)?,
            revision: u64::try_from(row.get_i64("agent_card_revision").map_err(error)?
                .ok_or_else(||error("missing revision"))?).map_err(error)?,
        }))
    }

    pub(super) async fn store_generated_card(
        &self, source: &GeneratedCardSource, card: &serde_json::Value,
    ) -> ServiceResult<bool> {
        if !card.is_object() {
            return Err(ServiceError::InvalidOperation {message:"AgentCard must be an object".into(),request_id:None});
        }
        let revision = i64::try_from(source.revision).map_err(error)?;
        if revision == i64::MAX { return Err(error("AgentCard revision exhausted")); }
        let (name_match, info_match, provider_match, ref_match, identity_match, binding_match, mode_match) = match self.flavor {
            DbSqlFlavor::Mysql => (
                "CAST(name AS BINARY)=CAST(? AS BINARY)",
                "CAST(bot_info AS BINARY) <=> CAST(? AS BINARY)",
                "CAST(provider_id AS BINARY) <=> CAST(? AS BINARY)",
                "CAST(provider_bot_ref AS BINARY) <=> CAST(? AS BINARY)",
                "CAST(bot_uuid AS BINARY)=CAST(? AS BINARY)",
                "CAST(p.provider_id AS BINARY)=CAST(? AS BINARY) AND CAST(p.provider_bot_ref AS BINARY)=CAST(? AS BINARY) AND CAST(p.bot_uuid AS BINARY)=CAST(bcs_bots.bot_uuid AS BINARY)",
                "CAST(connection_mode AS BINARY) <=> CAST(? AS BINARY)",
            ),
            DbSqlFlavor::Sqlite => (
                "name=? COLLATE BINARY", "bot_info IS ? COLLATE BINARY",
                "provider_id IS ? COLLATE BINARY", "provider_bot_ref IS ? COLLATE BINARY",
                "bot_uuid=? COLLATE BINARY",
                "p.provider_id=? COLLATE BINARY AND p.provider_bot_ref=? COLLATE BINARY AND p.bot_uuid=bcs_bots.bot_uuid COLLATE BINARY",
                "connection_mode IS ? COLLATE BINARY",
            ),
        };
        // Fence raw nullable fields even when binding supplies the identity.
        // Only Card/revision change; no metadata or binding backfill is allowed.
        let mut sql = format!(
            "UPDATE bcs_bots SET agent_card=?,agent_card_revision=agent_card_revision+1 \
             WHERE bot_uuid=? AND env=? AND {provider_match} AND {ref_match} AND {identity_match} \
             AND {mode_match} AND is_deleted=0 AND actor_kind='bot' AND agent_card_revision=? \
             AND {name_match} AND {info_match}"
        );
        let mut params = vec![
            DbValue::from(serde_json::to_string(card).map_err(error)?),
            source.bot_uuid.as_str().into(), self.env.clone().into(),
            source.stored_provider_id.clone().into(), source.stored_provider_bot_ref.clone().into(),
            source.bot_uuid.as_str().into(),source.stored_connection_mode.clone().into(),
            revision.into(),source.name.as_str().into(),source.bot_info.clone().into(),
        ];
        if absent(source.stored_provider_id.as_deref()) || source.connection_mode == BotConnectionMode::Gateway {
            sql.push_str(&format!(" AND EXISTS (SELECT 1 FROM bcs_provider_bot_bindings p \
                WHERE p.bot_uuid=bcs_bots.bot_uuid AND p.env=bcs_bots.env AND {binding_match} AND p.disabled=0)"));
            params.extend([source.provider_id.as_str().into(),source.provider_bot_ref.as_str().into()]);
        }
        let result = self.db.execute(DbStatement::with_params(sql,params)).await.map_err(error)?;
        if result.affected_rows==0 { return Ok(false); }
        if let Some(registry)=self.registry.as_ref().and_then(std::sync::Weak::upgrade) {
            registry.invalidate_registry_metadata(&self.env,&source.bot_uuid).await;
        }
        Ok(true)
    }
}
