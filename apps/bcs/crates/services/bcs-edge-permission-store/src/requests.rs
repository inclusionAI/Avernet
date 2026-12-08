//! Permission request SQL persistence.
use super::*;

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

    /// Idempotent INSERT on auto-increment PK `id`.
    ///
    /// `decided_at` is a DB-managed timestamp: derived from `status` at insert
    /// time (`CURRENT_TIMESTAMP` for a decided status, else NULL) so that
    /// already-approved snapshots carry a decision time without an app-supplied
    /// epoch. The domain `PermissionRequest.decided_at` field is read-only here.
    fn insert_request_sql(&self) -> &'static str {
        match self.flavor {
            EdgeGrantSqlFlavor::Mysql => {
                "INSERT INTO permission_requests \
                 (request_id, edge_id, env, from_id, to_id, request_kind, requested_ref_id, \
                  requested_rules, message, status, decision_reason, created_by, decided_by, \
                  decided_at) \
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, \
                         CASE WHEN ? IN ('approved','rejected','cancelled') \
                              THEN CURRENT_TIMESTAMP ELSE NULL END)"
            }
            EdgeGrantSqlFlavor::Sqlite => {
                "INSERT INTO permission_requests \
                 (request_id, edge_id, env, from_id, to_id, request_kind, requested_ref_id, \
                  requested_rules, message, status, decision_reason, created_by, decided_by, \
                  decided_at) \
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, \
                         CASE WHEN ? IN ('approved','rejected','cancelled') \
                              THEN CURRENT_TIMESTAMP ELSE NULL END)"
            }
        }
    }

    fn insert_request_statement(
        &self,
        request: &PermissionRequest,
        edge_id: bcs_db_api::DbTransactionParam,
    ) -> DbStatement {
        DbStatement::with_transaction_params(
            self.insert_request_sql(),
            vec![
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
                // The CASE in insert_request_sql keys decided_at off status.
                DbValue::from(request_status_str(request.status)).into(),
            ],
        )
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

    const FIND_GENERATED_REVERSE_SQL: &'static str =
        "SELECT request_id, id, edge_id, env, from_id, to_id, request_kind, requested_ref_id, \
                requested_rules, message, status, decision_reason, created_by, decided_by, \
                decided_at, gmt_create, gmt_modified \
         FROM permission_requests \
         WHERE from_id = ? AND to_id = ? AND env = ? AND request_kind = 'connect' \
           AND created_by != from_id \
         ORDER BY gmt_modified DESC, id DESC LIMIT 1";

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
        self.execute_result(
            "insert_request",
            self.insert_request_statement(&request, bcs_db_api::DbTransactionParam::from(edge_id)),
        ).await?;
        Ok(())
    }

    async fn create_connect_requests(
        &self,
        requests: Vec<PermissionRequest>,
        approval_edges: Vec<EdgeGrant>,
    ) -> ServiceResult<Vec<u64>> {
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

        let upsert = self.flavor.on_conflict_update(
            &["from_id", "to_id", "env", "grant_kind", "grant_ref_id"],
            &["rules", "status", "originator_policy_type", "originator_policy_data"],
            &[("gmt_modified", "CURRENT_TIMESTAMP")],
        );
        let mut steps = Vec::new();
        let mut edge_id_queries = Vec::new();
        for edge in &approval_edges {
            steps.push(bcs_db_api::DbTransactionStep::Execute(DbStatement::with_params(
                format!(
                    "INSERT INTO edge_grants \
                     (env, from_id, to_id, grant_kind, grant_ref_id, rules, status, originator_policy_type, originator_policy_data) \
                     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) {upsert}"
                ),
                vec![
                    DbValue::from(edge.env.as_str()), DbValue::from(edge.from_id.as_str()), DbValue::from(edge.to_id.as_str()),
                    DbValue::from(grant_kind_str(edge.grant_kind)), DbValue::from(edge.grant_ref_id),
                    json_to_db_value(&edge.rules), DbValue::from(edge_status_str(edge.status)),
                    DbValue::from(originator_policy_type_str(edge.originator_policy_type)),
                    json_to_db_value(&edge.originator_policy_data),
                ],
            )));
            steps.push(bcs_db_api::DbTransactionStep::Query(
                DbStatement::with_params(
                    "SELECT id FROM edge_grants WHERE from_id = ? AND to_id = ? AND env = ? \
                       AND grant_kind = ? AND grant_ref_id = ? LIMIT 1",
                    vec![
                        DbValue::from(edge.from_id.as_str()), DbValue::from(edge.to_id.as_str()), DbValue::from(edge.env.as_str()),
                        DbValue::from(grant_kind_str(edge.grant_kind)), DbValue::from(edge.grant_ref_id),
                    ],
                ).with_transaction_u64_columns(["id"]),
            ));
            edge_id_queries.push(steps.len() - 1);
        }
        for (index, request) in requests.iter().enumerate() {
            let edge_id = if approved {
                bcs_db_api::DbTransactionParam::query_result(edge_id_queries[index], 0, "id")
            } else {
                bcs_db_api::DbTransactionParam::from(DbValue::Null)
            };
            steps.push(bcs_db_api::DbTransactionStep::Execute(self.insert_request_statement(request, edge_id)));
        }
        let results = self.db.transaction(steps).await.map_err(|err| {
            warn!(operation = "create_connect_requests", error = %err, "db_permission_request: atomic Connect creation failed");
            ServiceError::InternalError(format!("atomic Connect creation failed: {err}"))
        })?;
        edge_id_queries.into_iter().map(|query_index| match results.get(query_index) {
            Some(bcs_db_api::DbTransactionStepResult::Rows(rows)) if rows.len() == 1 => required_u64(&rows[0], "id"),
            _ => Err(ServiceError::InternalError("created Connect edge id query did not return exactly one row".into())),
        }).collect()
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
        self.query(
            "get_request_strict",
            DbStatement::with_params(
                Self::SELECT_REQUEST_SQL,
                vec![DbValue::from(request_id), DbValue::from(env)],
            ),
        )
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
        self.query(
            "find_generated_reverse_connect",
            DbStatement::with_params(
                Self::FIND_GENERATED_REVERSE_SQL,
                vec![DbValue::from(from_id), DbValue::from(to_id), DbValue::from(env)],
            ),
        )
        .await?
        .first()
        .map(row_to_permission_request)
        .transpose()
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
        self.query(
            "find_request_strict",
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
        .await?
        .first()
        .map(row_to_permission_request)
        .transpose()
    }

    async fn decide_connect(&self, command: ConnectDecisionCommand) -> ServiceResult<ConnectDecisionOutcome> {
        let approving = command.status == RequestStatus::Approved;
        if approving {
            if command.approval_edges.is_empty() || command.approval_edges.len() > 2 {
                return Err(ServiceError::InternalError("Connect approval requires one or two friend edges".into()));
            }
        } else {
            if !matches!(command.status, RequestStatus::Rejected | RequestStatus::Cancelled)
                || !command.approval_edges.is_empty()
            {
                return Err(ServiceError::InternalError("Connect decision requires approved, rejected or cancelled with matching edges".into()));
            }
        }
        if command.approval_edges.len() == 2 && command.reverse_request_id.is_none() {
            return Err(ServiceError::InternalError("two-edge Connect approval requires its generated reverse request".into()));
        }

        let update_decision = |stop_on_no_rows: bool| {
            let statement = DbStatement::with_params(
                "UPDATE permission_requests SET status = ?, decided_by = ?, \
                     decision_reason = ?, decided_at = CURRENT_TIMESTAMP, gmt_modified = CURRENT_TIMESTAMP \
                 WHERE request_id = ? AND env = ? AND request_kind = 'connect' AND status = 'pending'",
                vec![
                    DbValue::from(request_status_str(command.status)),
                    DbValue::from(command.decided_by.as_str()),
                    match &command.decision_reason {
                        Some(reason) => DbValue::from(reason.as_str()),
                        None => DbValue::Null,
                    },
                    DbValue::from(command.request_id.as_str()),
                    DbValue::from(command.env.as_str()),
                ],
            );
            if stop_on_no_rows { statement.with_transaction_stop_on_no_rows() } else { statement }
        };
        let mut steps = vec![bcs_db_api::DbTransactionStep::Execute(update_decision(true))];
        let mut edge_id_queries = Vec::new();

        if approving {
            let upsert = self.flavor.on_conflict_update(
                &["from_id", "to_id", "env", "grant_kind", "grant_ref_id"],
                &["rules", "status", "originator_policy_type", "originator_policy_data"],
                &[("gmt_modified", "CURRENT_TIMESTAMP")],
            );
            for (index, edge) in command.approval_edges.iter().enumerate() {
                steps.push(bcs_db_api::DbTransactionStep::Execute(DbStatement::with_params(
                    format!(
                        "INSERT INTO edge_grants \
                         (env, from_id, to_id, grant_kind, grant_ref_id, rules, status, originator_policy_type, originator_policy_data) \
                         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) {upsert}"
                    ),
                    vec![
                        DbValue::from(edge.env.as_str()), DbValue::from(edge.from_id.as_str()), DbValue::from(edge.to_id.as_str()),
                        DbValue::from(grant_kind_str(edge.grant_kind)), DbValue::from(edge.grant_ref_id),
                        json_to_db_value(&edge.rules), DbValue::from(edge_status_str(edge.status)),
                        DbValue::from(originator_policy_type_str(edge.originator_policy_type)),
                        json_to_db_value(&edge.originator_policy_data),
                    ],
                )));
                let edge_id_statement = DbStatement::with_params(
                    "SELECT id FROM edge_grants WHERE from_id = ? AND to_id = ? AND env = ? \
                       AND grant_kind = ? AND grant_ref_id = ? LIMIT 1",
                    vec![
                        DbValue::from(edge.from_id.as_str()), DbValue::from(edge.to_id.as_str()), DbValue::from(edge.env.as_str()),
                        DbValue::from(grant_kind_str(edge.grant_kind)), DbValue::from(edge.grant_ref_id),
                    ],
                )
                .with_transaction_u64_columns(["id"]);
                steps.push(bcs_db_api::DbTransactionStep::Query(edge_id_statement));
                let query_index = steps.len() - 1;
                edge_id_queries.push(query_index);
                let bound_edge_id = bcs_db_api::DbTransactionParam::query_result(query_index, 0, "id");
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
                } else {
                    let Some(reverse_id) = command.reverse_request_id.as_ref() else {
                        return Err(ServiceError::InternalError("two-edge Connect approval requires its generated reverse request".into()));
                    };
                    steps.push(bcs_db_api::DbTransactionStep::ExecuteChecked {
                        statement: DbStatement::with_transaction_params(
                            "UPDATE permission_requests SET status = ?, decided_by = ?, decision_reason = ?, \
                                 edge_id = ?, decided_at = CURRENT_TIMESTAMP, gmt_modified = CURRENT_TIMESTAMP \
                             WHERE request_id = ? AND env = ? AND request_kind = 'connect' AND status = 'pending' \
                               AND created_by != from_id",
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
            steps.push(bcs_db_api::DbTransactionStep::ExecuteChecked {
                statement: DbStatement::with_params(
                    "UPDATE permission_requests SET status = ?, decided_by = ?, decision_reason = ?, \
                         decided_at = CURRENT_TIMESTAMP, gmt_modified = CURRENT_TIMESTAMP \
                     WHERE request_id = ? AND env = ? AND request_kind = 'connect' AND status = 'pending' \
                       AND created_by != from_id",
                    vec![
                        DbValue::from(request_status_str(command.status)), DbValue::from(command.decided_by.as_str()),
                        match &command.decision_reason {
                            Some(reason) => DbValue::from(reason.as_str()), None => DbValue::Null,
                        },
                        DbValue::from(reverse_id.as_str()), DbValue::from(command.env.as_str()),
                    ],
                ),
                expected_affected_rows: 1,
            });
        }

        let results = self.db.transaction(steps).await.map_err(|err| {
            warn!(operation = "decide_connect", error = %err, "db_permission_request: atomic Connect decision failed");
            ServiceError::InternalError(format!("atomic Connect decision failed: {err}"))
        })?;
        let won = matches!(results.first(), Some(bcs_db_api::DbTransactionStepResult::Executed(result)) if result.affected_rows > 0);
        if !won {
            return Ok(ConnectDecisionOutcome::NotPending);
        }
        let mut edge_ids = Vec::new();
        for query_index in edge_id_queries {
            let rows = match results.get(query_index) {
                Some(bcs_db_api::DbTransactionStepResult::Rows(rows)) if rows.len() == 1 => rows,
                _ => return Err(ServiceError::InternalError("Connect edge id query did not return exactly one row".into())),
            };
            edge_ids.push(required_u64(&rows[0], "id")?);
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
