use super::{SqlChatRunRepo, parse_state};
use crate::gateway::{GatewayRoute, check_identity, conflict};
use async_trait::async_trait;
use bcs_db_api::{DbError, DbSqlFlavor, DbStatement, DbTransactionStep, DbValue};
use bcs_service_api::{
    ServiceError, ServiceResult, port::repo::chat_run::ChatGatewayRepoPort,
    types::a2a_delivery::A2aRunRecord,
};

fn storage(_: impl std::fmt::Display) -> ServiceError {
    ServiceError::InternalError("chat gateway persistence failed".into())
}

fn write_error(error: DbError) -> ServiceError {
    if matches!(error, DbError::ConditionFailed { .. }) || error.is_duplicate_key() {
        conflict()
    } else {
        storage(error)
    }
}

fn route_json(run: &A2aRunRecord, cancelled: bool) -> ServiceResult<DbValue> {
    let mut route = GatewayRoute::capture(run)?;
    route.cancelled = cancelled;
    Ok(serde_json::to_string(&route).map_err(storage)?.into())
}

impl SqlChatRunRepo {
    fn gateway_scope(&self, run: &A2aRunRecord) -> Vec<DbValue> {
        let mut params = vec![self.env.as_str().into(), run.run_id.as_str().into()];
        if self.flavor == DbSqlFlavor::Mysql {
            params.extend([self.env.as_str().into(), run.run_id.as_str().into()]);
        }
        params.extend([run.scope.session_id.as_str().into(), run.scope.bot_id.as_str().into()]);
        params
    }

    fn open_gateway_run(&self) -> &'static str {
        match self.flavor {
            DbSqlFlavor::Mysql => "env=? AND run_id=? AND BINARY env=? AND BINARY run_id=? \
                AND BINARY session_key=? AND BINARY bot_uuid=? AND state IN ('pending','submitted','running')",
            DbSqlFlavor::Sqlite => "env=? AND run_id=? AND session_key=? AND bot_uuid=? AND state IN ('pending','submitted','running')",
        }
    }
}

#[async_trait]
impl ChatGatewayRepoPort for SqlChatRunRepo {
    async fn gateway_run(&self, run_id: &str) -> ServiceResult<Option<A2aRunRecord>> {
        let rows = self.db.query(DbStatement::with_params(
            "SELECT r.env,r.run_id,r.session_key,r.bot_uuid,r.state,r.expires_at_ms,r.dist_route,r.dist_task_id,s.dist_session_id \
             FROM bcs_chat_runs r LEFT JOIN bcs_chat_dist_sessions s \
             ON s.env=r.env AND s.session_id=r.session_key AND s.bot_uuid=r.bot_uuid \
             WHERE r.env=? AND r.run_id=? AND r.dist_route IS NOT NULL",
            vec![self.env.as_str().into(), run_id.into()])).await.map_err(storage)?;
        let Some(row) = rows.first() else { return Ok(None); };
        let text = |key| row.get_string(key).map_err(storage)?.ok_or_else(conflict);
        if text("env")? != self.env || text("run_id")? != run_id { return Err(conflict()); }
        let route: GatewayRoute = serde_json::from_str(&text("dist_route")?).map_err(storage)?;
        let deadline = row.get_i64("expires_at_ms").map_err(storage)?.ok_or_else(conflict)?;
        route.restore(run_id, text("bot_uuid")?, text("session_key")?,
            parse_state(&text("state")?).ok_or_else(conflict)?, deadline.try_into().map_err(storage)?,
            row.get_string("dist_session_id").map_err(storage)?, row.get_string("dist_task_id").map_err(storage)?).map(Some)
    }

    async fn dist_session(&self, session: &str, bot: &str) -> ServiceResult<Option<String>> {
        let rows = self.db.query(DbStatement::with_params(
            "SELECT dist_session_id FROM bcs_chat_dist_sessions WHERE env=? AND session_id=? AND bot_uuid=?",
            vec![self.env.as_str().into(), session.into(), bot.into()])).await.map_err(storage)?;
        rows.first().map(|row| row.get_string("dist_session_id").map_err(storage)?.ok_or_else(conflict)).transpose()
    }

    async fn reserve_gateway(&self, run: &A2aRunRecord) -> ServiceResult<()> {
        let mut params = vec![route_json(run, false)?];
        params.extend(self.gateway_scope(run));
        params.extend([self.env.as_str().into(), run.scope.session_id.as_str().into(), run.scope.bot_id.as_str().into()]);
        let session_guard = if let Some(context) = &run.context_id {
            params.push(context.as_str().into());
            "EXISTS (SELECT 1 FROM bcs_chat_dist_sessions WHERE env=? AND session_id=? AND bot_uuid=? AND dist_session_id=?)"
        } else {
            "NOT EXISTS (SELECT 1 FROM bcs_chat_dist_sessions WHERE env=? AND session_id=? AND bot_uuid=?)"
        };
        let result = self.db.execute(DbStatement::with_params(format!(
            "UPDATE bcs_chat_runs SET dist_route=? WHERE {} AND dist_route IS NULL AND dist_task_id IS NULL AND {session_guard}",
            self.open_gateway_run()), params)).await.map_err(write_error)?;
        if result.affected_rows != 1 { return Err(conflict()); }
        Ok(())
    }

    async fn bind_gateway(&self, run: &A2aRunRecord, first_session: bool) -> ServiceResult<()> {
        let context = check_identity(run)?;
        let session_key = [self.env.as_str(), &run.scope.session_id, &run.scope.bot_id, context];
        if run.remote_task_id.is_none() {
            let mut params = session_key.map(DbValue::from).to_vec();
            params.extend(self.gateway_scope(run));
            params.push(route_json(run, false)?);
            let result = self.db.execute(DbStatement::with_params(format!(
                "{} INTO bcs_chat_dist_sessions (env,session_id,bot_uuid,dist_session_id) \
                 SELECT ?,?,?,? FROM bcs_chat_runs WHERE {} AND dist_route=? AND dist_task_id IS NULL",
                self.flavor.insert_or_ignore(), self.open_gateway_run()), params)).await.map_err(write_error)?;
            if result.affected_rows == 1 { return Ok(()); }
            return self.verify_binding(run).await;
        }
        let mut params = vec![run.remote_task_id.as_deref().into()];
        params.extend(self.gateway_scope(run));
        params.push(route_json(run, false)?);
        params.extend(session_key.map(DbValue::from));
        let statement = DbStatement::with_params(format!(
            "UPDATE bcs_chat_runs SET dist_task_id=? WHERE {} AND dist_route=? AND dist_task_id IS NULL \
             AND EXISTS (SELECT 1 FROM bcs_chat_dist_sessions WHERE env=? AND session_id=? AND bot_uuid=? AND dist_session_id=?)",
            self.open_gateway_run()), params);
        if !first_session {
            let result = self.db.execute(statement).await.map_err(write_error)?;
            if result.affected_rows == 1 { return Ok(()); }
            return self.verify_binding(run).await;
        }
        let insert = DbStatement::with_params(format!(
            "{} INTO bcs_chat_dist_sessions (env,session_id,bot_uuid,dist_session_id) VALUES (?,?,?,?)",
            self.flavor.insert_or_ignore()), session_key.map(DbValue::from).to_vec());
        let steps = vec![
            DbTransactionStep::Execute(insert),
            DbTransactionStep::ExecuteChecked { statement, expected_affected_rows: 1 },
        ];
        match self.db.transaction(steps).await {
            Ok(_) => Ok(()),
            Err(DbError::ConditionFailed { .. }) => self.verify_binding(run).await,
            Err(error) => Err(write_error(error)),
        }
    }

    async fn confirm_gateway_cancel(&self, run: &A2aRunRecord) -> ServiceResult<()> {
        let mut params = vec![route_json(run, true)?];
        params.extend(self.gateway_scope(run));
        params.extend([route_json(run, false)?, run.remote_task_id.as_deref().ok_or_else(conflict)?.into()]);
        let result = self.db.execute(DbStatement::with_params(format!(
            "UPDATE bcs_chat_runs SET dist_route=? WHERE {} AND dist_route=? AND dist_task_id=?",
            self.open_gateway_run()), params)).await.map_err(write_error)?;
        if result.affected_rows != 1 { return Err(conflict()); }
        Ok(())
    }
}

impl SqlChatRunRepo {
    async fn verify_binding(&self, run: &A2aRunRecord) -> ServiceResult<()> {
        let saved = self.gateway_run(&run.run_id).await?.ok_or_else(conflict)?;
        if saved.scope != run.scope || saved.context_id != run.context_id || saved.remote_task_id != run.remote_task_id
            || GatewayRoute::capture(&saved)? != GatewayRoute::capture(run)? || saved.state.is_terminal() {
            return Err(conflict());
        }
        Ok(())
    }
}
