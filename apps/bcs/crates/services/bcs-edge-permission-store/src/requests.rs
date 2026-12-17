//! Permission request SQL persistence.
use super::*;
use super::connect_write::{identity_predicate, validate_decision};

const REQUEST_COLUMNS: &str = "request_id, edge_id, env, from_id, to_id, request_kind, requested_ref_id, \
    requested_rules, message, status, decision_reason, created_by, decided_by, decided_at, gmt_create, gmt_modified";

/// DB-backed `PermissionRequestRepoPort` implementation (T9).
///
/// Same plumbing as [`DbPermissionProfileStore`]: `Arc<dyn DbPlugin>` + flavor.
/// Owns the SQL for `permission_requests`.
pub struct DbPermissionRequestStore {
    pub(super) db: Arc<dyn DbPlugin>,
    flavor: EdgeGrantSqlFlavor,
}

impl DbPermissionRequestStore {
    pub fn new(db: Arc<dyn DbPlugin>, flavor: EdgeGrantSqlFlavor) -> Self {
        Self { db, flavor }
    }

    pub fn mysql(db: Arc<dyn DbPlugin>) -> Self {
        Self::new(db, EdgeGrantSqlFlavor::Mysql)
    }

    pub fn sqlite(db: Arc<dyn DbPlugin>) -> Self {
        Self::new(db, EdgeGrantSqlFlavor::Sqlite)
    }

    pub fn flavor(&self) -> EdgeGrantSqlFlavor {
        self.flavor
    }

    async fn execute(&self, operation: &'static str, statement: DbStatement) -> ServiceResult<()> {
        self.db
            .execute(statement)
            .await
            .map(|_| ())
            .map_err(|err| {
                warn!(operation, error = %err, "db_permission_request: execute failed");
                service_db_error(operation, err)
            })
    }

    async fn execute_result(
        &self,
        operation: &'static str,
        statement: DbStatement,
    ) -> ServiceResult<DbExecuteResult> {
        self.db.execute(statement).await.map_err(|err| {
            warn!(operation, error = %err, "db_permission_request: execute failed");
            service_db_error(operation, err)
        })
    }

    async fn query(
        &self,
        operation: &'static str,
        statement: DbStatement,
    ) -> ServiceResult<Vec<DbRow>> {
        self.db.query(statement).await.map_err(|err| {
            warn!(operation, error = %err, "db_permission_request: query failed");
            service_db_error(operation, err)
        })
    }

    fn insert_request_statement(
        &self,
        request: &PermissionRequest,
        edge_id: bcs_db_api::DbTransactionParam,
        duplicate_query: Option<usize>,
    ) -> DbStatement {
        let mut sql = String::from("INSERT INTO permission_requests \
             (request_id, edge_id, env, from_id, to_id, request_kind, requested_ref_id, \
              requested_rules, message, status, decision_reason, created_by, decided_by, decided_at) \
             SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, \
                    CASE WHEN ? IN ('approved','rejected','cancelled') THEN CURRENT_TIMESTAMP ELSE NULL END");
        let params = vec![
            DbValue::from(request.request_id.as_str()).into(),
            edge_id,
            DbValue::from(request.env.as_str()).into(),
            DbValue::from(request.from_id.as_str()).into(),
            DbValue::from(request.to_id.as_str()).into(),
            DbValue::from(request_kind_str(request.request_kind)).into(),
            match request.requested_ref_id {
                Some(id) => DbValue::from(id).into(),
                None => DbValue::Null.into(),
            },
            json_to_db_value(&request.requested_rules).into(),
            match request.message.as_deref() {
                Some(message) => DbValue::from(message).into(),
                None => DbValue::Null.into(),
            },
            DbValue::from(request_status_str(request.status)).into(),
            match request.decision_reason.as_deref() {
                Some(reason) => DbValue::from(reason).into(),
                None => DbValue::Null.into(),
            },
            DbValue::from(request.created_by.as_str()).into(),
            match request.decided_by.as_deref() {
                Some(decider) => DbValue::from(decider).into(),
                None => DbValue::Null.into(),
            },
            // The CASE expression derives the database-managed decision time.
            DbValue::from(request_status_str(request.status)).into(),
        ];
        if let Some(index) = duplicate_query {
            sql.push_str(" WHERE ? = 0");
            DbStatement::with_transaction_params(sql, params)
                .bind_optional_query_result(index, 0, "hit", 0_i64)
                .with_transaction_stop_on_no_rows()
        } else {
            DbStatement::with_transaction_params(sql, params)
        }
    }

    const SELECT_REQUEST_SQL: &'static str =
        "SELECT request_id, id, edge_id, env, from_id, to_id, request_kind, requested_ref_id, \
                requested_rules, message, status, decision_reason, created_by, decided_by, \
                decided_at, gmt_create, gmt_modified \
         FROM permission_requests WHERE request_id = ? AND env = ? LIMIT 1";

    const LIST_INBOX_ALL_SQL: &'static str =
        "SELECT request_id, id, edge_id, env, from_id, to_id, request_kind, requested_ref_id, \
                requested_rules, message, status, decision_reason, created_by, decided_by, \
                decided_at, gmt_create, gmt_modified \
         FROM permission_requests WHERE to_id = ? AND env = ? ORDER BY gmt_modified DESC";

    const LIST_INBOX_STATUS_SQL: &'static str =
        "SELECT request_id, id, edge_id, env, from_id, to_id, request_kind, requested_ref_id, \
                requested_rules, message, status, decision_reason, created_by, decided_by, \
                decided_at, gmt_create, gmt_modified \
         FROM permission_requests WHERE to_id = ? AND env = ? AND status = ? \
         ORDER BY gmt_modified DESC";

    const LIST_SENT_ALL_SQL: &'static str =
        "SELECT request_id, id, edge_id, env, from_id, to_id, request_kind, requested_ref_id, \
                requested_rules, message, status, decision_reason, created_by, decided_by, \
                decided_at, gmt_create, gmt_modified \
         FROM permission_requests WHERE from_id = ? AND env = ? ORDER BY gmt_modified DESC";

    const LIST_SENT_STATUS_SQL: &'static str =
        "SELECT request_id, id, edge_id, env, from_id, to_id, request_kind, requested_ref_id, \
                requested_rules, message, status, decision_reason, created_by, decided_by, \
                decided_at, gmt_create, gmt_modified \
         FROM permission_requests WHERE from_id = ? AND env = ? AND status = ? \
         ORDER BY gmt_modified DESC";

    /// Bounded duplicate-guard read (LIMIT 1): existence of one caller-owned
    /// `(from_id, to_id, env, request_kind, status)` row, newest first.
    const FIND_REQUEST_SQL: &'static str =
        "SELECT request_id, id, edge_id, env, from_id, to_id, request_kind, requested_ref_id, \
                requested_rules, message, status, decision_reason, created_by, decided_by, \
                decided_at, gmt_create, gmt_modified \
         FROM permission_requests \
         WHERE from_id = ? AND to_id = ? AND env = ? AND request_kind = ? \
           AND status = ? AND created_by = ? \
         ORDER BY gmt_modified DESC, id DESC LIMIT 1";
}

#[async_trait]
impl PermissionRequestRepoPort for DbPermissionRequestStore {
    async fn insert(&self, request: PermissionRequest) -> ServiceResult<()> {
        let edge_id = match request.edge_id {
            Some(id) => DbValue::from(id),
            None => DbValue::Null,
        };
        let insert = self.insert_request_statement(
            &request,
            bcs_db_api::DbTransactionParam::from(edge_id),
            None,
        );
        // A Profile application may not target the reserved `bot_policy`
        // profile. The guard shares the insert's transaction, so a concurrent
        // policy row cannot appear between classification and write and a
        // rejected application leaves no request row. Pure Connect / Rules
        // applications keep the direct insert path.
        let requested_ref_id = match request.request_kind {
            RequestKind::PermissionProfile => request.requested_ref_id,
            _ => None,
        };
        if let Some(ref_id) = requested_ref_id {
            let steps = vec![
                bcs_db_api::DbTransactionStep::Query(profiles::policy_target_guard(
                    self.flavor,
                    ref_id,
                )),
                bcs_db_api::DbTransactionStep::Execute(insert),
            ];
            self.db.transaction(steps).await.map(|_| ()).map_err(|err| {
                warn!(operation = "insert_request", error = %err, "db_permission_request: execute failed");
                service_db_error("insert_request", err)
            })?;
        } else {
            self.execute_result("insert_request", insert).await?;
        }
        Ok(())
    }

    async fn create_connect_requests(
        &self,
        requests: Vec<PermissionRequest>,
        approval_edges: Vec<EdgeGrant>,
    ) -> ServiceResult<ConnectCreationOutcome> {
        if requests.is_empty() || requests.len() > 2
            || requests.iter().any(|request| request.request_kind != RequestKind::Connect)
        {
            return Err(ServiceError::InternalError("atomic Connect creation requires one or two Connect requests".into()));
        }
        let status = requests[0].status;
        let approved = status == RequestStatus::Approved;
        if requests.iter().any(|request| request.status != status)
            || (approved && approval_edges.len() != requests.len())
            || (!approved && (status != RequestStatus::Pending || !approval_edges.is_empty()))
        {
            return Err(ServiceError::InternalError("atomic Connect creation needs pending rows without edges or approved rows with matching edges".into()));
        }

        use bcs_db_api::{DbTransactionParam as Param, DbTransactionStep as Step};
        let first = &requests[0];
        let mut steps = self.create_guard_steps(first);
        let duplicate_query = steps.len() - 1;
        steps.push(Step::Execute(self.insert_request_statement(first, DbValue::Null.into(), Some(duplicate_query))));
        let mut edge_id_queries = Vec::new();
        for (index, request) in requests.iter().enumerate() {
            let edge_id = if let Some(edge) = approval_edges.get(index) {
                let query = self.push_approval_edge(&mut steps, edge);
                edge_id_queries.push(query);
                Param::query_result(query.1, 0, "id")
            } else { DbValue::Null.into() };
            if index > 0 {
                steps.push(Step::Execute(self.insert_request_statement(request, edge_id, None)));
            } else if approved {
                steps.push(Step::ExecuteChecked {
                    statement: DbStatement::with_transaction_params(
                        "UPDATE permission_requests SET edge_id = ? WHERE request_id = ? AND env = ?",
                        vec![edge_id, DbValue::from(request.request_id.as_str()).into(), DbValue::from(request.env.as_str()).into()],
                    ),
                    expected_affected_rows: 1,
                });
            }
        }
        let results = self.db.transaction(steps).await.map_err(|err| {
            warn!(operation = "create_connect_requests", error = %err, "db_permission_request: atomic Connect creation failed");
            ServiceError::InternalError(format!("atomic Connect creation failed: {err}"))
        })?;
        use bcs_db_api::DbTransactionStepResult::{Executed, Rows};
        match (results.get(duplicate_query), results.get(duplicate_query + 1)) {
            (Some(Rows(rows)), Some(Executed(claim))) if rows.len() == 1 && claim.affected_rows == 0 => {
                return Ok(match optional_string(&rows[0], "request_id")? {
                    Some(id) => ConnectCreationOutcome::ExistingPending(id),
                    None => ConnectCreationOutcome::AlreadyFriends,
                });
            }
            (Some(Rows(rows)), Some(Executed(claim))) if rows.is_empty() && claim.affected_rows == 1 => {}
            _ => return Err(ServiceError::InternalError("invalid Connect creation claim result".into())),
        }
        let edge_ids = edge_id_queries.iter().map(|&(_, query_index)| match results.get(query_index) {
            Some(Rows(rows)) if rows.len() == 1 => required_u64(&rows[0], "id"),
            _ => Err(ServiceError::InternalError("created Connect edge id query did not return exactly one row".into())),
        }).collect::<ServiceResult<Vec<_>>>()?;
        for ((edge, &id), &(before, _)) in approval_edges.iter().zip(&edge_ids).zip(&edge_id_queries) {
            let mut edge = edge.clone(); edge.edge_id = id;
            relationship_write::emit_change("create_connect_requests", &edge, &results, before);
        }
        Ok(ConnectCreationOutcome::Created(edge_ids))
    }

    async fn get(&self, request_id: &str, env: &str) -> Option<PermissionRequest> {

        let rows = self
            .query(
                "get_request",
                DbStatement::with_params(
                    Self::SELECT_REQUEST_SQL,
                    vec![DbValue::from(request_id), DbValue::from(env)],
                ),
            )
            .await;
        match rows {
            Ok(rows) => rows
                .into_iter()
                .next()
                .and_then(|row| match row_to_permission_request(&row) {
                    Ok(r) => Some(r),
                    Err(err) => {
                        warn!(error = %err, "db_permission_request: get row skipped");
                        None
                    }
                }),
            Err(err) => {
                warn!(error = %err, "db_permission_request: get failed");
                None
            }
        }
    }

    async fn list_inbox(
        &self,
        to_id: &str,
        env: &str,
        status: Option<RequestStatus>,
    ) -> ServiceResult<Vec<PermissionRequest>> {
        let rows = match status {
            Some(s) => {
                self.query(
                    "list_inbox_status",
                    DbStatement::with_params(
                        Self::LIST_INBOX_STATUS_SQL,
                        vec![
                            DbValue::from(to_id),
                            DbValue::from(env),
                            DbValue::from(request_status_str(s)),
                        ],
                    ),
                )
                .await
            }
            None => {
                self.query(
                    "list_inbox_all",
                    DbStatement::with_params(
                        Self::LIST_INBOX_ALL_SQL,
                        vec![DbValue::from(to_id), DbValue::from(env)],
                    ),
                )
                .await
            }
        }?;
        rows.iter().map(row_to_permission_request).collect()
    }

    async fn list_sent(
        &self,
        from_id: &str,
        env: &str,
        status: Option<RequestStatus>,
    ) -> ServiceResult<Vec<PermissionRequest>> {
        // Mirror list_inbox's two-branch pattern: a status-filtered SELECT
        // when a status is supplied, else the all-statuses SELECT. Both
        // ordered by gmt_modified DESC.
        let rows = match status {
            Some(s) => {
                self.query(
                    "list_sent_status",
                    DbStatement::with_params(
                        Self::LIST_SENT_STATUS_SQL,
                        vec![
                            DbValue::from(from_id),
                            DbValue::from(env),
                            DbValue::from(request_status_str(s)),
                        ],
                    ),
                )
                .await
            }
            None => {
                self.query(
                    "list_sent_all",
                    DbStatement::with_params(
                        Self::LIST_SENT_ALL_SQL,
                        vec![DbValue::from(from_id), DbValue::from(env)],
                    ),
                )
                .await
            }
        }?;
        rows.iter().map(row_to_permission_request).collect()
    }

    async fn get_strict(&self, request_id: &str, env: &str) -> ServiceResult<Option<PermissionRequest>> {
        let mut params = Vec::new();
        let predicate = identity_predicate(self.flavor, &[("request_id", request_id), ("env", env)], &mut params);
        self.query("get_request_strict", DbStatement::with_params(
            format!("SELECT {REQUEST_COLUMNS} FROM permission_requests WHERE {predicate} LIMIT 1"), params,
        ))
        .await?
        .first()
        .map(row_to_permission_request)
        .transpose()
    }

    async fn find_generated_reverse_connect(
        &self,
        from_id: &str,
        to_id: &str,
        env: &str,
    ) -> ServiceResult<Option<PermissionRequest>> {
        // Historical HTTP pairs have unrelated v4 IDs. Never guess between
        // simultaneous historical requests, pick a decided mirror, or borrow
        // a v8 mirror that belongs exclusively to a newer request.
        let candidates = |from: &str, to: &str, mirrors: bool| {
            let mut params = Vec::new();
            let predicate = identity_predicate(self.flavor, &[("from_id", from), ("to_id", to), ("env", env), ("created_by", to_id)], &mut params);
            let legacy = if mirrors { "AND NOT (length(request_id) = 32 AND substr(request_id, 13, 1) = '8')" } else { "" };
            DbStatement::with_params(format!("SELECT {REQUEST_COLUMNS} FROM permission_requests WHERE {predicate} AND request_kind = 'connect' \
                AND status = 'pending' {legacy} LIMIT 2"), params)
        };
        let rows = self.query("legacy_reverse_connect", candidates(from_id, to_id, true)).await?;
        let Some(row) = rows.first() else { return Ok(None); };
        let forward = self.query("legacy_forward_connect", candidates(to_id, from_id, false)).await?;
        if rows.len() != 1 || forward.len() > 1 {
            return Err(ServiceError::InternalError("ambiguous historical pending Connect mirror".into()));
        }
        Ok(Some(row_to_permission_request(row)?))
    }

    async fn find_request(
        &self,
        from_id: &str,
        to_id: &str,
        env: &str,
        request_kind: RequestKind,
        status: RequestStatus,
        created_by: &str,
    ) -> Option<PermissionRequest> {
        let rows = self
            .query(
                "find_request",
                DbStatement::with_params(
                    Self::FIND_REQUEST_SQL,
                    vec![
                        DbValue::from(from_id),
                        DbValue::from(to_id),
                        DbValue::from(env),
                        DbValue::from(request_kind_str(request_kind)),
                        DbValue::from(request_status_str(status)),
                        DbValue::from(created_by),
                    ],
                ),
            )
            .await;
        match rows {
            Ok(rows) => rows
                .into_iter()
                .next()
                .and_then(|row| match row_to_permission_request(&row) {
                    Ok(r) => Some(r),
                    Err(err) => {
                        warn!(error = %err, "db_permission_request: find_request row skipped");
                        None
                    }
                }),
            Err(err) => {
                warn!(error = %err, "db_permission_request: find_request failed");
                None
            }
        }
    }

    async fn find_request_strict(
        &self,
        from_id: &str,
        to_id: &str,
        env: &str,
        request_kind: RequestKind,
        status: RequestStatus,
        created_by: &str,
    ) -> ServiceResult<Option<PermissionRequest>> {
        let mut params = Vec::new();
        let predicate = identity_predicate(self.flavor, &[("from_id", from_id), ("to_id", to_id), ("env", env), ("created_by", created_by)], &mut params);
        params.extend([request_kind_str(request_kind).into(), request_status_str(status).into()]);
        self.query("find_request_strict", DbStatement::with_params(format!(
            "SELECT {REQUEST_COLUMNS} FROM permission_requests WHERE {predicate} AND request_kind = ? AND status = ? ORDER BY gmt_modified DESC, id DESC LIMIT 1"
        ), params))
        .await?
        .first()
        .map(row_to_permission_request)
        .transpose()
    }

    async fn decide_connect(&self, command: ConnectDecisionCommand) -> ServiceResult<ConnectDecisionOutcome> {
        validate_decision(&command)?;
        let approving = command.status == RequestStatus::Approved;
        // Claim the forward row exactly once. Its edge binding belongs to this
        // decision: clear it here and set it to the verified upsert result on
        // approval. The subsequent checked bind is thus a real change on MySQL
        // even when the previous binding was identical; negatives have no edge.
        let claim = DbStatement::with_params(
            "UPDATE permission_requests SET status = ?, decided_by = ?, edge_id = NULL, \
                 decision_reason = ?, decided_at = CURRENT_TIMESTAMP, gmt_modified = CURRENT_TIMESTAMP \
             WHERE request_id = ? AND env = ? AND request_kind = 'connect' AND status = 'pending'",
            vec![
                DbValue::from(request_status_str(command.status)),
                DbValue::from(command.decided_by.as_str()),
                command.decision_reason.as_deref().map(DbValue::from).unwrap_or(DbValue::Null),
                DbValue::from(command.request_id.as_str()),
                DbValue::from(command.env.as_str()),
            ],
        ).with_transaction_stop_on_no_rows();
        let ids: Vec<_> = command.approval_edges.iter().flat_map(|e| [e.from_id.as_str(), e.to_id.as_str()]).collect();
        let mut steps = relationship_write::lock_bots(self.flavor(), &command.env, &ids);
        let claim_index = steps.len();
        steps.push(bcs_db_api::DbTransactionStep::Execute(claim));
        let mut edge_id_queries = Vec::new();

        if approving {
            for (index, edge) in command.approval_edges.iter().enumerate() {
                let query_index = self.push_approval_edge(&mut steps, edge);
                edge_id_queries.push(query_index);
                let bound_edge_id = bcs_db_api::DbTransactionParam::query_result(query_index.1, 0, "id");
                if index == 0 {
                    steps.push(bcs_db_api::DbTransactionStep::ExecuteChecked {
                        statement: DbStatement::with_transaction_params(
                            "UPDATE permission_requests SET edge_id = ?, gmt_modified = CURRENT_TIMESTAMP \
                             WHERE request_id = ? AND env = ? AND request_kind = 'connect' AND status = 'approved'",
                            vec![
                                bound_edge_id,
                                bcs_db_api::DbTransactionParam::Value(DbValue::from(command.request_id.as_str())),
                                bcs_db_api::DbTransactionParam::Value(DbValue::from(command.env.as_str())),
                            ],
                        ),
                        expected_affected_rows: 1,
                    });
                } else if let Some(reverse_id) = &command.reverse_request_id {
                    steps.push(bcs_db_api::DbTransactionStep::ExecuteChecked {
                        statement: DbStatement::with_transaction_params(
                            "UPDATE permission_requests SET status = ?, decided_by = ?, decision_reason = ?, \
                                 edge_id = ?, decided_at = CURRENT_TIMESTAMP, gmt_modified = CURRENT_TIMESTAMP \
                             WHERE request_id = ? AND env = ? AND request_kind = 'connect' AND status = 'pending' \
                               AND HEX(created_by) != HEX(from_id)",
                            vec![
                                bcs_db_api::DbTransactionParam::Value(DbValue::from(request_status_str(command.status))),
                                bcs_db_api::DbTransactionParam::Value(DbValue::from(command.decided_by.as_str())),
                                bcs_db_api::DbTransactionParam::Value(match &command.decision_reason {
                                    Some(reason) => DbValue::from(reason.as_str()), None => DbValue::Null,
                                }),
                                bound_edge_id,
                                bcs_db_api::DbTransactionParam::Value(DbValue::from(reverse_id.as_str())),
                                bcs_db_api::DbTransactionParam::Value(DbValue::from(command.env.as_str())),
                            ],
                        ),
                        expected_affected_rows: 1,
                    });
                }
            }
        } else if let Some(reverse_id) = &command.reverse_request_id {
            // A negative decision may close the forward after a partial historical
            // cancellation. Preserve terminal audit fields; a missing, approved or
            // user-authored reverse is NOT equivalent to an already closed mirror.
            let mut params = Vec::new();
            let predicate = identity_predicate(self.flavor, &[("request_id", reverse_id), ("env", &command.env)], &mut params);
            let lock = if self.flavor == DbSqlFlavor::Mysql { " FOR UPDATE" } else { "" };
            let mirror_query = steps.len();
            steps.push(bcs_db_api::DbTransactionStep::Query(DbStatement::with_params(format!(
                "SELECT (SELECT id FROM permission_requests WHERE {predicate} AND request_kind='connect' \
                 AND HEX(created_by) != HEX(from_id) AND status IN ('pending','rejected','cancelled'){lock}) AS id"
            ), params).with_transaction_u64_columns(["id"])));
            steps.push(bcs_db_api::DbTransactionStep::Execute(DbStatement::with_transaction_params(
                "UPDATE permission_requests SET status = ?, decided_by = ?, decision_reason = ?, \
                     decided_at = CURRENT_TIMESTAMP, gmt_modified = CURRENT_TIMESTAMP WHERE id = ? AND status = 'pending'",
                vec![
                    DbValue::from(request_status_str(command.status)).into(),
                    DbValue::from(command.decided_by.as_str()).into(),
                    command.decision_reason.as_deref().map(DbValue::from).unwrap_or(DbValue::Null).into(),
                    bcs_db_api::DbTransactionParam::query_result(mirror_query, 0, "id"),
                ],
            )));
        }

        let results = self.db.transaction(steps).await.map_err(|err| {
            warn!(operation = "decide_connect", error = %err, "db_permission_request: atomic Connect decision failed");
            ServiceError::InternalError(format!("atomic Connect decision failed: {err}"))
        })?;
        let won = matches!(results.get(claim_index), Some(bcs_db_api::DbTransactionStepResult::Executed(result)) if result.affected_rows > 0);
        if !won {
            return Ok(ConnectDecisionOutcome::NotPending);
        }
        let mut edge_ids = Vec::new();
        for &(_, query_index) in &edge_id_queries {
            let rows = match results.get(query_index) {
                Some(bcs_db_api::DbTransactionStepResult::Rows(rows)) if rows.len() == 1 => rows,
                _ => return Err(ServiceError::InternalError("Connect edge id query did not return exactly one row".into())),
            };
            edge_ids.push(required_u64(&rows[0], "id")?);
        }
        for ((edge, &id), &(before, _)) in command.approval_edges.iter().zip(&edge_ids).zip(&edge_id_queries) {
            let mut edge = edge.clone(); edge.edge_id = id;
            relationship_write::emit_change("decide_connect", &edge, &results, before);
        }
        Ok(ConnectDecisionOutcome::Applied { edge_ids })
    }

    async fn decide(
        &self,
        request_id: &str,
        env: &str,
        status: RequestStatus,
        decided_by: &str,
        decision_reason: Option<&str>,
    ) -> ServiceResult<()> {
        // decided_at is a DB-managed timestamp: set to CURRENT_TIMESTAMP at the
        // moment the request is decided (gmt_modified advances too).
        self.execute(
            "decide_request",
            DbStatement::with_params(
                "UPDATE permission_requests SET status = ?, decided_by = ?, \
                     decision_reason = ?, decided_at = CURRENT_TIMESTAMP, \
                     gmt_modified = CURRENT_TIMESTAMP \
                 WHERE request_id = ? AND env = ?",
                vec![
                    DbValue::from(request_status_str(status)),
                    DbValue::from(decided_by),
                    match decision_reason {
                        Some(s) => DbValue::from(s),
                        None => DbValue::Null,
                    },
                    DbValue::from(request_id),
                    DbValue::from(env),
                ],
            ),
        )
        .await
    }

    async fn backfill_edge_id(
        &self,
        request_id: &str,
        env: &str,
        edge_id: u64,
    ) -> ServiceResult<()> {
        self.execute(
            "backfill_edge_id",
            DbStatement::with_params(
                "UPDATE permission_requests SET edge_id = ?, \
                     gmt_modified = CURRENT_TIMESTAMP \
                 WHERE request_id = ? AND env = ?",
                vec![
                    DbValue::from(edge_id),
                    DbValue::from(request_id),
                    DbValue::from(env),
                ],
            ),
        )
        .await
    }
}
