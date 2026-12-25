//! DB-backed channel repository implementations.
//!
//! Required tables (DDL is executed by deployment/migration tooling):
//!
//! ```sql
//! CREATE TABLE bcs_channel_bindings (
//!   id               VARCHAR(64) PRIMARY KEY,
//!   gmt_create       TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
//!   gmt_modified     TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
//!   channel_type     VARCHAR(32) NOT NULL,
//!   account_ref      VARCHAR(128) NOT NULL,
//!   target_json      TEXT NOT NULL,
//!   group_chat_scope VARCHAR(32) DEFAULT NULL,
//!   visibility       VARCHAR(32) NOT NULL,
//!   env              VARCHAR(32) NOT NULL,
//!   status           VARCHAR(16) NOT NULL,
//!   created_by       VARCHAR(256) DEFAULT NULL,
//!   config_json      TEXT NOT NULL,
//!   INDEX idx_channel_bindings_account (channel_type, account_ref, status)
//! );
//!
//! CREATE TABLE bcs_channel_conversations (
//!   binding_id           VARCHAR(64) NOT NULL,
//!   gmt_create           TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
//!   gmt_modified         TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
//!   im_conversation_id   VARCHAR(256) NOT NULL,
//!   im_conversation_type VARCHAR(16) NOT NULL,
//!   session_scope        VARCHAR(32) NOT NULL,
//!   im_user_id           VARCHAR(128) NOT NULL DEFAULT '',
//!   bcs_session_id       VARCHAR(128) NOT NULL,
//!   last_active_at       BIGINT NOT NULL,
//!   PRIMARY KEY (binding_id, im_conversation_id, session_scope, im_user_id),
//!   INDEX idx_channel_conversations_session (binding_id, bcs_session_id),
//!   INDEX idx_channel_conversations_bcs_session (bcs_session_id, binding_id)
//! );
//!
//! CREATE TABLE bcs_channel_im_participants (
//!   channel_type VARCHAR(32) NOT NULL,
//!   gmt_create   TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
//!   gmt_modified TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
//!   account_ref  VARCHAR(128) NOT NULL,
//!   im_user_id   VARCHAR(128) NOT NULL,
//!   actor_id     VARCHAR(256) NOT NULL,
//!   display_name VARCHAR(256) DEFAULT NULL,
//!   PRIMARY KEY (channel_type, account_ref, im_user_id),
//! );
//!
//! CREATE TABLE bcs_human_input_requests (
//!   request_id             VARCHAR(512) PRIMARY KEY,
//!   gmt_create             TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
//!   gmt_modified           TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
//!   session_id             VARCHAR(128) NOT NULL,
//!   run_id                 VARCHAR(128) NOT NULL,
//!   node_id                VARCHAR(128) NOT NULL,
//!   binding_id             VARCHAR(64) NOT NULL,
//!   channel_type           VARCHAR(32) NOT NULL,
//!   account_ref            VARCHAR(128) NOT NULL,
//!   notification_mode      VARCHAR(32) NOT NULL,
//!   reply_scope_key        VARCHAR(768) NOT NULL,
//!   active_slot_key        VARCHAR(768) DEFAULT NULL,
//!   assignee_actor_id      VARCHAR(256) NOT NULL,
//!   im_conversation_id     VARCHAR(256) NOT NULL,
//!   im_conversation_type   VARCHAR(16) NOT NULL,
//!   im_user_id             VARCHAR(128) DEFAULT NULL,
//!   node_display_name      VARCHAR(256) NOT NULL,
//!   notification_text      TEXT NOT NULL,
//!   deadline_ms            BIGINT NOT NULL,
//!   status                 VARCHAR(32) NOT NULL,
//!   provider_message_ref   VARCHAR(256) DEFAULT NULL,
//!   delivery_attempts      BIGINT NOT NULL DEFAULT 0,
//!   last_delivery_error    TEXT DEFAULT NULL,
//!   created_at             TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
//!   activated_at           BIGINT DEFAULT NULL,
//!   responded_at           BIGINT DEFAULT NULL,
//!   UNIQUE KEY uk_human_input_active_slot (active_slot_key),
//!   INDEX idx_human_input_scope_status (reply_scope_key, status, deadline_ms, created_at),
//!   INDEX idx_human_input_run_node (run_id, node_id)
//! );
//! ```
//!
//! The deployment side executes DDL; this module owns only SQL DML and
//! row-to-domain mapping for the channel repository ports.

use std::sync::Arc;

use async_trait::async_trait;
use tracing::warn;

use bcs_db_api::{DbError, DbPlugin, DbRow, DbSqlFlavor, DbStatement, DbValue};
use bcs_domain::{
    BindingStatus, BindingTarget, ChannelBinding, ChannelType, ConversationSessionMap,
    GroupChatScope, HumanInputNotificationMode, HumanInputRequest, HumanInputRequestStatus,
    ImParticipantMap, SessionScope, Visibility,
};
use bcs_service_api::port::repo::{
    ChannelBindingRepoPort, ConversationSessionRepoPort, HumanInputEnqueueDisposition,
    HumanInputRequestRepoPort, ImParticipantRepoPort,
};
use bcs_service_api::{ServiceError, ServiceResult};

pub type ChannelSqlFlavor = DbSqlFlavor;

pub struct DbChannelBindingStore {
    db: Arc<dyn DbPlugin>,
    flavor: ChannelSqlFlavor,
    env: String,
}

impl DbChannelBindingStore {
    pub fn new(
        db: Arc<dyn DbPlugin>,
        flavor: ChannelSqlFlavor,
        env: impl Into<String>,
    ) -> Self {
        Self {
            db,
            flavor,
            env: env.into(),
        }
    }

    pub fn mysql(db: Arc<dyn DbPlugin>, env: impl Into<String>) -> Self {
        Self::new(db, ChannelSqlFlavor::Mysql, env)
    }

    pub fn sqlite(db: Arc<dyn DbPlugin>, env: impl Into<String>) -> Self {
        Self::new(db, ChannelSqlFlavor::Sqlite, env)
    }

    pub fn flavor(&self) -> ChannelSqlFlavor {
        self.flavor
    }

    async fn execute(&self, operation: &'static str, statement: DbStatement) -> ServiceResult<u64> {
        self.db
            .execute(statement)
            .await
            .map(|result| result.affected_rows)
            .map_err(|err| service_db_error(operation, err))
    }

    async fn query(
        &self,
        operation: &'static str,
        statement: DbStatement,
    ) -> ServiceResult<Vec<DbRow>> {
        self.db
            .query(statement)
            .await
            .map_err(|err| service_db_error(operation, err))
    }
}

#[async_trait]
impl ChannelBindingRepoPort for DbChannelBindingStore {
    async fn create(&self, binding: ChannelBinding) -> ServiceResult<()> {
        // 以下为安全注释COSEC：拒绝跨环境写入，避免调用方绕过 repository 的环境隔离。
        if binding.env != self.env {
            return Err(ServiceError::InternalError(format!(
                "channel binding env '{}' does not match repository env '{}'",
                binding.env, self.env
            )));
        }
        let target_json = serde_json::to_string(&binding.target)?;
        let config_json = serde_json::to_string(&binding.config)?;

        self.execute(
            "create_binding",
            DbStatement::with_params(
                "INSERT INTO bcs_channel_bindings \
                 (id, channel_type, account_ref, target_json, group_chat_scope, \
                  visibility, env, status, created_by, config_json) \
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                vec![
                    DbValue::from(binding.id.as_str()),
                    DbValue::from(binding.channel_type.as_str()),
                    DbValue::from(binding.account_ref.as_str()),
                    DbValue::from(target_json),
                    DbValue::from(binding.group_chat_scope.map(group_chat_scope_to_str)),
                    DbValue::from(visibility_to_str(binding.outbound_visibility)),
                    DbValue::from(binding.env.as_str()),
                    DbValue::from(binding_status_to_str(binding.status)),
                    DbValue::from(binding.created_by.as_deref()),
                    DbValue::from(config_json),
                ],
            ),
        )
        .await?;
        Ok(())
    }

    async fn get(&self, id: &str) -> ServiceResult<Option<ChannelBinding>> {
        let rows = self
            .query(
                "get_binding",
                DbStatement::with_params(
                    "SELECT id, channel_type, account_ref, target_json, group_chat_scope, \
                     visibility, env, status, created_by, config_json \
                     FROM bcs_channel_bindings WHERE id = ? AND env = ? LIMIT 1",
                    vec![DbValue::from(id), DbValue::from(self.env.as_str())],
                ),
            )
            .await?;

        match rows.first() {
            Some(row) => row_to_binding(row).map(Some),
            None => Ok(None),
        }
    }

    async fn find_active_by_account(
        &self,
        channel_type: ChannelType,
        account_ref: &str,
    ) -> ServiceResult<Option<ChannelBinding>> {
        let rows = self
            .query(
                "find_active_binding_by_account",
                DbStatement::with_params(
                    "SELECT id, channel_type, account_ref, target_json, group_chat_scope, \
                     visibility, env, status, created_by, config_json \
                     FROM bcs_channel_bindings \
                     WHERE env = ? AND channel_type = ? AND account_ref = ? \
                       AND status = 'active' \
                     LIMIT 1",
                    vec![
                        DbValue::from(self.env.as_str()),
                        DbValue::from(channel_type.as_str()),
                        DbValue::from(account_ref),
                    ],
                ),
            )
            .await?;

        match rows.first() {
            Some(row) => row_to_binding(row).map(Some),
            None => Ok(None),
        }
    }

    async fn list(&self) -> ServiceResult<Vec<ChannelBinding>> {
        let rows = self
            .query(
                "list_bindings",
                DbStatement::with_params(
                    "SELECT id, channel_type, account_ref, target_json, group_chat_scope, \
                     visibility, env, status, created_by, config_json \
                     FROM bcs_channel_bindings WHERE env = ? ORDER BY id",
                    vec![DbValue::from(self.env.as_str())],
                ),
            )
            .await?;
        rows.iter().map(row_to_binding).collect()
    }

    async fn list_by_target(
        &self,
        target: &BindingTarget,
        channel_type: Option<&str>,
    ) -> ServiceResult<Vec<ChannelBinding>> {
        let target_json = serde_json::to_string(target)?;
        let statement = match channel_type {
            Some(channel_type) => DbStatement::with_params(
                "SELECT id, channel_type, account_ref, target_json, group_chat_scope, \
                 visibility, env, status, created_by, config_json \
                 FROM bcs_channel_bindings \
                 WHERE env = ? AND target_json = ? AND channel_type = ? ORDER BY id",
                vec![
                    DbValue::from(self.env.as_str()),
                    DbValue::from(target_json),
                    DbValue::from(channel_type),
                ],
            ),
            None => DbStatement::with_params(
                "SELECT id, channel_type, account_ref, target_json, group_chat_scope, \
                 visibility, env, status, created_by, config_json \
                 FROM bcs_channel_bindings \
                 WHERE env = ? AND target_json = ? ORDER BY id",
                vec![
                    DbValue::from(self.env.as_str()),
                    DbValue::from(target_json),
                ],
            ),
        };
        let rows = self.query("list_bindings_by_target", statement).await?;
        rows.iter().map(row_to_binding).collect()
    }

    async fn delete_by_target(&self, target: &BindingTarget) -> ServiceResult<u64> {
        let target_json = serde_json::to_string(target)?;
        // 以下为安全注释COSEC：删除范围固定为 repository env，禁止调用方选择其他环境。
        self.execute(
            "delete_bindings_by_target",
            DbStatement::with_params(
                "DELETE FROM bcs_channel_bindings WHERE target_json = ? AND env = ?",
                vec![
                    DbValue::from(target_json),
                    DbValue::from(self.env.as_str()),
                ],
            ),
        )
        .await
    }

    async fn set_status(&self, id: &str, active: bool) -> ServiceResult<()> {
        let status = if active {
            BindingStatus::Active
        } else {
            BindingStatus::Disabled
        };
        self.execute(
            "set_binding_status",
            DbStatement::with_params(
                format!(
                    "UPDATE bcs_channel_bindings SET status = ?, {} WHERE id = ? AND env = ?",
                    self.flavor.set_modified_now()
                ),
                vec![
                    DbValue::from(binding_status_to_str(status)),
                    DbValue::from(id),
                    DbValue::from(self.env.as_str()),
                ],
            ),
        )
        .await?;
        Ok(())
    }

    async fn set_config(&self, id: &str, config: serde_json::Value) -> ServiceResult<()> {
        let config_json = serde_json::to_string(&config)?;
        self.execute(
            "set_binding_config",
            DbStatement::with_params(
                format!(
                    "UPDATE bcs_channel_bindings SET config_json = ?, {} WHERE id = ? AND env = ?",
                    self.flavor.set_modified_now()
                ),
                vec![
                    DbValue::from(config_json),
                    DbValue::from(id),
                    DbValue::from(self.env.as_str()),
                ],
            ),
        )
        .await?;
        Ok(())
    }

    async fn delete(&self, id: &str) -> ServiceResult<()> {
        self.execute(
            "delete_binding",
            DbStatement::with_params(
                "DELETE FROM bcs_channel_bindings WHERE id = ? AND env = ?",
                vec![DbValue::from(id), DbValue::from(self.env.as_str())],
            ),
        )
        .await?;
        Ok(())
    }
}

pub struct DbConversationSessionStore {
    db: Arc<dyn DbPlugin>,
    flavor: ChannelSqlFlavor,
}

impl DbConversationSessionStore {
    pub fn new(db: Arc<dyn DbPlugin>, flavor: ChannelSqlFlavor) -> Self {
        Self { db, flavor }
    }

    pub fn mysql(db: Arc<dyn DbPlugin>) -> Self {
        Self::new(db, ChannelSqlFlavor::Mysql)
    }

    pub fn sqlite(db: Arc<dyn DbPlugin>) -> Self {
        Self::new(db, ChannelSqlFlavor::Sqlite)
    }

    pub fn flavor(&self) -> ChannelSqlFlavor {
        self.flavor
    }

    async fn execute(&self, operation: &'static str, statement: DbStatement) -> ServiceResult<u64> {
        self.db
            .execute(statement)
            .await
            .map(|result| result.affected_rows)
            .map_err(|err| service_db_error(operation, err))
    }

    async fn query(
        &self,
        operation: &'static str,
        statement: DbStatement,
    ) -> ServiceResult<Vec<DbRow>> {
        self.db
            .query(statement)
            .await
            .map_err(|err| service_db_error(operation, err))
    }

    fn upsert_sql(&self) -> String {
        format!(
            "INSERT INTO bcs_channel_conversations \
             (binding_id, im_conversation_id, im_conversation_type, session_scope, \
              im_user_id, bcs_session_id, last_active_at) \
             VALUES (?, ?, ?, ?, ?, ?, ?) {}",
            self.flavor.on_conflict_update(
                &[
                    "binding_id",
                    "im_conversation_id",
                    "session_scope",
                    "im_user_id",
                ],
                &["im_conversation_type", "bcs_session_id", "last_active_at"],
                &[("gmt_modified", self.flavor.now())],
            )
        )
    }
}

const ROUTE_KEY: &str = "binding_id = ? AND im_conversation_id = ? AND session_scope = ? AND im_user_id = ?";

fn route_params(key: &ConversationSessionMap) -> Vec<DbValue> {
    vec![
        DbValue::from(key.binding_id.as_str()),
        DbValue::from(key.im_conversation_id.as_str()),
        DbValue::from(session_scope_to_str(key.session_scope)),
        DbValue::from(im_user_id_value(key.im_user_id.as_deref())),
    ]
}

#[async_trait]
impl ConversationSessionRepoPort for DbConversationSessionStore {
    async fn route(&self, key: &ConversationSessionMap) -> ServiceResult<Option<ConversationSessionMap>> {
        let rows = self.query("route", DbStatement::with_params(
            format!("SELECT * FROM bcs_channel_routes WHERE {ROUTE_KEY}"), route_params(key),
        )).await?;
        rows.first().map(row_to_conversation).transpose()
    }

    async fn route_for_session(&self, id: &str) -> ServiceResult<Option<ConversationSessionMap>> {
        let rows = self.query("route_for_session", DbStatement::with_params(
            "SELECT * FROM bcs_channel_routes WHERE bcs_session_id = ?", vec![DbValue::from(id)],
        )).await?;
        rows.first().map(row_to_conversation).transpose()
    }

    async fn switch_route(&self, key: &ConversationSessionMap, expected: Option<&str>, target: Option<&str>) -> ServiceResult<bool> {
        let mut params = route_params(key);
        let sql = match (expected, target) {
            (None, None) => return Ok(self.route(key).await?.is_none()),
            (None, Some(id)) => {
                params.extend([DbValue::from(key.im_conversation_type.as_str()), DbValue::from(id), DbValue::from(key.last_active_at)]);
                "INSERT INTO bcs_channel_routes (binding_id, im_conversation_id, session_scope, im_user_id, im_conversation_type, bcs_session_id, last_active_at) VALUES (?, ?, ?, ?, ?, ?, ?)".into()
            }
            (Some(old), Some(id)) => {
                params.push(DbValue::from(old));
                params.insert(0, DbValue::from(key.last_active_at));
                params.insert(0, DbValue::from(id));
                format!("UPDATE bcs_channel_routes SET bcs_session_id = ?, last_active_at = ? WHERE {ROUTE_KEY} AND bcs_session_id = ?")
            }
            (Some(old), None) => {
                params.push(DbValue::from(old));
                format!("DELETE FROM bcs_channel_routes WHERE {ROUTE_KEY} AND bcs_session_id = ?")
            }
        };
        match self.execute("switch_route", DbStatement::with_params(sql, params)).await {
            Ok(count) => Ok(count == 1),
            Err(error) => {
                // A concurrent insert or competing destination may have won a unique key.
                if let Some(id) = target {
                    if self.route_for_session(id).await?.is_some() || self.route(key).await?.is_some_and(|m| Some(m.bcs_session_id.as_str()) != expected) {
                        return Ok(false);
                    }
                }
                Err(error)
            }
        }
    }

    async fn get(
        &self,
        binding_id: &str,
        im_conversation_id: &str,
        session_scope: SessionScope,
        im_user_id: Option<&str>,
    ) -> ServiceResult<Option<ConversationSessionMap>> {
        let rows = self
            .query(
                "get_conversation",
                DbStatement::with_params(
                    "SELECT binding_id, im_conversation_id, im_conversation_type, \
                     session_scope, im_user_id, bcs_session_id, last_active_at \
                     FROM bcs_channel_conversations \
                     WHERE binding_id = ? AND im_conversation_id = ? \
                       AND session_scope = ? AND im_user_id = ? \
                     LIMIT 1",
                    vec![
                        DbValue::from(binding_id),
                        DbValue::from(im_conversation_id),
                        DbValue::from(session_scope_to_str(session_scope)),
                        DbValue::from(im_user_id_value(im_user_id)),
                    ],
                ),
            )
            .await?;

        match rows.first() {
            Some(row) => row_to_conversation(row).map(Some),
            None => Ok(None),
        }
    }

    async fn find_by_session(
        &self,
        binding_id: &str,
        bcs_session_id: &str,
    ) -> ServiceResult<Option<ConversationSessionMap>> {
        let rows = self
            .query(
                "find_conversation_by_session",
                DbStatement::with_params(
                    "SELECT binding_id, im_conversation_id, im_conversation_type, \
                     session_scope, im_user_id, bcs_session_id, last_active_at \
                     FROM bcs_channel_conversations \
                     WHERE binding_id = ? AND bcs_session_id = ? \
                     LIMIT 1",
                    vec![DbValue::from(binding_id), DbValue::from(bcs_session_id)],
                ),
            )
            .await?;

        match rows.first() {
            Some(row) => row_to_conversation(row).map(Some),
            None => Ok(None),
        }
    }

    async fn list_by_bcs_session(
        &self,
        bcs_session_id: &str,
    ) -> ServiceResult<Vec<ConversationSessionMap>> {
        let rows = self
            .query(
                "list_conversations_by_bcs_session",
                DbStatement::with_params(
                    "SELECT binding_id, im_conversation_id, im_conversation_type, \
                     session_scope, im_user_id, bcs_session_id, last_active_at \
                     FROM bcs_channel_conversations \
                     WHERE bcs_session_id = ? \
                     ORDER BY binding_id",
                    vec![DbValue::from(bcs_session_id)],
                ),
            )
            .await?;

        rows.iter().map(row_to_conversation).collect()
    }

    async fn list_by_binding(
        &self,
        binding_id: &str,
    ) -> ServiceResult<Vec<ConversationSessionMap>> {
        let rows = self
            .query(
                "list_conversations_by_binding",
                DbStatement::with_params(
                    "SELECT binding_id, im_conversation_id, im_conversation_type, \
                     session_scope, im_user_id, bcs_session_id, last_active_at \
                     FROM bcs_channel_conversations \
                     WHERE binding_id = ? \
                     ORDER BY im_conversation_id, session_scope, im_user_id",
                    vec![DbValue::from(binding_id)],
                ),
            )
            .await?;

        rows.iter().map(row_to_conversation).collect()
    }

    async fn upsert(&self, map: ConversationSessionMap) -> ServiceResult<()> {
        self.execute(
            "upsert_conversation",
            DbStatement::with_params(
                self.upsert_sql(),
                vec![
                    DbValue::from(map.binding_id.as_str()),
                    DbValue::from(map.im_conversation_id.as_str()),
                    DbValue::from(map.im_conversation_type.as_str()),
                    DbValue::from(session_scope_to_str(map.session_scope)),
                    DbValue::from(im_user_id_value(map.im_user_id.as_deref())),
                    DbValue::from(map.bcs_session_id.as_str()),
                    DbValue::from(map.last_active_at),
                ],
            ),
        )
        .await?;
        Ok(())
    }

    async fn delete_by_binding(&self, binding_id: &str) -> ServiceResult<u64> {
        self.execute("delete_routes", DbStatement::with_params(
            "DELETE FROM bcs_channel_routes WHERE binding_id = ?", vec![DbValue::from(binding_id)],
        )).await?;
        self.execute(
            "delete_conversations_by_binding",
            DbStatement::with_params(
                "DELETE FROM bcs_channel_conversations WHERE binding_id = ?",
                vec![DbValue::from(binding_id)],
            ),
        )
        .await
    }

    async fn delete_if_session(
        &self,
        binding_id: &str,
        im_conversation_id: &str,
        session_scope: SessionScope,
        im_user_id: Option<&str>,
        expected_bcs_session_id: &str,
    ) -> ServiceResult<bool> {
        let affected = self
            .execute(
                "delete_conversation_if_session",
                DbStatement::with_params(
                    "DELETE FROM bcs_channel_conversations \
                     WHERE binding_id = ? AND im_conversation_id = ? \
                       AND session_scope = ? AND im_user_id = ? \
                       AND bcs_session_id = ?",
                    vec![
                        DbValue::from(binding_id),
                        DbValue::from(im_conversation_id),
                        DbValue::from(session_scope_to_str(session_scope)),
                        DbValue::from(im_user_id_value(im_user_id)),
                        DbValue::from(expected_bcs_session_id),
                    ],
                ),
            )
            .await?;
        Ok(affected == 1)
    }
}

pub struct DbImParticipantStore {
    db: Arc<dyn DbPlugin>,
    flavor: ChannelSqlFlavor,
}

impl DbImParticipantStore {
    pub fn new(db: Arc<dyn DbPlugin>, flavor: ChannelSqlFlavor) -> Self {
        Self { db, flavor }
    }

    pub fn mysql(db: Arc<dyn DbPlugin>) -> Self {
        Self::new(db, ChannelSqlFlavor::Mysql)
    }

    pub fn sqlite(db: Arc<dyn DbPlugin>) -> Self {
        Self::new(db, ChannelSqlFlavor::Sqlite)
    }

    pub fn flavor(&self) -> ChannelSqlFlavor {
        self.flavor
    }

    async fn execute(&self, operation: &'static str, statement: DbStatement) -> ServiceResult<u64> {
        self.db
            .execute(statement)
            .await
            .map(|result| result.affected_rows)
            .map_err(|err| service_db_error(operation, err))
    }

    async fn query(
        &self,
        operation: &'static str,
        statement: DbStatement,
    ) -> ServiceResult<Vec<DbRow>> {
        self.db
            .query(statement)
            .await
            .map_err(|err| service_db_error(operation, err))
    }

    fn upsert_sql(&self) -> String {
        format!(
            "INSERT INTO bcs_channel_im_participants \
             (channel_type, account_ref, im_user_id, actor_id, display_name) \
             VALUES (?, ?, ?, ?, ?) {}",
            self.flavor.on_conflict_update(
                &["channel_type", "account_ref", "im_user_id"],
                &["actor_id", "display_name"],
                &[("gmt_modified", self.flavor.now())],
            )
        )
    }
}

#[async_trait]
impl ImParticipantRepoPort for DbImParticipantStore {
    async fn get(
        &self,
        channel_type: ChannelType,
        account_ref: &str,
        im_user_id: &str,
    ) -> ServiceResult<Option<ImParticipantMap>> {
        let rows = self
            .query(
                "get_participant",
                DbStatement::with_params(
                    "SELECT channel_type, account_ref, im_user_id, actor_id, display_name \
                     FROM bcs_channel_im_participants \
                     WHERE channel_type = ? AND account_ref = ? AND im_user_id = ? \
                     LIMIT 1",
                    vec![
                        DbValue::from(channel_type.as_str()),
                        DbValue::from(account_ref),
                        DbValue::from(im_user_id),
                    ],
                ),
            )
            .await?;

        match rows.first() {
            Some(row) => row_to_participant(row).map(Some),
            None => Ok(None),
        }
    }

    async fn upsert(&self, map: ImParticipantMap) -> ServiceResult<()> {
        self.execute(
            "upsert_participant",
            DbStatement::with_params(
                self.upsert_sql(),
                vec![
                    DbValue::from(map.channel_type.as_str()),
                    DbValue::from(map.account_ref.as_str()),
                    DbValue::from(map.im_user_id.as_str()),
                    DbValue::from(map.actor_id.as_str()),
                    DbValue::from(map.display_name.as_deref()),
                ],
            ),
        )
        .await?;
        Ok(())
    }
}

pub struct DbHumanInputRequestStore {
    db: Arc<dyn DbPlugin>,
    flavor: ChannelSqlFlavor,
}

impl DbHumanInputRequestStore {
    pub fn new(db: Arc<dyn DbPlugin>, flavor: ChannelSqlFlavor) -> Self {
        Self { db, flavor }
    }

    pub fn mysql(db: Arc<dyn DbPlugin>) -> Self {
        Self::new(db, ChannelSqlFlavor::Mysql)
    }

    pub fn sqlite(db: Arc<dyn DbPlugin>) -> Self {
        Self::new(db, ChannelSqlFlavor::Sqlite)
    }

    async fn execute(&self, operation: &'static str, statement: DbStatement) -> ServiceResult<u64> {
        self.db
            .execute(statement)
            .await
            .map(|result| result.affected_rows)
            .map_err(|err| service_db_error(operation, err))
    }

    async fn query(
        &self,
        operation: &'static str,
        statement: DbStatement,
    ) -> ServiceResult<Vec<DbRow>> {
        self.db
            .query(statement)
            .await
            .map_err(|err| service_db_error(operation, err))
    }

    async fn insert(
        &self,
        request: &HumanInputRequest,
        status: HumanInputRequestStatus,
        active_slot_key: Option<&str>,
    ) -> ServiceResult<()> {
        self.execute(
            "insert_human_input_request",
            DbStatement::with_params(
                "INSERT INTO bcs_human_input_requests (
                    request_id, session_id, run_id, node_id, binding_id, channel_type,
                    account_ref, notification_mode, reply_scope_key, active_slot_key,
                    assignee_actor_id, im_conversation_id, im_conversation_type, im_user_id,
                    node_display_name, notification_text, deadline_ms, status,
                    provider_message_ref, delivery_attempts, last_delivery_error,
                    activated_at, responded_at
                 ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                vec![
                    DbValue::from(request.request_id.as_str()),
                    DbValue::from(request.session_id.as_str()),
                    DbValue::from(request.run_id.as_str()),
                    DbValue::from(request.node_id.as_str()),
                    DbValue::from(request.binding_id.as_str()),
                    DbValue::from(request.channel_type.as_str()),
                    DbValue::from(request.account_ref.as_str()),
                    DbValue::from(human_input_notification_mode_to_str(
                        request.notification_mode,
                    )),
                    DbValue::from(request.reply_scope_key.as_str()),
                    DbValue::from(active_slot_key),
                    DbValue::from(request.assignee_actor_id.as_str()),
                    DbValue::from(request.im_conversation_id.as_str()),
                    DbValue::from(request.im_conversation_type.as_str()),
                    DbValue::from(request.im_user_id.as_deref()),
                    DbValue::from(request.node_display_name.as_str()),
                    DbValue::from(request.notification_text.as_str()),
                    DbValue::from(request.deadline_ms),
                    DbValue::from(human_input_request_status_to_str(status)),
                    DbValue::from(request.provider_message_ref.as_deref()),
                    DbValue::from(u64::from(request.delivery_attempts)),
                    DbValue::from(request.last_delivery_error.as_deref()),
                    optional_u64_value(request.activated_at),
                    optional_u64_value(request.responded_at),
                ],
            ),
        )
        .await?;
        Ok(())
    }

    async fn active_slot_exists(&self, reply_scope_key: &str) -> ServiceResult<bool> {
        let rows = self
            .query(
                "find_human_input_active_slot",
                DbStatement::with_params(
                    "SELECT request_id FROM bcs_human_input_requests \
                     WHERE active_slot_key = ? AND status IN ('notification_pending', 'notifying', 'active') LIMIT 1",
                    vec![DbValue::from(reply_scope_key)],
                ),
            )
            .await?;
        Ok(!rows.is_empty())
    }
}

#[async_trait]
impl HumanInputRequestRepoPort for DbHumanInputRequestStore {
    async fn enqueue(
        &self,
        request: HumanInputRequest,
    ) -> ServiceResult<HumanInputEnqueueDisposition> {
        if let Some(existing) = self.get(&request.request_id).await? {
            return Ok(if matches!(
                existing.status,
                HumanInputRequestStatus::NotificationPending | HumanInputRequestStatus::Notifying | HumanInputRequestStatus::Active
            ) {
                HumanInputEnqueueDisposition::Notifying
            } else {
                HumanInputEnqueueDisposition::Queued
            });
        }

        let first_error = match self
            .insert(
                &request,
                HumanInputRequestStatus::NotificationPending,
                Some(&request.reply_scope_key),
            )
            .await
        {
            Ok(()) => return Ok(HumanInputEnqueueDisposition::Notifying),
            Err(error) => error,
        };
        if let Some(existing) = self.get(&request.request_id).await? {
            return Ok(if matches!(
                existing.status,
                HumanInputRequestStatus::NotificationPending | HumanInputRequestStatus::Notifying | HumanInputRequestStatus::Active
            ) {
                HumanInputEnqueueDisposition::Notifying
            } else {
                HumanInputEnqueueDisposition::Queued
            });
        }
        if !self.active_slot_exists(&request.reply_scope_key).await? {
            return Err(first_error);
        }
        self.insert(&request, HumanInputRequestStatus::Queued, None)
            .await?;
        Ok(HumanInputEnqueueDisposition::Queued)
    }

    async fn get(&self, request_id: &str) -> ServiceResult<Option<HumanInputRequest>> {
        let rows = self
            .query(
                "get_human_input_request",
                DbStatement::with_params(
                    human_input_request_select_sql(
                        self.flavor,
                        "WHERE request_id = ? LIMIT 1",
                    ),
                    vec![DbValue::from(request_id)],
                ),
            )
            .await?;
        rows.first().map(row_to_human_input_request).transpose()
    }

    async fn list_by_run(&self, run_id: &str) -> ServiceResult<Vec<HumanInputRequest>> {
        let rows = self
            .query(
                "list_human_input_requests_by_run",
                DbStatement::with_params(
                    human_input_request_select_sql(
                        self.flavor,
                        "WHERE run_id = ? ORDER BY created_at, request_id",
                    ),
                    vec![DbValue::from(run_id)],
                ),
            )
            .await?;
        rows.iter().map(row_to_human_input_request).collect()
    }

    async fn find_active_by_scope(
        &self,
        reply_scope_key: &str,
    ) -> ServiceResult<Option<HumanInputRequest>> {
        let rows = self
            .query(
                "find_active_human_input_request",
                DbStatement::with_params(
                    human_input_request_select_sql(
                        self.flavor,
                        "WHERE reply_scope_key = ? AND status = 'active' LIMIT 1",
                    ),
                    vec![DbValue::from(reply_scope_key)],
                ),
            )
            .await?;
        rows.first().map(row_to_human_input_request).transpose()
    }

    async fn find_occupying_by_scope(&self, scope: &str) -> ServiceResult<Option<HumanInputRequest>> {
        let rows = self.query("find_human_input_queue_head", DbStatement::with_params(
            human_input_request_select_sql(self.flavor, "WHERE active_slot_key = ? LIMIT 1"), vec![DbValue::from(scope)],
        )).await?;
        rows.first().map(row_to_human_input_request).transpose()
    }

    async fn begin_notification(&self, request_id: &str, now_ms: u64) -> ServiceResult<bool> {
        Ok(self.execute("begin_human_input_notification", DbStatement::with_params(
            format!("UPDATE bcs_human_input_requests SET status = 'notifying', delivery_attempts = delivery_attempts + 1, {} WHERE request_id = ? AND status = 'notification_pending' AND deadline_ms > ? AND active_slot_key IS NOT NULL", self.flavor.set_modified_now()),
            vec![DbValue::from(request_id), DbValue::from(now_ms)],
        )).await? == 1)
    }

    async fn mark_active(
        &self,
        request_id: &str,
        provider_message_ref: Option<&str>,
        activated_at: u64,
    ) -> ServiceResult<bool> {
        let affected = self
            .execute(
                "mark_human_input_active",
                DbStatement::with_params(
                    format!(
                        "UPDATE bcs_human_input_requests \
                         SET status = 'active', provider_message_ref = ?, \
                             activated_at = ?, {} \
                         WHERE request_id = ? AND status = 'notifying' AND deadline_ms > ?",
                        self.flavor.set_modified_now()
                    ),
                    vec![
                        DbValue::from(provider_message_ref),
                        DbValue::from(activated_at),
                        DbValue::from(request_id),
                        DbValue::from(activated_at),
                    ],
                ),
            )
            .await?;
        Ok(affected == 1)
    }

    async fn mark_delivery_failed(
        &self,
        request_id: &str,
        error: &str,
    ) -> ServiceResult<bool> {
        let affected = self
            .execute(
                "mark_human_input_delivery_failed",
                DbStatement::with_params(
                    format!(
                        "UPDATE bcs_human_input_requests \
                         SET status = 'delivery_failed', active_slot_key = NULL, \
                             last_delivery_error = ?, {} \
                         WHERE request_id = ? AND status = 'notifying'",
                        self.flavor.set_modified_now()
                    ),
                    vec![DbValue::from(error), DbValue::from(request_id)],
                ),
            )
            .await?;
        Ok(affected == 1)
    }

    async fn mark_responded(
        &self,
        request_id: &str,
        responded_at: u64,
    ) -> ServiceResult<bool> {
        let affected = self
            .execute(
                "mark_human_input_responded",
                DbStatement::with_params(
                    format!(
                        "UPDATE bcs_human_input_requests \
                         SET status = 'responded', active_slot_key = NULL, responded_at = ?, {} \
                         WHERE request_id = ? AND status = 'active'",
                        self.flavor.set_modified_now()
                    ),
                    vec![DbValue::from(responded_at), DbValue::from(request_id)],
                ),
            )
            .await?;
        Ok(affected == 1)
    }

    async fn promote_next(
        &self,
        reply_scope_key: &str,
        now_ms: u64,
    ) -> ServiceResult<Option<HumanInputRequest>> {
        self.execute(
            "expire_queued_human_input_requests",
            DbStatement::with_params(
                format!(
                    "UPDATE bcs_human_input_requests \
                     SET status = 'expired', {} \
                     WHERE reply_scope_key = ? AND status = 'queued' AND deadline_ms <= ?",
                    self.flavor.set_modified_now()
                ),
                vec![DbValue::from(reply_scope_key), DbValue::from(now_ms)],
            ),
        )
        .await?;
        if self.active_slot_exists(reply_scope_key).await? {
            return Ok(None);
        }
        let rows = self
            .query(
                "select_next_human_input_request",
                DbStatement::with_params(
                    "SELECT request_id FROM bcs_human_input_requests \
                     WHERE reply_scope_key = ? AND status = 'queued' \
                     ORDER BY deadline_ms, created_at, request_id LIMIT 1",
                    vec![DbValue::from(reply_scope_key)],
                ),
            )
            .await?;
        let Some(request_id) = rows
            .first()
            .map(|row| required_string(row, "request_id"))
            .transpose()?
        else {
            return Ok(None);
        };
        let affected = self
            .execute(
                "promote_human_input_request",
                DbStatement::with_params(
                    format!(
                        "UPDATE bcs_human_input_requests \
                         SET status = 'notification_pending', active_slot_key = ?, {} \
                         WHERE request_id = ? AND status = 'queued'",
                        self.flavor.set_modified_now()
                    ),
                    vec![
                        DbValue::from(reply_scope_key),
                        DbValue::from(request_id.as_str()),
                    ],
                ),
            )
            .await?;
        if affected != 1 {
            return Ok(None);
        }
        self.get(&request_id).await
    }

    async fn count_queued(&self, reply_scope_key: &str) -> ServiceResult<usize> {
        let rows = self
            .query(
                "count_queued_human_input_requests",
                DbStatement::with_params(
                    "SELECT COUNT(*) AS queued_count FROM bcs_human_input_requests \
                     WHERE reply_scope_key = ? AND status = 'queued'",
                    vec![DbValue::from(reply_scope_key)],
                ),
            )
            .await?;
        let row = rows.first().ok_or_else(|| ServiceError::InternalError("missing HumanInput queue count".into()))?;
        usize::try_from(row_u64(row, "queued_count")?)
            .map_err(|_| ServiceError::InternalError("HumanInput queue count overflow".into()))
    }

    async fn close_for_run_node(
        &self,
        run_id: &str,
        node_id: &str,
        status: HumanInputRequestStatus,
    ) -> ServiceResult<u64> {
        if !matches!(
            status,
            HumanInputRequestStatus::Expired | HumanInputRequestStatus::Cancelled
        ) {
            return Err(ServiceError::InvalidOperation {
                message: "HumanInput request can only be closed as expired or cancelled"
                    .to_string(),
                request_id: None,
            });
        }
        self.execute(
            "close_human_input_request",
            DbStatement::with_params(
                format!(
                    "UPDATE bcs_human_input_requests \
                     SET status = ?, active_slot_key = NULL, {} \
                     WHERE run_id = ? AND node_id = ? \
                       AND status IN ('queued', 'notification_pending', 'notifying', 'active')",
                    self.flavor.set_modified_now()
                ),
                vec![
                    DbValue::from(human_input_request_status_to_str(status)),
                    DbValue::from(run_id),
                    DbValue::from(node_id),
                ],
            ),
        )
        .await
    }
}

fn human_input_request_select_sql(flavor: ChannelSqlFlavor, suffix: &str) -> String {
    let created_at = flavor.unix_ts("created_at");
    format!(
        "SELECT request_id, session_id, run_id, node_id, binding_id, channel_type, \
         account_ref, notification_mode, reply_scope_key, active_slot_key, \
         assignee_actor_id, im_conversation_id, im_conversation_type, im_user_id, \
         node_display_name, notification_text, deadline_ms, status, provider_message_ref, \
         delivery_attempts, last_delivery_error, ({created_at} * 1000) AS created_at, \
         activated_at, responded_at \
         FROM bcs_human_input_requests {suffix}"
    )
}

fn row_to_human_input_request(row: &DbRow) -> ServiceResult<HumanInputRequest> {
    let delivery_attempts = row_u64(row, "delivery_attempts")?;
    Ok(HumanInputRequest {
        request_id: required_string(row, "request_id")?,
        session_id: required_string(row, "session_id")?,
        run_id: required_string(row, "run_id")?,
        node_id: required_string(row, "node_id")?,
        binding_id: required_string(row, "binding_id")?,
        channel_type: required_string(row, "channel_type")?,
        account_ref: required_string(row, "account_ref")?,
        notification_mode: parse_human_input_notification_mode(&required_string(
            row,
            "notification_mode",
        )?)?,
        reply_scope_key: required_string(row, "reply_scope_key")?,
        active_slot_key: optional_string(row, "active_slot_key"),
        assignee_actor_id: required_string(row, "assignee_actor_id")?,
        im_conversation_id: required_string(row, "im_conversation_id")?,
        im_conversation_type: required_string(row, "im_conversation_type")?,
        im_user_id: optional_string(row, "im_user_id"),
        node_display_name: required_string(row, "node_display_name")?,
        notification_text: required_string(row, "notification_text")?,
        deadline_ms: row_u64(row, "deadline_ms")?,
        status: parse_human_input_request_status(&required_string(row, "status")?)?,
        provider_message_ref: optional_string(row, "provider_message_ref"),
        delivery_attempts: u32::try_from(delivery_attempts).map_err(|_| {
            ServiceError::InternalError(format!(
                "delivery_attempts exceeds u32: {delivery_attempts}"
            ))
        })?,
        last_delivery_error: optional_string(row, "last_delivery_error"),
        created_at: row_u64(row, "created_at")?,
        activated_at: optional_u64(row, "activated_at")?,
        responded_at: optional_u64(row, "responded_at")?,
    })
}

fn row_to_binding(row: &DbRow) -> ServiceResult<ChannelBinding> {
    let target_json = required_string(row, "target_json")?;
    let config_json = required_string(row, "config_json")?;

    Ok(ChannelBinding {
        id: required_string(row, "id")?,
        channel_type: required_string(row, "channel_type")?,
        account_ref: required_string(row, "account_ref")?,
        target: serde_json::from_str::<BindingTarget>(&target_json)?,
        group_chat_scope: parse_group_chat_scope(
            optional_string(row, "group_chat_scope").as_deref(),
        )?,
        outbound_visibility: parse_visibility(&required_string(row, "visibility")?)?,
        env: required_string(row, "env")?,
        status: parse_binding_status(&required_string(row, "status")?)?,
        created_by: optional_string(row, "created_by"),
        config: serde_json::from_str::<serde_json::Value>(&config_json)?,
    })
}

fn row_to_conversation(row: &DbRow) -> ServiceResult<ConversationSessionMap> {
    let im_user_id = optional_string(row, "im_user_id");
    Ok(ConversationSessionMap {
        binding_id: required_string(row, "binding_id")?,
        im_conversation_id: required_string(row, "im_conversation_id")?,
        im_conversation_type: required_string(row, "im_conversation_type")?,
        session_scope: parse_session_scope(&required_string(row, "session_scope")?)?,
        im_user_id: match im_user_id.as_deref() {
            Some("") | None => None,
            Some(value) => Some(value.to_string()),
        },
        bcs_session_id: required_string(row, "bcs_session_id")?,
        last_active_at: row_u64(row, "last_active_at")?,
    })
}

fn row_to_participant(row: &DbRow) -> ServiceResult<ImParticipantMap> {
    Ok(ImParticipantMap {
        channel_type: required_string(row, "channel_type")?,
        account_ref: required_string(row, "account_ref")?,
        im_user_id: required_string(row, "im_user_id")?,
        actor_id: required_string(row, "actor_id")?,
        display_name: optional_string(row, "display_name"),
    })
}

fn required_string(row: &DbRow, column: &'static str) -> ServiceResult<String> {
    row.get_string(column)
        .map_err(|err| service_db_error(column, err))?
        .ok_or_else(|| ServiceError::InternalError(format!("missing channel column {}", column)))
}

fn optional_string(row: &DbRow, column: &'static str) -> Option<String> {
    row.get_string(column).ok().flatten()
}

fn row_u64(row: &DbRow, column: &'static str) -> ServiceResult<u64> {
    let value = row
        .get_i64(column)
        .map_err(|err| service_db_error(column, err))?
        .ok_or_else(|| ServiceError::InternalError(format!("missing channel column {}", column)))?;
    u64::try_from(value).map_err(|_| {
        ServiceError::InternalError(format!(
            "channel column {} must be non-negative, got {}",
            column, value
        ))
    })
}

fn optional_u64(row: &DbRow, column: &'static str) -> ServiceResult<Option<u64>> {
    let Some(value) = row
        .get_i64(column)
        .map_err(|err| service_db_error(column, err))?
    else {
        return Ok(None);
    };
    u64::try_from(value).map(Some).map_err(|_| {
        ServiceError::InternalError(format!(
            "channel column {} must be non-negative, got {}",
            column, value
        ))
    })
}

fn optional_u64_value(value: Option<u64>) -> DbValue {
    value.map(DbValue::from).unwrap_or(DbValue::Null)
}

fn human_input_notification_mode_to_str(mode: HumanInputNotificationMode) -> &'static str {
    match mode {
        HumanInputNotificationMode::FixedGroup => "fixed_group",
        HumanInputNotificationMode::DirectAssignee => "direct_assignee",
    }
}

fn parse_human_input_notification_mode(value: &str) -> ServiceResult<HumanInputNotificationMode> {
    match value {
        "fixed_group" => Ok(HumanInputNotificationMode::FixedGroup),
        "direct_assignee" => Ok(HumanInputNotificationMode::DirectAssignee),
        other => Err(ServiceError::InternalError(format!(
            "unknown HumanInput notification mode {other}"
        ))),
    }
}

fn human_input_request_status_to_str(status: HumanInputRequestStatus) -> &'static str {
    match status {
        HumanInputRequestStatus::Queued => "queued",
        HumanInputRequestStatus::NotificationPending => "notification_pending",
        HumanInputRequestStatus::Notifying => "notifying",
        HumanInputRequestStatus::Active => "active",
        HumanInputRequestStatus::Responded => "responded",
        HumanInputRequestStatus::Expired => "expired",
        HumanInputRequestStatus::Cancelled => "cancelled",
        HumanInputRequestStatus::DeliveryFailed => "delivery_failed",
    }
}

fn parse_human_input_request_status(value: &str) -> ServiceResult<HumanInputRequestStatus> {
    match value {
        "queued" => Ok(HumanInputRequestStatus::Queued),
        "notification_pending" => Ok(HumanInputRequestStatus::NotificationPending),
        "notifying" => Ok(HumanInputRequestStatus::Notifying),
        "active" => Ok(HumanInputRequestStatus::Active),
        "responded" => Ok(HumanInputRequestStatus::Responded),
        "expired" => Ok(HumanInputRequestStatus::Expired),
        "cancelled" => Ok(HumanInputRequestStatus::Cancelled),
        "delivery_failed" => Ok(HumanInputRequestStatus::DeliveryFailed),
        other => Err(ServiceError::InternalError(format!(
            "unknown HumanInput request status {other}"
        ))),
    }
}

fn im_user_id_value(im_user_id: Option<&str>) -> &str {
    im_user_id.unwrap_or_default()
}

fn group_chat_scope_to_str(scope: GroupChatScope) -> &'static str {
    match scope {
        GroupChatScope::ConversationShared => "conversation_shared",
        GroupChatScope::PerSender => "per_sender",
    }
}

fn parse_group_chat_scope(value: Option<&str>) -> ServiceResult<Option<GroupChatScope>> {
    match value {
        Some("conversation_shared") => Ok(Some(GroupChatScope::ConversationShared)),
        Some("per_sender") => Ok(Some(GroupChatScope::PerSender)),
        Some(other) => Err(ServiceError::InternalError(format!(
            "unknown group_chat_scope {}",
            other
        ))),
        None => Ok(None),
    }
}

fn session_scope_to_str(scope: SessionScope) -> &'static str {
    match scope {
        SessionScope::Conversation => "conversation",
        SessionScope::PerSender => "per_sender",
    }
}

fn parse_session_scope(value: &str) -> ServiceResult<SessionScope> {
    match value {
        "conversation" => Ok(SessionScope::Conversation),
        "per_sender" => Ok(SessionScope::PerSender),
        _ => Err(ServiceError::InternalError(format!(
            "unknown session_scope {}",
            value
        ))),
    }
}

fn visibility_to_str(visibility: Visibility) -> &'static str {
    match visibility {
        Visibility::FullTranscript => "full_transcript",
        Visibility::LeadOnly => "lead_only",
    }
}

fn parse_visibility(value: &str) -> ServiceResult<Visibility> {
    match value {
        "full_transcript" => Ok(Visibility::FullTranscript),
        "lead_only" => Ok(Visibility::LeadOnly),
        _ => Err(ServiceError::InternalError(format!(
            "unknown visibility {}",
            value
        ))),
    }
}

fn binding_status_to_str(status: BindingStatus) -> &'static str {
    match status {
        BindingStatus::Active => "active",
        BindingStatus::Disabled => "disabled",
    }
}

fn parse_binding_status(value: &str) -> ServiceResult<BindingStatus> {
    match value {
        "active" => Ok(BindingStatus::Active),
        "disabled" => Ok(BindingStatus::Disabled),
        _ => Err(ServiceError::InternalError(format!(
            "unknown binding status {}",
            value
        ))),
    }
}

fn service_db_error(operation: &'static str, err: DbError) -> ServiceError {
    warn!(operation, error = %err, "channel db operation failed");
    ServiceError::InternalError(format!("channel db {}: {}", operation, err))
}

#[cfg(test)]
mod tests {
    use super::*;

    use bcs_db_api::{DbError, DbStatement};
    use bcs_db_local::LocalSqliteDbPlugin;
    use bcs_domain::{
        BindingStatus, BindingTarget, GroupChatScope, HumanInputNotificationMode,
        HumanInputRequest, HumanInputRequestStatus, Visibility,
    };

    fn test_db_error(operation: &'static str, err: DbError) -> ServiceError {
        ServiceError::InternalError(format!("test db {}: {}", operation, err))
    }

    async fn execute_schema(db: &LocalSqliteDbPlugin, sql: &'static str) -> ServiceResult<()> {
        db.execute(DbStatement::new(sql))
            .await
            .map(|_| ())
            .map_err(|err| test_db_error("schema", err))
    }

    async fn sqlite_db() -> ServiceResult<Arc<LocalSqliteDbPlugin>> {
        let db = LocalSqliteDbPlugin::new().map_err(|err| test_db_error("open sqlite", err))?;

        execute_schema(
            &db,
            "CREATE TABLE bcs_channel_bindings (
                id TEXT PRIMARY KEY,
                gmt_create TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                gmt_modified TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                channel_type TEXT NOT NULL,
                account_ref TEXT NOT NULL,
                target_json TEXT NOT NULL,
                group_chat_scope TEXT,
                visibility TEXT NOT NULL,
                env TEXT NOT NULL,
                status TEXT NOT NULL,
                created_by TEXT,
                config_json TEXT NOT NULL
            )",
        )
        .await?;
        execute_schema(
            &db,
            "CREATE TABLE bcs_channel_conversations (
                binding_id TEXT NOT NULL,
                gmt_create TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                gmt_modified TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                im_conversation_id TEXT NOT NULL,
                im_conversation_type TEXT NOT NULL,
                session_scope TEXT NOT NULL,
                im_user_id TEXT NOT NULL,
                bcs_session_id TEXT NOT NULL,
                last_active_at INTEGER NOT NULL,
                PRIMARY KEY (
                    binding_id,
                    im_conversation_id,
                    session_scope,
                    im_user_id
                )
            )",
        )
        .await?;
        execute_schema(
            &db,
            "CREATE TABLE bcs_channel_im_participants (
                channel_type TEXT NOT NULL,
                gmt_create TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                gmt_modified TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                account_ref TEXT NOT NULL,
                im_user_id TEXT NOT NULL,
                actor_id TEXT NOT NULL,
                display_name TEXT,
                PRIMARY KEY (channel_type, account_ref, im_user_id)
            )",
        )
        .await?;
        execute_schema(
            &db,
            "CREATE TABLE bcs_human_input_requests (
                request_id TEXT PRIMARY KEY,
                gmt_create TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                gmt_modified TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                session_id TEXT NOT NULL,
                run_id TEXT NOT NULL,
                node_id TEXT NOT NULL,
                binding_id TEXT NOT NULL,
                channel_type TEXT NOT NULL,
                account_ref TEXT NOT NULL,
                notification_mode TEXT NOT NULL,
                reply_scope_key TEXT NOT NULL,
                active_slot_key TEXT,
                assignee_actor_id TEXT NOT NULL,
                im_conversation_id TEXT NOT NULL,
                im_conversation_type TEXT NOT NULL,
                im_user_id TEXT,
                node_display_name TEXT NOT NULL,
                notification_text TEXT NOT NULL,
                deadline_ms INTEGER NOT NULL,
                status TEXT NOT NULL,
                provider_message_ref TEXT,
                delivery_attempts INTEGER NOT NULL DEFAULT 0,
                last_delivery_error TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                activated_at INTEGER,
                responded_at INTEGER
            )",
        )
        .await?;
        execute_schema(
            &db,
            "CREATE UNIQUE INDEX uk_human_input_active_slot
             ON bcs_human_input_requests(active_slot_key)",
        )
        .await?;

        execute_schema(&db, include_str!("../../../../migrations/sqlite/052_channel_routes.sql")).await?;
        Ok(Arc::new(db))
    }

    async fn sqlite_stores() -> ServiceResult<(
        Arc<dyn ChannelBindingRepoPort>,
        Arc<dyn ConversationSessionRepoPort>,
        Arc<dyn ImParticipantRepoPort>,
    )> {
        let db = sqlite_db().await?;
        let db_plugin: Arc<dyn DbPlugin> = db;

        Ok((
            Arc::new(DbChannelBindingStore::sqlite(db_plugin.clone(), "dev")),
            Arc::new(DbConversationSessionStore::sqlite(db_plugin.clone())),
            Arc::new(DbImParticipantStore::sqlite(db_plugin)),
        ))
    }

    fn binding() -> ChannelBinding {
        ChannelBinding {
            id: "binding_1".to_string(),
            channel_type: "dingtalk".to_string(),
            account_ref: "robot_1".to_string(),
            target: BindingTarget::Group {
                group_id: "group_1".to_string(),
            },
            group_chat_scope: Some(GroupChatScope::PerSender),
            outbound_visibility: Visibility::FullTranscript,
            env: "dev".to_string(),
            status: BindingStatus::Active,
            created_by: Some("creator".to_string()),
            config: serde_json::json!({
                "robot_code": "robot_1",
                "client_id": "client_1",
                "client_secret": "secret_1",
                "send_mode": {
                    "mode": "normal",
                    "message_type": "markdown"
                }
            }),
        }
    }

    fn conversation(
        session_scope: SessionScope,
        im_user_id: Option<&str>,
        bcs_session_id: &str,
        last_active_at: u64,
    ) -> ConversationSessionMap {
        ConversationSessionMap {
            binding_id: "binding_1".to_string(),
            im_conversation_id: "conversation_1".to_string(),
            im_conversation_type: "group".to_string(),
            session_scope,
            im_user_id: im_user_id.map(str::to_string),
            bcs_session_id: bcs_session_id.to_string(),
            last_active_at,
        }
    }

    fn participant(actor_id: &str, display_name: &str) -> ImParticipantMap {
        ImParticipantMap {
            channel_type: "dingtalk".to_string(),
            account_ref: "robot_1".to_string(),
            im_user_id: "staff_1".to_string(),
            actor_id: actor_id.to_string(),
            display_name: Some(display_name.to_string()),
        }
    }

    fn human_input_request(
        request_id: &str,
        reply_scope_key: &str,
        run_id: &str,
        node_id: &str,
        deadline_ms: u64,
        created_at: u64,
    ) -> HumanInputRequest {
        HumanInputRequest {
            request_id: request_id.to_string(),
            session_id: "session_1".to_string(),
            run_id: run_id.to_string(),
            node_id: node_id.to_string(),
            binding_id: "binding_1".to_string(),
            channel_type: "dingtalk".to_string(),
            account_ref: "robot_1".to_string(),
            notification_mode: HumanInputNotificationMode::FixedGroup,
            reply_scope_key: reply_scope_key.to_string(),
            active_slot_key: None,
            assignee_actor_id: "human_1".to_string(),
            im_conversation_id: "conversation_1".to_string(),
            im_conversation_type: "group".to_string(),
            im_user_id: None,
            node_display_name: "Review".to_string(),
            notification_text: "Please review".to_string(),
            deadline_ms,
            status: HumanInputRequestStatus::Queued,
            provider_message_ref: None,
            delivery_attempts: 0,
            last_delivery_error: None,
            created_at,
            activated_at: None,
            responded_at: None,
        }
    }

    #[tokio::test]
    async fn sqlite_binding_crud_round_trip() -> ServiceResult<()> {
        let (binding_repo, _, _) = sqlite_stores().await?;
        let binding = binding();

        binding_repo.create(binding.clone()).await?;

        let got = binding_repo.get("binding_1").await?;
        match got {
            Some(got) => {
                assert_eq!(got, binding);
                assert_eq!(got.group_chat_scope, Some(GroupChatScope::PerSender));
            }
            None => panic!("expected binding_1 after create"),
        }

        let active = binding_repo
            .find_active_by_account("dingtalk".to_string(), "robot_1")
            .await?;
        assert_eq!(
            active.as_ref().map(|binding| binding.id.as_str()),
            Some("binding_1")
        );

        binding_repo.set_status("binding_1", false).await?;

        let disabled_active = binding_repo
            .find_active_by_account("dingtalk".to_string(), "robot_1")
            .await?;
        assert_eq!(disabled_active, None);

        let listed = binding_repo.list().await?;
        assert_eq!(listed.len(), 1);
        assert_eq!(listed[0].id.as_str(), "binding_1");
        assert_eq!(listed[0].status, BindingStatus::Disabled);

        binding_repo.delete("binding_1").await?;
        assert_eq!(binding_repo.get("binding_1").await?, None);

        Ok(())
    }

    #[tokio::test]
    async fn sqlite_binding_list_by_target_filters_target_and_channel() -> ServiceResult<()> {
        let db = sqlite_db().await?;
        let db_plugin: Arc<dyn DbPlugin> = db;
        let binding_repo = DbChannelBindingStore::sqlite(db_plugin.clone(), "dev");
        let other_env_repo = DbChannelBindingStore::sqlite(db_plugin, "pre");

        let group_dingtalk = binding();
        binding_repo.create(group_dingtalk).await?;

        let mut group_other_channel = binding();
        group_other_channel.id = "binding_other_channel".to_string();
        group_other_channel.account_ref = "account_2".to_string();
        group_other_channel.channel_type = "test_im".to_string();
        binding_repo.create(group_other_channel).await?;

        let mut group_other_env = binding();
        group_other_env.id = "binding_other_env".to_string();
        group_other_env.account_ref = "account_pre".to_string();
        group_other_env.channel_type = "test_im".to_string();
        group_other_env.env = "pre".to_string();
        other_env_repo.create(group_other_env).await?;

        let mut other_group = binding();
        other_group.id = "binding_other_group".to_string();
        other_group.account_ref = "robot_2".to_string();
        other_group.target = BindingTarget::Group {
            group_id: "group_2".to_string(),
        };
        binding_repo.create(other_group).await?;

        let group_target = BindingTarget::Group {
            group_id: "group_1".to_string(),
        };
        let all_channels = binding_repo.list_by_target(&group_target, None).await?;
        assert_eq!(all_channels.len(), 2);

        let dingtalk = binding_repo
            .list_by_target(&group_target, Some("dingtalk"))
            .await?;
        assert_eq!(dingtalk.len(), 1);
        assert_eq!(dingtalk[0].id, "binding_1");

        assert_eq!(binding_repo.delete_by_target(&group_target).await?, 2);
        let remaining_group_bindings = binding_repo.list_by_target(&group_target, None).await?;
        assert!(remaining_group_bindings.is_empty());
        assert!(other_env_repo.get("binding_other_env").await?.is_some());
        assert!(binding_repo.get("binding_other_group").await?.is_some());

        Ok(())
    }

    #[tokio::test]
    async fn sqlite_binding_repo_isolates_environment_reads_and_writes() -> ServiceResult<()> {
        let db = sqlite_db().await?;
        let db_plugin: Arc<dyn DbPlugin> = db;
        let pre_repo = DbChannelBindingStore::sqlite(db_plugin.clone(), "pre");
        let prod_repo = DbChannelBindingStore::sqlite(db_plugin, "prod");

        let mut pre_binding = binding();
        pre_binding.id = "binding_pre".to_string();
        pre_binding.env = "pre".to_string();
        pre_repo.create(pre_binding).await?;

        let mut prod_binding = binding();
        prod_binding.id = "binding_prod".to_string();
        prod_binding.env = "prod".to_string();
        prod_repo.create(prod_binding.clone()).await?;

        let pre_items = pre_repo.list().await?;
        assert_eq!(pre_items.len(), 1);
        assert_eq!(pre_items[0].id, "binding_pre");
        assert_eq!(pre_repo.get("binding_prod").await?, None);

        let target = BindingTarget::Group {
            group_id: "group_1".to_string(),
        };
        let pre_target_items = pre_repo
            .list_by_target(&target, Some("dingtalk"))
            .await?;
        assert_eq!(pre_target_items.len(), 1);
        assert_eq!(pre_target_items[0].id, "binding_pre");

        let pre_active = pre_repo
            .find_active_by_account("dingtalk".to_string(), "robot_1")
            .await?;
        assert_eq!(
            pre_active.as_ref().map(|binding| binding.id.as_str()),
            Some("binding_pre")
        );

        pre_repo.set_status("binding_prod", false).await?;
        pre_repo
            .set_config("binding_prod", serde_json::json!({"changed": true}))
            .await?;
        pre_repo.delete("binding_prod").await?;

        let unchanged_prod = prod_repo
            .get("binding_prod")
            .await?
            .expect("prod binding must remain visible in prod");
        assert_eq!(unchanged_prod.status, BindingStatus::Active);
        assert_eq!(unchanged_prod.config, prod_binding.config);

        let mut mismatched = binding();
        mismatched.id = "binding_mismatched".to_string();
        mismatched.env = "prod".to_string();
        let error = pre_repo
            .create(mismatched)
            .await
            .expect_err("repository must reject a cross-environment write");
        assert!(error.to_string().contains("does not match repository env"));

        Ok(())
    }

    #[tokio::test]
    async fn sqlite_channel_tables_populate_audit_timestamps() -> ServiceResult<()> {
        let db = sqlite_db().await?;
        let db_plugin: Arc<dyn DbPlugin> = db;
        let binding_repo = DbChannelBindingStore::sqlite(db_plugin.clone(), "dev");
        let conversation_repo = DbConversationSessionStore::sqlite(db_plugin.clone());
        let participant_repo = DbImParticipantStore::sqlite(db_plugin.clone());

        binding_repo.create(binding()).await?;
        conversation_repo
            .upsert(conversation(
                SessionScope::Conversation,
                None,
                "session_1",
                100,
            ))
            .await?;
        participant_repo
            .upsert(participant("actor_1", "Alice"))
            .await?;

        for table in [
            "bcs_channel_bindings",
            "bcs_channel_conversations",
            "bcs_channel_im_participants",
        ] {
            let rows = db_plugin
                .query(DbStatement::new(format!(
                    "SELECT gmt_create, gmt_modified FROM {table} LIMIT 1"
                )))
                .await
                .map_err(|err| test_db_error("query audit timestamps", err))?;
            let row = rows.first().expect("expected audit timestamp row");
            assert!(
                row.get_string("gmt_create")
                    .map_err(|err| test_db_error("read gmt_create", err))?
                    .is_some()
            );
            assert!(
                row.get_string("gmt_modified")
                    .map_err(|err| test_db_error("read gmt_modified", err))?
                    .is_some()
            );
        }

        Ok(())
    }

    async fn query_string(
        db: &dyn DbPlugin,
        sql: impl Into<String>,
        column: &'static str,
    ) -> ServiceResult<String> {
        let rows = db
            .query(DbStatement::new(sql.into()))
            .await
            .map_err(|err| test_db_error("query string", err))?;
        rows.first()
            .expect("expected row")
            .get_string(column)
            .map_err(|err| test_db_error("read string", err))?
            .ok_or_else(|| ServiceError::InternalError(format!("missing {}", column)))
    }

    async fn force_old_modified(db: &dyn DbPlugin, table: &str) -> ServiceResult<()> {
        db.execute(DbStatement::new(format!(
            "UPDATE {table} SET gmt_modified = '2000-01-01 00:00:00'"
        )))
        .await
        .map(|_| ())
        .map_err(|err| test_db_error("force old modified", err))
    }

    #[tokio::test]
    async fn sqlite_write_paths_refresh_gmt_modified() -> ServiceResult<()> {
        let db = sqlite_db().await?;
        let db_plugin: Arc<dyn DbPlugin> = db;
        let binding_repo = DbChannelBindingStore::sqlite(db_plugin.clone(), "dev");
        let conversation_repo = DbConversationSessionStore::sqlite(db_plugin.clone());
        let participant_repo = DbImParticipantStore::sqlite(db_plugin.clone());

        binding_repo.create(binding()).await?;
        force_old_modified(db_plugin.as_ref(), "bcs_channel_bindings").await?;
        binding_repo.set_status("binding_1", false).await?;
        assert_ne!(
            query_string(
                db_plugin.as_ref(),
                "SELECT gmt_modified FROM bcs_channel_bindings WHERE id = 'binding_1'",
                "gmt_modified",
            )
            .await?,
            "2000-01-01 00:00:00"
        );

        force_old_modified(db_plugin.as_ref(), "bcs_channel_bindings").await?;
        binding_repo
            .set_config(
                "binding_1",
                serde_json::json!({"send_mode": {"mode": "normal"}}),
            )
            .await?;
        assert_ne!(
            query_string(
                db_plugin.as_ref(),
                "SELECT gmt_modified FROM bcs_channel_bindings WHERE id = 'binding_1'",
                "gmt_modified",
            )
            .await?,
            "2000-01-01 00:00:00"
        );

        conversation_repo
            .upsert(conversation(
                SessionScope::Conversation,
                None,
                "session_old",
                100,
            ))
            .await?;
        force_old_modified(db_plugin.as_ref(), "bcs_channel_conversations").await?;
        conversation_repo
            .upsert(conversation(
                SessionScope::Conversation,
                None,
                "session_new",
                200,
            ))
            .await?;
        assert_ne!(
            query_string(
                db_plugin.as_ref(),
                "SELECT gmt_modified FROM bcs_channel_conversations \
                 WHERE binding_id = 'binding_1' AND im_conversation_id = 'conversation_1'",
                "gmt_modified",
            )
            .await?,
            "2000-01-01 00:00:00"
        );

        participant_repo
            .upsert(participant("actor_1", "Alice"))
            .await?;
        force_old_modified(db_plugin.as_ref(), "bcs_channel_im_participants").await?;
        participant_repo
            .upsert(participant("actor_2", "Alice New"))
            .await?;
        assert_ne!(
            query_string(
                db_plugin.as_ref(),
                "SELECT gmt_modified FROM bcs_channel_im_participants \
                 WHERE channel_type = 'dingtalk' AND account_ref = 'robot_1' AND im_user_id = 'staff_1'",
                "gmt_modified",
            )
            .await?,
            "2000-01-01 00:00:00"
        );

        Ok(())
    }

    #[tokio::test]
    async fn route_cas_preserves_default_and_excludes_other_destinations() -> ServiceResult<()> {
        let (_, repo, _) = sqlite_stores().await?;
        let key = conversation(SessionScope::PerSender, Some("u1"), "original", 1);
        let other = conversation(SessionScope::PerSender, Some("u2"), "other", 2);
        repo.upsert(key.clone()).await?;
        assert!(repo.switch_route(&key, None, Some("a")).await?);
        assert!(!repo.switch_route(&other, None, Some("a")).await?);
        assert!(!repo.switch_route(&key, None, Some("b")).await?);
        assert!(repo.switch_route(&key, Some("a"), Some("b")).await?);
        assert!(!repo.switch_route(&key, Some("a"), None).await?);
        assert_eq!(repo.route_for_session("b").await?, repo.route(&key).await?);
        assert!(repo.switch_route(&key, Some("b"), None).await?);
        assert!(repo.route(&key).await?.is_none());
        assert_eq!(repo.list_by_bcs_session("original").await?, vec![key.clone()]);
        assert!(repo.switch_route(&other, None, Some("b")).await?);
        repo.delete_by_binding(&key.binding_id).await?;
        assert!(repo.route_for_session("b").await?.is_none());
        Ok(())
    }

    #[tokio::test]
    async fn sqlite_conversation_upsert_and_find_by_session() -> ServiceResult<()> {
        let (_, conversation_repo, _) = sqlite_stores().await?;

        conversation_repo
            .upsert(conversation(
                SessionScope::Conversation,
                None,
                "session_old",
                100,
            ))
            .await?;
        conversation_repo
            .upsert(conversation(
                SessionScope::Conversation,
                None,
                "session_new",
                200,
            ))
            .await?;

        let shared = conversation_repo
            .get(
                "binding_1",
                "conversation_1",
                SessionScope::Conversation,
                None,
            )
            .await?;
        match shared {
            Some(shared) => {
                assert_eq!(shared.bcs_session_id, "session_new");
                assert_eq!(shared.im_user_id, None);
                assert_eq!(shared.last_active_at, 200);
            }
            None => panic!("expected shared conversation mapping"),
        }

        conversation_repo
            .upsert(conversation(
                SessionScope::PerSender,
                Some("staff_1"),
                "session_sender",
                300,
            ))
            .await?;

        let per_sender = conversation_repo
            .get(
                "binding_1",
                "conversation_1",
                SessionScope::PerSender,
                Some("staff_1"),
            )
            .await?;
        match per_sender {
            Some(per_sender) => assert_eq!(per_sender.bcs_session_id, "session_sender"),
            None => panic!("expected per-sender conversation mapping"),
        }

        let by_session = conversation_repo
            .find_by_session("binding_1", "session_sender")
            .await?;
        match by_session {
            Some(by_session) => {
                assert_eq!(by_session.session_scope, SessionScope::PerSender);
                assert_eq!(by_session.im_user_id.as_deref(), Some("staff_1"));
            }
            None => panic!("expected find_by_session result"),
        }
        let by_bcs_session = conversation_repo
            .list_by_bcs_session("session_sender")
            .await?;
        assert_eq!(by_bcs_session.len(), 1);
        assert_eq!(by_bcs_session[0].binding_id, "binding_1");
        assert_eq!(by_bcs_session[0].session_scope, SessionScope::PerSender);

        let mut other_binding = conversation(
            SessionScope::Conversation,
            None,
            "session_other_binding",
            400,
        );
        other_binding.binding_id = "binding_2".to_string();
        conversation_repo.upsert(other_binding).await?;

        assert_eq!(conversation_repo.list_by_binding("binding_1").await?.len(), 2);
        assert_eq!(conversation_repo.delete_by_binding("binding_1").await?, 2);
        assert!(conversation_repo.list_by_binding("binding_1").await?.is_empty());
        assert_eq!(conversation_repo.list_by_binding("binding_2").await?.len(), 1);

        Ok(())
    }

    #[tokio::test]
    async fn sqlite_participant_upsert_round_trip() -> ServiceResult<()> {
        let (_, _, participant_repo) = sqlite_stores().await?;

        participant_repo
            .upsert(participant("actor_old", "Old Name"))
            .await?;
        participant_repo
            .upsert(participant("actor_new", "New Name"))
            .await?;

        let got = participant_repo
            .get("dingtalk".to_string(), "robot_1", "staff_1")
            .await?;
        match got {
            Some(got) => {
                assert_eq!(got.actor_id, "actor_new");
                assert_eq!(got.display_name.as_deref(), Some("New Name"));
            }
            None => panic!("expected participant mapping"),
        }

        Ok(())
    }

    #[tokio::test]
    async fn sqlite_human_input_requests_queue_activate_and_respond() -> ServiceResult<()> {
        let db = sqlite_db().await?;
        let repo = DbHumanInputRequestStore::sqlite(db);
        let first =
            human_input_request("request_1", "scope_1", "run_queue", "review_1", 1_000, 10);
        let mut second =
            human_input_request("request_2", "scope_1", "run_queue", "review_2", 2_000, 20);
        second.notification_mode = HumanInputNotificationMode::DirectAssignee;
        second.im_user_id = Some("staff_1".to_string());

        assert_eq!(
            repo.enqueue(first.clone()).await?,
            HumanInputEnqueueDisposition::Notifying
        );
        assert_eq!(
            repo.enqueue(first).await?,
            HumanInputEnqueueDisposition::Notifying
        );
        assert!(repo.begin_notification("request_1", 99).await?);
        assert!(repo.mark_active("request_1", Some("message_1"), 100).await?);
        assert!(!repo.mark_active("request_1", None, 101).await?);

        let active = repo
            .find_active_by_scope("scope_1")
            .await?
            .expect("active request");
        assert_eq!(active.request_id, "request_1");
        assert_eq!(active.status, HumanInputRequestStatus::Active);
        assert_eq!(active.provider_message_ref.as_deref(), Some("message_1"));
        assert_eq!(active.delivery_attempts, 1);
        assert_eq!(active.activated_at, Some(100));

        assert_eq!(
            repo.enqueue(second.clone()).await?,
            HumanInputEnqueueDisposition::Queued
        );
        assert_eq!(
            repo.enqueue(second).await?,
            HumanInputEnqueueDisposition::Queued
        );
        assert_eq!(repo.count_queued("scope_1").await?, 1);
        assert!(repo.promote_next("scope_1", 200).await?.is_none());

        let by_run = repo.list_by_run("run_queue").await?;
        assert_eq!(by_run.len(), 2);
        assert_eq!(
            by_run[1].notification_mode,
            HumanInputNotificationMode::DirectAssignee
        );
        assert_eq!(by_run[1].im_user_id.as_deref(), Some("staff_1"));

        assert!(repo.mark_responded("request_1", 300).await?);
        assert!(!repo.mark_responded("request_1", 301).await?);
        let responded = repo.get("request_1").await?.expect("responded request");
        assert_eq!(responded.status, HumanInputRequestStatus::Responded);
        assert_eq!(responded.responded_at, Some(300));

        let promoted = repo
            .promote_next("scope_1", 400)
            .await?
            .expect("queued request promoted");
        assert_eq!(promoted.request_id, "request_2");
        assert_eq!(promoted.status, HumanInputRequestStatus::NotificationPending);
        assert_eq!(promoted.active_slot_key.as_deref(), Some("scope_1"));

        Ok(())
    }

    #[tokio::test]
    async fn sqlite_human_input_requests_fail_expire_promote_and_close() -> ServiceResult<()> {
        let db = sqlite_db().await?;
        let repo = DbHumanInputRequestStore::sqlite(db);

        assert_eq!(
            repo.enqueue(human_input_request(
                "failed",
                "scope_failed",
                "run_failed",
                "review",
                1_000,
                10,
            ))
            .await?,
            HumanInputEnqueueDisposition::Notifying
        );
        assert!(repo.begin_notification("failed", 100).await?);
        assert!(
            repo.mark_delivery_failed("failed", "provider unavailable")
                .await?
        );
        assert!(
            !repo
                .mark_delivery_failed("failed", "provider unavailable")
                .await?
        );
        let failed = repo.get("failed").await?.expect("failed request");
        assert_eq!(failed.status, HumanInputRequestStatus::DeliveryFailed);
        assert_eq!(failed.delivery_attempts, 1);
        assert_eq!(
            failed.last_delivery_error.as_deref(),
            Some("provider unavailable")
        );

        let holder =
            human_input_request("holder", "scope_fifo", "run_holder", "review", 1_000, 10);
        let expired =
            human_input_request("expired", "scope_fifo", "run_expired", "review", 20, 20);
        let live = human_input_request("live", "scope_fifo", "run_live", "review", 200, 30);
        assert_eq!(
            repo.enqueue(holder).await?,
            HumanInputEnqueueDisposition::Notifying
        );
        assert_eq!(
            repo.enqueue(expired).await?,
            HumanInputEnqueueDisposition::Queued
        );
        assert_eq!(
            repo.enqueue(live).await?,
            HumanInputEnqueueDisposition::Queued
        );
        assert_eq!(repo.count_queued("scope_fifo").await?, 2);

        assert_eq!(
            repo.close_for_run_node(
                "run_holder",
                "review",
                HumanInputRequestStatus::Cancelled,
            )
            .await?,
            1
        );
        assert_eq!(
            repo.get("holder").await?.expect("cancelled holder").status,
            HumanInputRequestStatus::Cancelled
        );

        let promoted = repo
            .promote_next("scope_fifo", 50)
            .await?
            .expect("live request promoted");
        assert_eq!(promoted.request_id, "live");
        assert_eq!(
            repo.get("expired").await?.expect("expired request").status,
            HumanInputRequestStatus::Expired
        );
        assert_eq!(repo.count_queued("scope_fifo").await?, 0);

        assert_eq!(
            repo.close_for_run_node("run_live", "review", HumanInputRequestStatus::Expired)
                .await?,
            1
        );
        assert!(repo.promote_next("scope_fifo", 300).await?.is_none());

        let error = repo
            .close_for_run_node("run_live", "review", HumanInputRequestStatus::Responded)
            .await
            .expect_err("responded is not a valid close status");
        assert!(matches!(error, ServiceError::InvalidOperation { .. }));

        Ok(())
    }
}
