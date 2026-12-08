//! Permission request SQL persistence.
use super::*;
use bcs_db_api::{DbTransactionParam, DbTransactionStep, DbTransactionStepResult};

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

    fn approve_edge_steps(
        &self,
        steps: &mut Vec<DbTransactionStep>,
        env: &str,
        from: &str,
        to: &str,
        profile_id: u64,
    ) -> usize {
        steps.push(DbTransactionStep::Execute(DbStatement::with_params(
            DbEdgeGrantStore::insert_grant_sql(self.flavor),
            vec![env.into(), from.into(), to.into(), "permission_profile".into(),
                 profile_id.into(), DbValue::Null, "approved".into(), "any".into(), DbValue::Null],
        )));
        let index = steps.len();
        // Read back by the upsert key: a reactivated row keeps its original id.
        steps.push(DbTransactionStep::Query(DbStatement::with_params(
            "SELECT id FROM edge_grants WHERE env = ? AND from_id = ? AND to_id = ? \
             AND grant_kind = 'permission_profile' AND grant_ref_id = ?",
            vec![env.into(), from.into(), to.into(), profile_id.into()],
        )));
        index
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
        let PermissionRequest {
            request_id,
            edge_id,
            env,
            from_id,
            to_id,
            request_kind,
            requested_ref_id,
            requested_rules,
            message,
            status,
            decision_reason,
            created_by,
            decided_by,
            decided_at: _,
            // DB-managed timestamps: gmt_create/gmt_modified defaults apply on
            // insert, so caller-supplied values are ignored here.
            created_at: _,
            updated_at: _,
        } = request;
        self
            .execute_result(
                "insert_request",
                DbStatement::with_params(
                    self.insert_request_sql(),
                    vec![
                        DbValue::from(request_id),
                        match edge_id {
                            Some(id) => DbValue::from(id),
                            None => DbValue::Null,
                        },
                        DbValue::from(env.clone()),
                        DbValue::from(from_id.clone()),
                        DbValue::from(to_id.clone()),
                        DbValue::from(request_kind_str(request_kind)),
                        match requested_ref_id {
                            Some(id) => DbValue::from(id),
                            None => DbValue::Null,
                        },
                        json_to_db_value(&requested_rules),
                        DbValue::from(message.clone()),
                        DbValue::from(request_status_str(status)),
                        DbValue::from(decision_reason.clone()),
                        DbValue::from(created_by.clone()),
                        DbValue::from(decided_by.clone()),
                        // The CASE in insert_request_sql keys decided_at off status.
                        DbValue::from(request_status_str(status)),
                    ],
                ),
            )
            .await?;
        Ok(())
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

    async fn decide(
        &self,
        request_id: &str,
        env: &str,
        expected: RequestStatus,
        status: RequestStatus,
        decided_by: &str,
        decision_reason: Option<&str>,
    ) -> ServiceResult<bool> {
        // Conditional status transition (compare-and-set). The WHERE clause
        // pins the current status so a concurrent decision cannot be
        // overwritten. Only terminal states carry decision metadata.
        let result = self
            .execute_result(
                "decide_request",
                DbStatement::with_params(
                    "UPDATE permission_requests SET \
                         status = ?, \
                         decided_by = CASE WHEN ? IN ('approved','rejected','cancelled') \
                                           THEN ? ELSE NULL END, \
                         decision_reason = CASE WHEN ? IN ('approved','rejected','cancelled') \
                                                THEN ? ELSE NULL END, \
                         decided_at = CASE WHEN ? IN ('approved','rejected','cancelled') \
                                           THEN CURRENT_TIMESTAMP ELSE NULL END, \
                         gmt_modified = CURRENT_TIMESTAMP \
                     WHERE request_id = ? AND env = ? AND status = ?",
                    vec![
                        DbValue::from(request_status_str(status)),
                        DbValue::from(request_status_str(status)),
                        DbValue::from(decided_by),
                        DbValue::from(request_status_str(status)),
                        match decision_reason {
                            Some(s) => DbValue::from(s),
                            None => DbValue::Null,
                        },
                        DbValue::from(request_status_str(status)),
                        DbValue::from(request_id),
                        DbValue::from(env),
                        DbValue::from(request_status_str(expected)),
                    ],
                ),
            )
            .await?;
        Ok(result.affected_rows > 0)
    }

    async fn approve_connect(
        &self,
        request: &PermissionRequest,
        decider: &str,
        target_default: u64,
        reverse_default: Option<u64>,
    ) -> ServiceResult<Option<Vec<u64>>> {
        let env = request.env.as_str();
        let request_id = request.request_id.as_str();
        let from = request.from_id.as_str();
        let to = request.to_id.as_str();
        // A failed claim exits before any writes; a later failure rolls back
        // this claim, both edges and every request update together.
        let mut steps = vec![DbTransactionStep::Execute(DbStatement::with_params(
            "UPDATE permission_requests SET status = 'approved', decided_by = ?, \
             decision_reason = NULL, decided_at = CURRENT_TIMESTAMP, gmt_modified = CURRENT_TIMESTAMP \
             WHERE request_id = ? AND env = ? AND request_kind = 'connect' AND status = 'pending'",
            vec![decider.into(), request_id.into(), env.into()],
        ).with_transaction_stop_on_no_rows())];
        let forward = self.approve_edge_steps(&mut steps, env, from, to, target_default);
        steps.push(DbTransactionStep::Execute(DbStatement::with_transaction_params(
            "UPDATE permission_requests SET edge_id = ? WHERE request_id = ? AND env = ?",
            vec![DbTransactionParam::query_result(forward, 0, "id"),
                 DbTransactionParam::value(request_id), DbTransactionParam::value(env)],
        )));
        let reverse = reverse_default.map(|profile_id| {
            let reverse = self.approve_edge_steps(&mut steps, env, to, from, profile_id);
            steps.push(DbTransactionStep::Execute(DbStatement::with_transaction_params(
                "UPDATE permission_requests SET edge_id = ?, status = 'approved', decided_by = ?, \
                 decision_reason = NULL, decided_at = CURRENT_TIMESTAMP, gmt_modified = CURRENT_TIMESTAMP \
                 WHERE env = ? AND from_id = ? AND to_id = ? AND request_kind = 'connect' AND status = 'pending'",
                vec![DbTransactionParam::query_result(reverse, 0, "id"),
                     DbTransactionParam::value(decider), DbTransactionParam::value(env),
                     DbTransactionParam::value(to), DbTransactionParam::value(from)],
            )));
            reverse
        });
        let results = self.db.transaction(steps).await.map_err(|err| {
            warn!(error = %err, "db_permission_request: approve_connect failed");
            service_db_error("approve_connect", err)
        })?;
        if matches!(results.first(), Some(DbTransactionStepResult::Executed(result)) if result.affected_rows == 0) {
            return Ok(None);
        }
        let edges = std::iter::once(forward).chain(reverse).map(|index| {
            match results.get(index) {
                Some(DbTransactionStepResult::Rows(rows)) => rows.first(),
                _ => None,
            }
            .ok_or_else(|| ServiceError::InternalError("approval did not return an edge".into()))
            .and_then(|row| required_u64(row, "id"))
        }).collect::<ServiceResult<Vec<_>>>()?;
        Ok(Some(edges))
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
