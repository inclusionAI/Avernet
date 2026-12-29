//! Authoritative Agent registration reads, independent of runtime caches.

use bcs_config::resolve_env_str as resolve_env;
use bcs_db_api::{DbValue as Value, db_get_column, db_get_column_opt};
use bcs_service_api::types::AgentBotRegistration;
use bcs_service_api::{ServiceError, ServiceResult};
use serde::Deserialize;

use super::PersistentBotRepo;

#[derive(Deserialize)]
struct PublicBotInfo {
    summary: Option<String>,
}

impl PersistentBotRepo {
    pub(super) async fn load_agent_registration(
        &self, agent_code: &str,
    ) -> ServiceResult<Option<AgentBotRegistration>> {
        if agent_code.trim().is_empty() {
            return Err(failure("Agent code must not be empty"));
        }
        // One read with a bounded result using the dedicated agent_code index.
        // Legacy binding metadata is a fallback for Bots not yet migrated to
        // affiliation fields. Disabled bindings/Bot status do not remove
        // persisted registration.
        let sql = "SELECT b.bot_uuid, b.agent_code AS matched_agent_code, \
                    b.name, b.bot_info, b.provider_id, b.provider_bot_ref, \
                    p.provider_id AS legacy_provider_id, p.provider_bot_ref AS legacy_provider_bot_ref \
             FROM bcs_bots b LEFT JOIN bcs_provider_bot_bindings p \
               ON p.bot_uuid = b.bot_uuid AND p.env = b.env \
             WHERE b.agent_code = ? \
               AND b.env = ? AND b.is_deleted = 0 \
               AND b.actor_kind = 'bot' LIMIT 2";
        let rows = self.db_query(
            sql, vec![Value::from(agent_code), Value::from(resolve_env())],
        ).await.map_err(|_| failure("Agent registration read failed"))?;
        let row = match rows.as_slice() {
            [] => return Ok(None),
            [row] => row,
            _ => return Err(ServiceError::Conflict("Agent registration is ambiguous".into())),
        };
        let stored_code: String = db_get_column(row, "matched_agent_code")
            .map_err(|_| failure("Invalid Agent registration identity"))?;
        if stored_code != agent_code {
            // Do not expose another identity through a case-insensitive DB
            // collation. The verifier's opaque identity must match exactly.
            return Err(failure("Agent registration identity mismatch"));
        }
        let bot_id: String = db_get_column(row, "bot_uuid")
            .map_err(|_| failure("Invalid Agent Bot id"))?;
        if bot_id.trim().is_empty() {
            return Err(failure("Invalid Agent Bot id"));
        }
        let name = db_get_column_opt(row, "name")
            .map_err(|_| failure("Invalid Agent Bot name"))?;
        let info: Option<String> = db_get_column_opt(row, "bot_info")
            .map_err(|_| failure("Invalid Agent Bot info"))?;
        let info = info.map(|value| serde_json::from_str::<PublicBotInfo>(&value))
            .transpose().map_err(|_| failure("Invalid Agent Bot info"))?;
        let summary = info.and_then(|info| info.summary);
        let mut provider_id: Option<String> = db_get_column_opt(row, "provider_id")
            .map_err(|_| failure("Invalid Agent Provider id"))?;
        let mut provider_bot_ref: Option<String> = db_get_column_opt(row, "provider_bot_ref")
            .map_err(|_| failure("Invalid Agent Provider reference"))?;
        if provider_id.is_none() && provider_bot_ref.is_none() {
            provider_id = db_get_column_opt(row, "legacy_provider_id")
                .map_err(|_| failure("Invalid legacy Agent Provider id"))?;
            provider_bot_ref = db_get_column_opt(row, "legacy_provider_bot_ref")
                .map_err(|_| failure("Invalid legacy Agent Provider reference"))?;
        }
        if provider_id.is_some() != provider_bot_ref.is_some()
            || provider_id.as_ref().is_some_and(|v| v.trim().is_empty())
            || provider_bot_ref.as_ref().is_some_and(|v| v.trim().is_empty())
        {
            return Err(failure("Incomplete Agent Provider affiliation"));
        }
        Ok(Some(AgentBotRegistration { bot_id, name, summary, provider_id, provider_bot_ref }))
    }
}

fn failure(message: &str) -> ServiceError {
    // Never forward driver/JSON errors that could include credentials.
    ServiceError::InternalError(message.into())
}
