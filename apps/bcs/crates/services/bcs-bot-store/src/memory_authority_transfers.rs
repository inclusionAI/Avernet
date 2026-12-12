//! In-memory authority transfers write operations.
use super::*;

// ==================== Task-3 transfer write path ====================
//
// One write-guard span per command (`clone →
// validate → mutate → swap`), mirroring the SQL
// transaction guards at the state-map level: same
// static actor gates, same §6.4 classification, same
// lazy closures committed BEFORE the conflict is
// returned, same audit actions and JSON state
// strings. No other lock or await is taken inside
// the span — the whole command is pure in-memory
// computation, so concurrent commands commit-
// serialize like the SQL Bot-row lock (spec §7).
//
// The single span also closes the pre-read-to-
// write window structurally: classification and
// mutation observe and mutate ONE cloned state
// under one exclusive guard, so a command racing
// a same-key recreation is ALWAYS classified
// against the winner's committed state (review
// Important#1 — the SQL_create typed per-row
// guard parity is not needed here by
// construction).

/// The audit state string shares its exact spelling
/// with the SQL store (harness-pinned).
pub(in super::super) fn transfer_audit_state(
    status: &str,
    from_owner_actor_id: &str,
    version: u64,
) -> String {
    format!(
        "{{\"status\":\"{status}\",\"from_owner\":\"{from_owner_actor_id}\",\"version\":{version}}}"
    )
}

/// Decisions on a missing row / initiation targeting
/// the current owner: a clean state denial (Task 5
/// maps the pinned code to 409).
fn transfer_state_denial(detail: String) -> ServiceError {
    ServiceError::Conflict(format!(
        "{}: {detail}",
        AuthorityConflictCode::TransferStateConflict.as_str()
    ))
}

/// Fixed system identity for in-command lazy
/// closures (spec §4.4; mirrors the SQL store).
pub(in super::super) const CLOSING_SYSTEM_ACTOR: &str = "system_transfer_close";

/// Refresh window (spec §4.3: expires_at = 本轮
/// requested_at + 七天).
const SEVEN_DAYS_MS: u64 = 7 * 24 * 3600 * 1_000;

/// Effective-now status: pending past expiry reads
/// expired WITHOUT being rewritten (the GET lens;
/// Task-1).
fn effective_transfer_status(
    row: &MemoryTransferRow,
    now: u64,
) -> TransferStatus {
    if row.status == TransferStatus::Pending && now >= row.expires_at {
        TransferStatus::Expired
    } else {
        row.status
    }
}

/// Lazy-closure kinds of a dead pending (spec §6.4).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum MemoryClosureKind {
    Expire,
    InvalidateOwnerChanged,
}

impl MemoryClosureKind {
    fn status_str(self) -> &'static str {
        match self {
            MemoryClosureKind::Expire => "expired",
            MemoryClosureKind::InvalidateOwnerChanged => "invalidated",
        }
    }

    fn row_status(self) -> TransferStatus {
        match self {
            MemoryClosureKind::Expire => TransferStatus::Expired,
            MemoryClosureKind::InvalidateOwnerChanged => {
                TransferStatus::Invalidated
            }
        }
    }

    fn audit_action(self) -> &'static str {
        match self {
            MemoryClosureKind::Expire => "transfer_expire",
            MemoryClosureKind::InvalidateOwnerChanged => {
                "transfer_invalidate"
            }
        }
    }

    fn reason(self) -> &'static str {
        match self {
            MemoryClosureKind::Expire => "transfer_expired",
            MemoryClosureKind::InvalidateOwnerChanged => "owner_changed",
        }
    }

}

/// Static actor gates per action (spec §6.1 dual
/// admission; mirrors the SQL Store's gates). `None`
/// actor id = the trusted-app decision (no Human
/// identity).
fn transfer_operator(
    command: &TransferCommand,
) -> ServiceResult<(Option<String>, AuthorityActorKind)> {
    let target = command.key.target_owner_actor_id.clone();
    human_user_id_of_actor(&target).ok_or_else(|| {
        memory_human_unknown(format!(
            "transfer target '{target}' is not a Human actor id"
        ))
    })?;
    let actor = &command.mutation.actor;
    match (actor, command.action) {
        (
            AuthorityActor::Human { user_id },
            TransferAction::RequestOrRefresh,
        ) => Ok((Some(human_actor_id(user_id)), AuthorityActorKind::Human)),
        (AuthorityActor::Human { user_id }, TransferAction::Accept)
        | (AuthorityActor::Human { user_id }, TransferAction::Reject) => {
            if human_actor_id(user_id) != target {
                return Err(memory_operator_forbidden(&format!(
                    "transfer decision by '{}' does not match the \
                     target '{target}'",
                    human_actor_id(user_id)
                )));
            }
            Ok((Some(human_actor_id(user_id)), AuthorityActorKind::Human))
        }
        (AuthorityActor::Service { .. }, TransferAction::Accept)
        | (AuthorityActor::Service { .. }, TransferAction::Reject) => {
            Ok((Some(actor.actor_id()), AuthorityActorKind::Service))
        }
        (AuthorityActor::Human { user_id }, TransferAction::Cancel) => {
            Ok((Some(human_actor_id(user_id)), AuthorityActorKind::Human))
        }
        _ => Err(memory_operator_forbidden(&format!(
            "{:?} actors may not perform transfer {:?} on bot {}",
            actor.kind(),
            command.action,
            command.key.bot_id
        ))),
    }
}

/// An other-target pending row that still blocks
/// the initiation (the `transfer_pending`
/// conflict source): LIVE means fresh at `now`
/// AND matching the current round.
fn other_valid_pending(
    row: &MemoryTransferRow,
    now: u64,
    owner: &str,
    version: u64,
) -> bool {
    row.status == TransferStatus::Pending
        && now < row.expires_at
        && row.from_owner_actor_id == owner
        && row.expected_ownership_version == version
}

/// One edge write on the staged state: set the edge
/// row to the wanted status (insert when it does not
/// exist yet — the memory projection has no separate
/// revoked-row reuse requirement beyond status).
pub(in super::super) fn memory_set_edge(
    staged: &mut MemoryAuthorityState,
    ctx: &MemoryWriteContext,
    actor: &str,
    kind: MemoryAuthorityEdgeKind,
    status: MemoryAuthorityEdgeStatus,
) {
    staged.edges.insert(
        (
            ctx.env.clone(),
            ctx.bot_id.clone(),
            actor.to_string(),
            kind,
        ),
        (status, 0),
    );
}

/// The Task-3 transfer command on the memory
/// projection. Outcome contract identical to the SQL
/// store (harness parity; plan §3).
pub(super) async fn transfer_change_impl(
    repo: &MemoryBotRepo,
    command: TransferCommand,
) -> ServiceResult<TransferOutcome> {
    let TransferCommand {
        key,
        action,
        mutation,
    } = command;
    let (operator_actor, operator_kind) = transfer_operator(&TransferCommand {
        key: key.clone(),
        action,
        mutation: mutation.clone(),
    })?;
    // Live-bot gate before the span (same shape as
    // the manager commands).
    let ctx = memory_require_live_bot(repo, &key.bot_id).await?;
    // One write guard spans the whole command (staged
    // clone → validate → mutate → swap).
    let mut state_guard = repo.authority.write().await;
    // The target-survival registry read lives INSIDE the
    // span (lock order authority → bots → deleted IDs),
    // matching the SQL in-transaction survival guards.
    let live_humans = memory_live_humans(repo).await;
    let now = now_ms();
    let mut staged = state_guard.clone();
    let version = memory_require_initialized(&staged, &ctx)?;
    let owner = memory_state_owner(&staged, &ctx);
    // The target must remain a valid surviving Human
    // (spec §6.2/§6.3): a live Human ACTOR row in the
    // registry snapshot.
    let target_user =
        human_user_id_of_actor(&key.target_owner_actor_id)
            .expect("validated target shape");
    if !live_humans.contains(&target_user) {
        return Err(memory_human_unknown(format!(
            "transfer target '{}' is not a valid Human",
            key.target_owner_actor_id
        )));
    }
    // A HUMAN operator must be a live Human as well (spec
    // §3.1, read against the SAME in-span snapshot): the
    // residual edge of a tombstoned operator grants no
    // initiation, cancellation, or decision.
    if let Some(operator) = operator_actor.as_deref() {
        if let Some(operator_user) = human_user_id_of_actor(operator) {
            if !live_humans.contains(&operator_user) {
                return Err(memory_operator_forbidden(&format!(
                    "transfer operator '{operator}' is not a live Human actor"
                )));
            }
        }
    }
    let mutation_id = mutation.mutation_id.clone();
    let actor_kind = operator_kind.as_str();
    let actor_id = operator_actor
        .clone()
        .unwrap_or_else(|| mutation.actor.actor_id());

    let row_key = (
        ctx.env.clone(),
        key.bot_id.clone(),
        key.target_owner_actor_id.clone(),
    );

    match action {
        TransferAction::RequestOrRefresh => {
            // Initiation policy: Human current-owner only
            // (spec §6.2).
            let Some(operator) = operator_actor.clone() else {
                return Err(memory_operator_forbidden(
                    "transfer initiation is a Human (current-owner) \
                     command",
                ));
            };
            if operator != owner {
                return Err(memory_operator_forbidden(&format!(
                    "transfer initiation requires the current owner; \
                     '{operator}' is not '{owner}'"
                )));
            }
            if key.target_owner_actor_id == owner {
                return Err(transfer_state_denial(format!(
                    "transfer target '{}' is the current owner of bot '{}'",
                    key.target_owner_actor_id, key.bot_id
                )));
            }
            let row = staged.transfers.get(&row_key).cloned();
            let effective =
                row.as_ref().map(|row| effective_transfer_status(row, now));
            let (over_row, closure, change) = match (&row, effective) {
                (None, _) => (false, None, TransferChange::Created),
                (Some(_), Some(TransferStatus::Pending)) => {
                    let row = row.as_ref().expect("pending row");
                    if row.from_owner_actor_id == owner
                        && row.expected_ownership_version == version
                    {
                        // Valid same-snapshot pending →
                        // refresh (spec §6.2).
                        let refreshed = MemoryTransferRow {
                            requested_at: now,
                            expires_at: now + SEVEN_DAYS_MS,
                            updated_at: now,
                            ..row.clone()
                        };
                        memory_append_audit(
                            &mut staged,
                            &ctx,
                            "transfer_refresh",
                            &mutation_id,
                            actor_kind,
                            &actor_id,
                            &key.target_owner_actor_id,
                            None,
                            &transfer_audit_state(
                                "pending", &owner, version,
                            ),
                            0,
                        )?;
                        staged.transfers.insert(row_key, refreshed);
                        // Single atomic swap; the staged
                        // state is the committed one.
                        *state_guard = staged;
                        let view = state_guard
                            .transfers
                            .get(&(
                                ctx.env.clone(),
                                key.bot_id.clone(),
                                key.target_owner_actor_id.clone(),
                            ))
                            .map(|row| view_from_row(row, now))
                            .expect("row just written");
                        return Ok(TransferOutcome::Applied {
                            transfer: view,
                            change: TransferChange::Updated,
                        });
                    }
                    // Valid pending with a mismatched
                    // snapshot: close invalidated first.
                    (true, Some(MemoryClosureKind::InvalidateOwnerChanged), TransferChange::Created)
                }
                (_, Some(TransferStatus::Expired))
                    if row
                        .as_ref()
                        .map(|row| {
                            row.status == TransferStatus::Pending
                        })
                        .unwrap_or(false) =>
                {
                    // Stored pending past expiry: close
                    // expired first.
                    (true, Some(MemoryClosureKind::Expire), TransferChange::Created)
                }
                (Some(_), _) => {
                    // Terminal: same-target
                    // re-initiation reuses the row.
                    (true, None, TransferChange::Created)
                }
            };
            // Every other-target pending classifies
            // (spec §6.2): a LIVE one (fresh AND matching
            // the current round) blocks the initiation —
            // a no-write conflict needs no commit. A DEAD
            // one (expired, or owner/version mismatched)
            // is closed BEFORE the new round is created,
            // mirroring the SQL store's in-transaction
            // closure: the per-bot pending slot must not
            // keep answering for a stale round.
            let mut live_other: Option<MemoryTransferRow> =
                None;
            let mut dead_others: Vec<(
                (String, String, String),
                MemoryClosureKind,
                MemoryTransferRow,
            )> = Vec::new();
            for (other_key, other_row) in staged.transfers.iter()
            {
                if other_key.0 != ctx.env
                    || other_key.1 != ctx.bot_id
                    || other_key.2 == key.target_owner_actor_id
                    || other_row.status
                        != TransferStatus::Pending
                {
                    continue;
                }
                if other_valid_pending(
                    other_row,
                    now,
                    &owner,
                    version,
                ) {
                    if live_other.is_none() {
                        live_other = Some(other_row.clone());
                    }
                    continue;
                }
                let kind = if now >= other_row.expires_at {
                    // Past expiry (the same kind
                    // precedence the same-target
                    // closure uses).
                    MemoryClosureKind::Expire
                } else {
                    // Fresh by time; the round no
                    // longer matches (ABA).
                    MemoryClosureKind::InvalidateOwnerChanged
                };
                dead_others
                    .push((other_key.clone(), kind, other_row.clone()));
            }
            // Deterministic audit order (the SQL
            // pre-read orders by target).
            dead_others.sort_by(|a, b| a.0.2.cmp(&b.0.2));
            if let Some(other) = live_other {
                let view = view_from_row(&other, now);
                return Ok(TransferOutcome::Conflict {
                    transfer: view,
                    code: AuthorityConflictCode::TransferPending,
                });
            }
            let mut sequence = 0u64;
            if let Some(kind) = closure {
                let row = row.as_ref().expect("closure needs the row");
                memory_append_audit(
                    &mut staged,
                    &ctx,
                    kind.audit_action(),
                    &mutation_id,
                    AuthorityActorKind::System.as_str(),
                    CLOSING_SYSTEM_ACTOR,
                    &key.target_owner_actor_id,
                    Some(
                        &transfer_audit_state(
                            "pending",
                            &row.from_owner_actor_id,
                            row.expected_ownership_version,
                        )
                        .clone(),
                    ),
                    &transfer_audit_state(
                        kind.status_str(),
                        &row.from_owner_actor_id,
                        row.expected_ownership_version,
                    ),
                    sequence,
                )?;
                staged.transfers.insert(
                    row_key.clone(),
                    MemoryTransferRow {
                        status: kind.row_status(),
                        decided_at: Some(now),
                        decided_by_kind: Some(AuthorityActorKind::System),
                        decided_by_id: Some(
                            CLOSING_SYSTEM_ACTOR.to_string(),
                        ),
                        reason: Some(kind.reason().to_string()),
                        updated_at: now,
                        ..row.clone()
                    },
                );
                sequence += 1;
            }
            for (dead_key, dead_kind, dead_row) in &dead_others {
                memory_append_audit(
                    &mut staged,
                    &ctx,
                    dead_kind.audit_action(),
                    &mutation_id,
                    AuthorityActorKind::System.as_str(),
                    CLOSING_SYSTEM_ACTOR,
                    &dead_key.2,
                    Some(
                        &transfer_audit_state(
                            "pending",
                            &dead_row.from_owner_actor_id,
                            dead_row.expected_ownership_version,
                        )
                        .clone(),
                    ),
                    &transfer_audit_state(
                        dead_kind.status_str(),
                        &dead_row.from_owner_actor_id,
                        dead_row.expected_ownership_version,
                    ),
                    sequence,
                )?;
                staged.transfers.insert(
                    dead_key.clone(),
                    MemoryTransferRow {
                        status: dead_kind.row_status(),
                        decided_at: Some(now),
                        decided_by_kind: Some(
                            AuthorityActorKind::System,
                        ),
                        decided_by_id: Some(
                            CLOSING_SYSTEM_ACTOR.to_string(),
                        ),
                        reason: Some(dead_kind.reason().to_string()),
                        updated_at: now,
                        ..dead_row.clone()
                    },
                );
                sequence += 1;
            }
            let next_row = match row.as_ref() {
                Some(row) => MemoryTransferRow {
                    from_owner_actor_id: owner.clone(),
                    expected_ownership_version: version,
                    status: TransferStatus::Pending,
                    requested_at: now,
                    expires_at: now + SEVEN_DAYS_MS,
                    updated_at: now,
                    decided_at: None,
                    decided_by_kind: None,
                    decided_by_id: None,
                    reason: None,
                    result_ownership_version: None,
                    bot_name_snapshot: None,
                    ..row.clone()
                },
                None => MemoryTransferRow {
                    bot_id: key.bot_id.clone(),
                    target_owner_actor_id: key
                        .target_owner_actor_id
                        .clone(),
                    from_owner_actor_id: owner.clone(),
                    expected_ownership_version: version,
                    status: TransferStatus::Pending,
                    requested_at: now,
                    expires_at: now + SEVEN_DAYS_MS,
                    updated_at: now,
                    decided_at: None,
                    decided_by_kind: None,
                    decided_by_id: None,
                    reason: None,
                    result_ownership_version: None,
                    bot_name_snapshot: None,
                },
            };
            memory_append_audit(
                &mut staged,
                &ctx,
                "transfer_request",
                &mutation_id,
                actor_kind,
                &actor_id,
                &key.target_owner_actor_id,
                None,
                &transfer_audit_state("pending", &owner, version),
                sequence,
            )?;
            staged.transfers.insert(row_key.clone(), next_row);
            // Single atomic swap inside the span.
            *state_guard = staged;
            let view = state_guard
                .transfers
                .get(&(
                    ctx.env.clone(),
                    key.bot_id.clone(),
                    key.target_owner_actor_id.clone(),
                ))
                .map(|row| view_from_row(row, now))
                .expect("row just written");
            let _ = over_row;
            Ok(TransferOutcome::Applied {
                transfer: view,
                change,
            })
        }
        TransferAction::Accept
        | TransferAction::Reject
        | TransferAction::Cancel => {
            transfer_decision_memory(
                &mut staged,
                &mut state_guard,
                &ctx,
                &row_key,
                action,
                operator_actor.as_deref(),
                operator_kind,
                owner.as_str(),
                version,
                &mutation_id,
                &actor_id,
                now,
            )
        }
    }
}

/// The decision half of the transfer command (spec
/// §6.3/§6.4). Runs inside the caller's single
/// write-guard span: `staged` is mutated and swapped
/// over `state_guard` only when a real change
/// commits.
#[allow(clippy::too_many_arguments)]
fn transfer_decision_memory(
    staged: &mut MemoryAuthorityState,
    state_guard: &mut MemoryAuthorityState,
    ctx: &MemoryWriteContext,
    row_key: &(String, String, String),
    action: TransferAction,
    operator_actor: Option<&str>,
    operator_kind: AuthorityActorKind,
    owner: &str,
    version: u64,
    mutation_id: &str,
    actor_id: &str,
    now: u64,
) -> ServiceResult<TransferOutcome> {
    let target = row_key.2.clone();
    let Some(row) = staged.transfers.get(row_key).cloned() else {
        return Err(transfer_state_denial(format!(
            "no transfer row exists for bot '{}' and target '{target}'",
            ctx.bot_id
        )));
    };
    if action == TransferAction::Cancel {
        // 重复取消只核验本行发起 Human；操作 pending 的
        // 取消还必须核验当前 owner (spec §6.4).
        let identity_ok = operator_kind == AuthorityActorKind::Human
            && operator_actor == Some(row.from_owner_actor_id.as_str());
        let still_owner = operator_kind == AuthorityActorKind::Human
            && operator_actor == Some(owner);
        let on_live_pending = row.status == TransferStatus::Pending
            && effective_transfer_status(&row, now)
                == TransferStatus::Pending;
        if !identity_ok || (on_live_pending && !still_owner) {
            return Err(memory_operator_forbidden(&format!(
                "transfer cancel by '{:?}' is not the row initiator",
                operator_actor
            )));
        }
    }
    let effective = effective_transfer_status(&row, now);
    match effective {
        TransferStatus::Pending => {
            if row.from_owner_actor_id != owner
                || row.expected_ownership_version != version
            {
                // Owner/version mismatch: close
                // invalidated, audit committed BEFORE the
                // conflict returns (spec §6.4).
                memory_append_audit(
                    staged,
                    ctx,
                    "transfer_invalidate",
                    mutation_id,
                    AuthorityActorKind::System.as_str(),
                    CLOSING_SYSTEM_ACTOR,
                    &target,
                    Some(transfer_audit_state(
                        "pending",
                        &row.from_owner_actor_id,
                        row.expected_ownership_version,
                    ).as_str()),
                    &transfer_audit_state(
                        "invalidated",
                        &row.from_owner_actor_id,
                        row.expected_ownership_version,
                    ),
                    0,
                )?;
                let closed = MemoryTransferRow {
                    status: TransferStatus::Invalidated,
                    decided_at: Some(now),
                    decided_by_kind: Some(AuthorityActorKind::System),
                    decided_by_id: Some(CLOSING_SYSTEM_ACTOR.to_string()),
                    reason: Some("owner_changed".to_string()),
                    updated_at: now,
                    ..row.clone()
                };
                staged.transfers.insert(row_key.clone(), closed);
                *state_guard = staged.clone();
                let view = state_guard
                    .transfers
                    .get(row_key)
                    .map(|row| view_from_row(row, now))
                    .expect("row just closed");
                return Ok(TransferOutcome::Conflict {
                    transfer: view,
                    code: AuthorityConflictCode::OwnerChanged,
                });
            }
            apply_decision_memory(
                staged,
                state_guard,
                ctx,
                row_key,
                action,
                operator_kind,
                owner,
                version,
                mutation_id,
                actor_id,
                &row,
                now,
            )?
        }
        TransferStatus::Expired if row.status == TransferStatus::Pending => {
            memory_append_audit(
                staged,
                ctx,
                "transfer_expire",
                mutation_id,
                AuthorityActorKind::System.as_str(),
                CLOSING_SYSTEM_ACTOR,
                &target,
                Some(transfer_audit_state(
                    "pending",
                    &row.from_owner_actor_id,
                    row.expected_ownership_version,
                ).as_str()),
                &transfer_audit_state(
                    "expired",
                    &row.from_owner_actor_id,
                    row.expected_ownership_version,
                ),
                0,
            )?;
            let closed = MemoryTransferRow {
                status: TransferStatus::Expired,
                decided_at: Some(now),
                decided_by_kind: Some(AuthorityActorKind::System),
                decided_by_id: Some(CLOSING_SYSTEM_ACTOR.to_string()),
                reason: Some("transfer_expired".to_string()),
                updated_at: now,
                ..row.clone()
            };
            staged.transfers.insert(row_key.clone(), closed);
            *state_guard = staged.clone();
            let view = state_guard
                .transfers
                .get(row_key)
                .map(|row| view_from_row(row, now))
                .expect("row just closed");
            return Ok(TransferOutcome::Conflict {
                transfer: view,
                code: AuthorityConflictCode::TransferExpired,
            });
        }
        TransferStatus::Expired => {
            return memory_terminal_conflict(
                state_guard,
                staged,
                row_key,
                &row,
                now,
                AuthorityConflictCode::TransferExpired,
            );
        }
        TransferStatus::Invalidated => {
            return memory_terminal_conflict(
                state_guard,
                staged,
                row_key,
                &row,
                now,
                AuthorityConflictCode::OwnerChanged,
            );
        }
        TransferStatus::Accepted
        | TransferStatus::Rejected
        | TransferStatus::Cancelled => {
            let repeat = matches!(
                (row.status, action),
                (TransferStatus::Accepted, TransferAction::Accept)
                    | (TransferStatus::Rejected, TransferAction::Reject)
                    | (TransferStatus::Cancelled, TransferAction::Cancel)
            );
            if repeat {
                // Same decision repeated by an eligible
                // caller: 200-style no-write Unchanged.
                return Ok(TransferOutcome::Applied {
                    transfer: view_from_row(&row, now),
                    change: TransferChange::Unchanged,
                });
            }
            let view = view_from_row(&row, now);
            return Ok(TransferOutcome::Conflict {
                transfer: view,
                code: AuthorityConflictCode::TransferStateConflict,
            });
        }
    };
    let view = state_guard
        .transfers
        .get(row_key)
        .map(|row| view_from_row(row, now))
        .expect("row just decided");
    Ok(TransferOutcome::Applied {
        transfer: view,
        change: TransferChange::Updated,
    })
}

/// A no-write terminal conflict re-read from the
/// committed state (nothing swapped).
fn memory_terminal_conflict(
    state_guard: &MemoryAuthorityState,
    _staged: &MemoryAuthorityState,
    row_key: &(String, String, String),
    row: &MemoryTransferRow,
    now: u64,
    code: AuthorityConflictCode,
) -> ServiceResult<TransferOutcome> {
    let view = state_guard
        .transfers
        .get(row_key)
        .map(|committed| view_from_row(committed, now))
        .unwrap_or_else(|| view_from_row(row, now));
    Ok(TransferOutcome::Conflict { transfer: view, code })
}

/// Apply an accept/reject/cancel decision to the
/// staged state (spec §6.3 for accept: old owner edge
/// revoked, target owner edge created/restored,
/// version +1, the new owner's manager edge removed,
/// the old owner added as a normal manager, row
/// accepted, audit). Other managers are untouched.
#[allow(clippy::too_many_arguments)]
fn apply_decision_memory(
    staged: &mut MemoryAuthorityState,
    state_guard: &mut MemoryAuthorityState,
    ctx: &MemoryWriteContext,
    row_key: &(String, String, String),
    action: TransferAction,
    operator_kind: AuthorityActorKind,
    owner: &str,
    version: u64,
    mutation_id: &str,
    actor_id: &str,
    row: &MemoryTransferRow,
    now: u64,
) -> ServiceResult<TransferStatus> {
    let target = row_key.2.clone();
    let (status, audit_action) = match action {
        TransferAction::Accept => {
            // Edge-state classification on the staged
            // clone (mirrors the SQL pre-read + guards:
            // the staged state IS the guard).
            let target_owner_edge = staged.edges.get(&(
                ctx.env.clone(),
                ctx.bot_id.clone(),
                target.clone(),
                MemoryAuthorityEdgeKind::Owner,
            ));
            match target_owner_edge {
                Some((MemoryAuthorityEdgeStatus::Approved, _)) => {
                    return Err(owner_integrity_error_message(format!(
                        "bot {} target '{target}' already holds an \
                         approved owner edge",
                        ctx.bot_id
                    )));
                }
                Some((MemoryAuthorityEdgeStatus::Revoked, _)) => {
                    // Restore the revoked owner row.
                    memory_set_edge(
                        staged,
                        ctx,
                        &target,
                        MemoryAuthorityEdgeKind::Owner,
                        MemoryAuthorityEdgeStatus::Approved,
                    );
                }
                None => {
                    memory_set_edge(
                        staged,
                        ctx,
                        &target,
                        MemoryAuthorityEdgeKind::Owner,
                        MemoryAuthorityEdgeStatus::Approved,
                    );
                }
            }
            // Old owner: revoke the owner edge.
            memory_set_edge(
                staged,
                ctx,
                owner,
                MemoryAuthorityEdgeKind::Owner,
                MemoryAuthorityEdgeStatus::Revoked,
            );
            // Old owner becomes a normal manager
            // (approved edges stay, revoked rows restore,
            // absent rows insert).
            memory_set_edge(
                staged,
                ctx,
                owner,
                MemoryAuthorityEdgeKind::Manager,
                MemoryAuthorityEdgeStatus::Approved,
            );
            // The new owner's manager edge is removed
            // (spec §6.3 step 3) so no stale
            // owner+manager edge can resurface.
            memory_set_edge(
                staged,
                ctx,
                &target,
                MemoryAuthorityEdgeKind::Manager,
                MemoryAuthorityEdgeStatus::Revoked,
            );
            // Version +1 — the only command that grows
            // the internal version (spec §4.2).
            staged
                .ownership_versions
                .insert(
                    (ctx.env.clone(), ctx.bot_id.clone()),
                    version + 1,
                );
            ("accepted", "transfer_accept")
        }
        TransferAction::Reject => ("rejected", "transfer_reject"),
        TransferAction::Cancel => ("cancelled", "transfer_cancel"),
        TransferAction::RequestOrRefresh => {
            unreachable!("apply covers decisions only")
        }
    };
    let decided_status = if action == TransferAction::Accept {
        TransferStatus::Accepted
    } else if action == TransferAction::Reject {
        TransferStatus::Rejected
    } else {
        TransferStatus::Cancelled
    };
    let decided = MemoryTransferRow {
        status: decided_status,
        decided_at: Some(now),
        decided_by_kind: Some(operator_kind),
        decided_by_id: Some(actor_id.to_string()),
        result_ownership_version: if action == TransferAction::Accept {
            Some(version + 1)
        } else {
            None
        },
        updated_at: now,
        ..row.clone()
    };
    memory_append_audit(
        staged,
        ctx,
        audit_action,
        mutation_id,
        operator_kind.as_str(),
        actor_id,
        &target,
        Some(transfer_audit_state(
            "pending",
            &row.from_owner_actor_id,
            row.expected_ownership_version,
        ).as_str()),
        &transfer_audit_state(
            status,
            if action == TransferAction::Accept {
                &target
            } else {
                &row.from_owner_actor_id
            },
            if action == TransferAction::Accept {
                version + 1
            } else {
                version
            },
        ),
        0,
    )?;
    staged
        .transfers
        .insert(row_key.clone(), decided);
    // Single atomic swap inside the span.
    *state_guard = staged.clone();
    Ok(decided_status)
}
