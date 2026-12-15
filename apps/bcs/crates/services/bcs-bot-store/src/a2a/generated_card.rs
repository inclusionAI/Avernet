use bcs_db_api::{DbSqlFlavor, DbStatement, DbValue};
use bcs_service_api::{ServiceError, ServiceResult};
use bcs_service_api::port::repo::a2a_bot::GeneratedCardSource;
use bcs_service_api::bot_provider::BotConnectionMode;

use super::{error, DbA2aBotStore};

impl DbA2aBotStore {
    pub(super) async fn read_generated_card_source(
        &self, provider_id: &str, bot_uuid: &str,
    ) -> ServiceResult<Option<GeneratedCardSource>> {
        // The unique (bot_uuid, env) index bounds this lookup to one Bot.
        // A2A-specific columns and credentials are intentionally not selected.
        let (provider_match, identity_match, binding_match, plugin_mode, gateway_mode) = match self.flavor {
            DbSqlFlavor::Mysql => (
                "CAST(b.provider_id AS BINARY)=CAST(? AS BINARY)",
                "CAST(b.bot_uuid AS BINARY)=CAST(? AS BINARY)",
                "CAST(p.provider_id AS BINARY)=CAST(b.provider_id AS BINARY) AND CAST(p.provider_bot_ref AS BINARY)=CAST(b.provider_bot_ref AS BINARY) AND CAST(p.bot_uuid AS BINARY)=CAST(b.bot_uuid AS BINARY)",
                "CAST(b.connection_mode AS BINARY)=CAST('plugin' AS BINARY)",
                "CAST(b.connection_mode AS BINARY)=CAST('gateway' AS BINARY)",
            ),
            DbSqlFlavor::Sqlite => (
                "b.provider_id=? COLLATE BINARY",
                "b.bot_uuid=? COLLATE BINARY",
                "p.provider_id=b.provider_id COLLATE BINARY AND p.provider_bot_ref=b.provider_bot_ref COLLATE BINARY AND p.bot_uuid=b.bot_uuid COLLATE BINARY",
                "b.connection_mode='plugin' COLLATE BINARY",
                "b.connection_mode='gateway' COLLATE BINARY",
            ),
        };
        let rows = self.db.query(DbStatement::with_params(format!(
            "SELECT b.bot_uuid,b.provider_id,b.provider_bot_ref,b.connection_mode,b.name,b.bot_info,b.agent_card_revision \
             FROM bcs_bots b WHERE b.bot_uuid=? AND b.env=? AND {provider_match} AND {identity_match} \
             AND b.provider_id IS NOT NULL AND TRIM(b.provider_id)<>'' AND b.provider_bot_ref IS NOT NULL AND TRIM(b.provider_bot_ref)<>'' \
             AND b.is_deleted=0 AND b.actor_kind='bot' \
             AND ({plugin_mode} OR ({gateway_mode} AND EXISTS \
                 (SELECT 1 FROM bcs_provider_bot_bindings p WHERE p.env=b.env AND p.bot_uuid=b.bot_uuid \
                  AND {binding_match} AND p.disabled=0))) LIMIT 1"
        ), vec![bot_uuid.into(),self.env.clone().into(),provider_id.into(),bot_uuid.into()]))
            .await.map_err(error)?;
        rows.first().map(|row| {
            let required = |column| row.get_string(column).map_err(error)?.ok_or_else(||error(format!("missing {column}")));
            Ok(GeneratedCardSource {
                bot_uuid: required("bot_uuid")?, provider_id: required("provider_id")?,
                provider_bot_ref: required("provider_bot_ref")?,
                connection_mode: required("connection_mode")?.parse::<BotConnectionMode>().map_err(error)?,
                name: required("name")?,
                bot_info: row.get_string("bot_info").map_err(error)?,
                revision: u64::try_from(row.get_i64("agent_card_revision").map_err(error)?
                    .ok_or_else(||error("missing revision"))?).map_err(error)?,
            })
        }).transpose()
    }

    pub(super) async fn store_generated_card(
        &self, source: &GeneratedCardSource, card: &serde_json::Value,
    ) -> ServiceResult<bool> {
        if !card.is_object() {
            return Err(ServiceError::InvalidOperation {message:"AgentCard must be an object".into(),request_id:None});
        }
        let revision = i64::try_from(source.revision).map_err(error)?;
        if revision == i64::MAX { return Err(error("AgentCard revision exhausted")); }
        let (name_match, info_match, provider_match, ref_match, identity_match, binding_match, mode_match, plugin_mode, gateway_mode) = match self.flavor {
            DbSqlFlavor::Mysql => (
                "CAST(name AS BINARY)=CAST(? AS BINARY)",
                "CAST(bot_info AS BINARY) <=> CAST(? AS BINARY)",
                "CAST(provider_id AS BINARY)=CAST(? AS BINARY)",
                "CAST(provider_bot_ref AS BINARY)=CAST(? AS BINARY)",
                "CAST(bot_uuid AS BINARY)=CAST(? AS BINARY)",
                "CAST(p.provider_id AS BINARY)=CAST(bcs_bots.provider_id AS BINARY) AND CAST(p.provider_bot_ref AS BINARY)=CAST(bcs_bots.provider_bot_ref AS BINARY) AND CAST(p.bot_uuid AS BINARY)=CAST(bcs_bots.bot_uuid AS BINARY)",
                "CAST(connection_mode AS BINARY)=CAST(? AS BINARY)",
                "CAST(connection_mode AS BINARY)=CAST('plugin' AS BINARY)",
                "CAST(connection_mode AS BINARY)=CAST('gateway' AS BINARY)",
            ),
            DbSqlFlavor::Sqlite => (
                "name=? COLLATE BINARY", "bot_info IS ? COLLATE BINARY",
                "provider_id=? COLLATE BINARY", "provider_bot_ref=? COLLATE BINARY",
                "bot_uuid=? COLLATE BINARY",
                "p.provider_id=bcs_bots.provider_id COLLATE BINARY AND p.provider_bot_ref=bcs_bots.provider_bot_ref COLLATE BINARY AND p.bot_uuid=bcs_bots.bot_uuid COLLATE BINARY",
                "connection_mode=? COLLATE BINARY",
                "connection_mode='plugin' COLLATE BINARY",
                "connection_mode='gateway' COLLATE BINARY",
            ),
        };
        // Gateway rechecks its active binding; Plugin uses the Bot metadata.
        // Only Card and its revision are assigned; profile, labels, status and URL survive.
        let sql = format!(
            "UPDATE bcs_bots SET agent_card=?,agent_card_revision=agent_card_revision+1 \
             WHERE bot_uuid=? AND env=? AND {provider_match} AND {ref_match} AND {identity_match} \
             AND {mode_match} AND is_deleted=0 AND actor_kind='bot' AND agent_card_revision=? \
             AND {name_match} AND {info_match} \
             AND ({plugin_mode} OR ({gateway_mode} AND EXISTS \
                 (SELECT 1 FROM bcs_provider_bot_bindings p WHERE p.bot_uuid=bcs_bots.bot_uuid \
                  AND p.env=bcs_bots.env AND {binding_match} AND p.disabled=0)))"
        );
        let result = self.db.execute(DbStatement::with_params(sql,vec![
            DbValue::from(serde_json::to_string(card).map_err(error)?),
            source.bot_uuid.as_str().into(), self.env.clone().into(),
            source.provider_id.as_str().into(), source.provider_bot_ref.as_str().into(),
            source.bot_uuid.as_str().into(),source.connection_mode.as_str().into(),revision.into(),source.name.as_str().into(),source.bot_info.clone().into(),
        ])).await.map_err(error)?;
        if result.affected_rows==0 { return Ok(false); }
        if let Some(registry)=self.registry.as_ref().and_then(std::sync::Weak::upgrade) {
            registry.invalidate_registry_metadata(&self.env,&source.bot_uuid).await;
        }
        Ok(true)
    }
}
