//! In-memory authority managers write operations.
use super::*;

/// Sorted approved manager set, owner excluded — the
/// same owner-exclusion predicate as the SQL
/// `pre_read_current_set` (Task-0 review carry-over).
fn memory_approved_managers(
    state: &MemoryAuthorityState,
    ctx: &MemoryWriteContext,
    owner: &str,
) -> Vec<String> {
    let mut members: Vec<String> = state
        .edges
        .iter()
        .filter(|(key, (status, ref_id))| {
            key.0 == ctx.env
                && key.1 == ctx.bot_id
                && key.2 != owner
                && key.3 == MemoryAuthorityEdgeKind::Manager
                && *status == MemoryAuthorityEdgeStatus::Approved
                && *ref_id == 0
        })
        .map(|(key, _)| key.2.clone())
        .collect();
    members.sort();
    members
}

/// Validate + normalize the sync input (spec §5.2, the
/// lenient-sync ruling; harness parity with the SQL
/// store): dedup FIRST over the WHOLE raw input and count
/// the 1,000 cap on that deduped original — including
/// members the filter below will skip — then split into
/// the valid (`human_*` actor shapes, sorted) and the
/// skipped members (unknown shapes never fail the sync).
fn memory_normalize_input(
    user_ids: &[String],
) -> ServiceResult<(Vec<String>, Vec<String>)> {
    let deduped: BTreeSet<String> = user_ids.iter().cloned().collect();
    if deduped.len() > MANAGER_INPUT_CAP {
        return Err(memory_input_limit());
    }
    let mut valid = Vec::with_capacity(deduped.len());
    let mut skipped = Vec::new();
    for user_id in deduped {
        if human_user_id_of_actor(&user_id).is_some() {
            valid.push(user_id);
        } else {
            skipped.push(user_id);
        }
    }
    Ok((valid, skipped))
}

pub(super) async fn manager_edit_impl(
    repo: &MemoryBotRepo,
    command: ManagerEdit,
) -> ServiceResult<ManagerSetChange> {
    // Human-only command (spec §5.1); trusted
    // services use the dedicated sync command.
    let operator_actor_id = match &command.mutation.actor {
        AuthorityActor::Human { user_id } => human_actor_id(user_id),
        _ => {
            return Err(memory_operator_forbidden(
                "single-item manager edit requires a Human actor; \
                 trusted services must use the dedicated sync command",
            ));
        }
    };
    let target_actor = human_user_id_of_actor(&command.user_id)
        .map(|user| human_actor_id(&user))
        .ok_or_else(|| {
            memory_human_unknown(format!(
                "manager target '{}' is not a Human actor id",
                command.user_id
            ))
        })?;
    let ctx = memory_require_live_bot(repo, &command.bot_id).await?;
    // One write guard spans the whole command (staged
    // clone → validate → mutate → swap): a concurrent
    // command cannot interleave and lose an update.
    let mut state_guard = repo.authority.write().await;
    // The Human registry is read INSIDE the span (lock
    // order authority → bots → deleted IDs, mirrors the
    // SQL store's in-transaction guards): a tombstone
    // racing the guard can never leak an edge to a
    // deleted Human.
    let live_humans = memory_live_humans(repo).await;
    let mut staged = state_guard.clone();
    memory_require_initialized(&staged, &ctx)?;
    let current_owner = memory_state_owner(&staged, &ctx);
    if current_owner == target_actor {
        return Err(memory_owner_not_manager_target());
    }
    let operator_edge = staged.edges.get(&(
        ctx.env.clone(),
        ctx.bot_id.clone(),
        operator_actor_id.clone(),
        MemoryAuthorityEdgeKind::Owner,
    ));
    let operator_manager_edge = staged.edges.get(&(
        ctx.env.clone(),
        ctx.bot_id.clone(),
        operator_actor_id.clone(),
        MemoryAuthorityEdgeKind::Manager,
    ));
    let operator_current = matches!(
        operator_edge,
        Some((MemoryAuthorityEdgeStatus::Approved, 0))
    ) || matches!(
        operator_manager_edge,
        Some((MemoryAuthorityEdgeStatus::Approved, 0))
    );
    if !operator_current {
        return Err(memory_operator_forbidden(&format!(
            "operator '{operator_actor_id}' holds no current owner/manager edge"
        )));
    }
    // Operator-survival gate (spec §3.1): the edge alone
    // authorizes nothing once the operator's Human ACTOR
    // row is gone — a tombstoned operator holding a
    // residual edge and a valid credential must not
    // grant or revoke manager rights. The snapshot is
    // read INSIDE this write span (the SQL store's
    // in-transaction guard shape), so a deletion racing
    // the command can never leak an edge.
    let operator_user =
        human_user_id_of_actor(&operator_actor_id).expect("operator shape");
    if !live_humans.contains(&operator_user) {
        return Err(memory_operator_forbidden(&format!(
            "operator '{operator_actor_id}' is not a live Human actor"
        )));
    }

    let target_current =
        staged
            .edges
            .get(&(
                ctx.env.clone(),
                ctx.bot_id.clone(),
                target_actor.clone(),
                MemoryAuthorityEdgeKind::Manager,
            ))
            .copied();
    // audit row writes use the mutation metadata.
    let actor_kind = command.mutation.actor.kind().as_str().to_string();
    let actor_id = command.mutation.actor.actor_id();
    let audit = (command.mutation.mutation_id.clone(), actor_kind, actor_id);

    let (added, removed) = match (command.action, target_current) {
        (ManagerEditAction::Grant, Some((MemoryAuthorityEdgeStatus::Approved, _))) => {
            return Ok(ManagerSetChange {
                added: 0,
                removed: 0,
                total: memory_state_total(&staged, &ctx),
            });
        }
        (ManagerEditAction::Revoke, Some((MemoryAuthorityEdgeStatus::Revoked, _))) => {
            return Ok(ManagerSetChange {
                added: 0,
                removed: 0,
                total: memory_state_total(&staged, &ctx),
            });
        }
        (ManagerEditAction::Revoke, None) => {
            return Ok(ManagerSetChange {
                added: 0,
                removed: 0,
                total: memory_state_total(&staged, &ctx),
            });
        }
        (ManagerEditAction::Grant, Some((MemoryAuthorityEdgeStatus::Revoked, _))) => {
            let target_user = human_user_id_of_actor(&target_actor)
                .expect("validated actor shape");
            // Strict edit target (spec §5.1): a live Human
            // ACTOR row must exist in the registry snapshot.
            if !live_humans.contains(&target_user) {
                return Err(memory_human_unknown(format!(
                    "manager target '{target_user}' is not a valid Human"
                )));
            }
            staged.edges.insert(
                (
                    ctx.env.clone(),
                    ctx.bot_id.clone(),
                    target_actor.clone(),
                    MemoryAuthorityEdgeKind::Manager,
                ),
                (MemoryAuthorityEdgeStatus::Approved, 0),
            );
            memory_append_audit(
                &mut staged,
                &ctx,
                "manager_restore",
                &audit.0,
                &audit.1,
                &audit.2,
                &target_actor,
                Some("revoked"),
                "approved",
                0,
            )?;
            (1, 0)
        }
        (ManagerEditAction::Grant, None) => {
            let target_user = human_user_id_of_actor(&target_actor)
                .expect("validated actor shape");
            // Strict edit target (spec §5.1): a live Human
            // ACTOR row must exist in the registry snapshot.
            if !live_humans.contains(&target_user) {
                return Err(memory_human_unknown(format!(
                    "manager target '{target_user}' is not a valid Human"
                )));
            }
            staged.edges.insert(
                (
                    ctx.env.clone(),
                    ctx.bot_id.clone(),
                    target_actor.clone(),
                    MemoryAuthorityEdgeKind::Manager,
                ),
                (MemoryAuthorityEdgeStatus::Approved, 0),
            );
            memory_append_audit(
                &mut staged,
                &ctx,
                "manager_grant",
                &audit.0,
                &audit.1,
                &audit.2,
                &target_actor,
                None,
                "approved",
                0,
            )?;
            (1, 0)
        }
        (ManagerEditAction::Revoke, Some((MemoryAuthorityEdgeStatus::Approved, _))) => {
            staged.edges.insert(
                (
                    ctx.env.clone(),
                    ctx.bot_id.clone(),
                    target_actor.clone(),
                    MemoryAuthorityEdgeKind::Manager,
                ),
                (MemoryAuthorityEdgeStatus::Revoked, 0),
            );
            memory_append_audit(
                &mut staged,
                &ctx,
                "manager_revoke",
                &audit.0,
                &audit.1,
                &audit.2,
                &target_actor,
                Some("approved"),
                "revoked",
                0,
            )?;
            (0, 1)
        }
    };
    let total = memory_state_total(&staged, &ctx);
    // Single atomic swap inside the write-guard span —
    // nothing half-written can leak and no committed
    // change can be lost to an interleaved command.
    *state_guard = staged;
    Ok(ManagerSetChange { added, removed, total })
}

fn memory_state_total(state: &MemoryAuthorityState, ctx: &MemoryWriteContext) -> u64 {
    let owner = memory_state_owner(state, ctx);
    memory_approved_managers(state, ctx, &owner).len() as u64
}

/// Append one audit row; a duplicated
/// `(env, mutation_id, sequence)` row fails (the
/// memory counterpart of the UNIQUE constraint).
#[allow(clippy::too_many_arguments)]
pub(in super::super) fn memory_append_audit(
    state: &mut MemoryAuthorityState,
    ctx: &MemoryWriteContext,
    action: &str,
    mutation_id: &str,
    actor_kind: &str,
    actor_id: &str,
    subject_id: &str,
    before_state: Option<&str>,
    after_state: &str,
    sequence: u64,
) -> ServiceResult<()> {
    if state.audit.iter().any(|row| {
        row.env == ctx.env
            && row.mutation_id == mutation_id
            && row.sequence == sequence
    }) {
        return Err(memory_audit_conflict(mutation_id, sequence));
    }
    state.audit.push(MemoryAuthorityAuditRow {
        env: ctx.env.clone(),
        bot_id: ctx.bot_id.clone(),
        mutation_id: mutation_id.to_string(),
        sequence,
        action: action.to_string(),
        actor_kind: actor_kind.to_string(),
        actor_id: actor_id.to_string(),
        subject_id: subject_id.to_string(),
        before_state: before_state.map(str::to_string),
        after_state: after_state.to_string(),
        created_ms: now_ms(),
    });
    Ok(())
}

pub(super) async fn manager_sync_impl(
    repo: &MemoryBotRepo,
    command: ManagerSync,
) -> ServiceResult<ManagerSetChange> {
    // sync 可信应用专用 (spec §5.2).
    if command.mutation.actor.kind() != AuthorityActorKind::Service {
        return Err(memory_operator_forbidden(
            "full-set manager sync is trusted-service only; \
             Human operators use the single-item manager commands",
        ));
    }
    let (typed_input, malformed) = memory_normalize_input(&command.user_ids)?;
    let mutation_id = command.mutation.mutation_id.clone();
    if !malformed.is_empty() {
        warn!(
            env = %resolve_env(),
            bot_id = %command.bot_id,
            mutation_id = %mutation_id,
            skipped = ?malformed,
            "manager sync skipped non-Human-actor input members"
        );
    }
    // Lenient target classification (spec §5.2): a
    // missing/tombstoned bot is a zeros no-op with a warn
    // log; version 0 (inside the span below) still
    // hard-rejects.
    let Some(ctx) = memory_bot_ctx_opt(repo, &command.bot_id).await? else {
        warn!(
            env = %resolve_env(),
            bot_id = %command.bot_id,
            mutation_id = %mutation_id,
            input_size = command.user_ids.len(),
            "manager sync target bot is missing; returning zeros"
        );
        return Ok(ManagerSetChange {
            added: 0,
            removed: 0,
            total: 0,
        });
    };
    // One write guard spans the whole command (staged
    // clone → validate → mutate → swap).
    let mut state_guard = repo.authority.write().await;
    // Live-Human partition facts read INSIDE the span
    // (lock order authority → bots → deleted IDs, the
    // memory twin of the SQL in-transaction guards): a
    // tombstone racing the guard can never leak an edge
    // to a deleted Human.
    let live_humans = memory_live_humans(repo).await;
    let mut staged = state_guard.clone();
    memory_require_initialized(&staged, &ctx)?;
    let current_owner = memory_state_owner(&staged, &ctx);
    let input_owner_excluded: Vec<String> = typed_input
        .iter()
        .filter(|actor| *actor != &current_owner)
        .cloned()
        .collect();
    // Lenient partition (spec §5.2): members with no live
    // Human ACTOR row are filtered out of the applied
    // remainder with a warn log — the final set always
    // equals the valid remainder, so an unknown-only input
    // clears the set.
    let mut skipped_users: Vec<String> = Vec::new();
    let mut input: Vec<String> = Vec::new();
    for actor in &input_owner_excluded {
        let user = human_user_id_of_actor(actor)
            .expect("normalized actor shape");
        if live_humans.contains(&user) {
            input.push(actor.clone());
        } else {
            skipped_users.push(user);
        }
    }
    if !skipped_users.is_empty() {
        warn!(
            env = %resolve_env(),
            bot_id = %command.bot_id,
            mutation_id = %mutation_id,
            skipped = ?skipped_users,
            "manager sync skipped input members with no live \
             Human actor row"
        );
    }
    let current = memory_approved_managers(&staged, &ctx, &current_owner);
    if current.len() as u64 > MANAGER_STOCK_BOUND {
        return Err(memory_stock_limit(current.len() as u64));
    }
    let current_set: HashSet<&String> =
        current.iter().collect();
    let input_set: HashSet<&String> = input.iter().collect();
    let mut removed: Vec<String> = current
        .iter()
        .filter(|actor| !input_set.contains(*actor))
        .cloned()
        .collect();
    removed.sort();
    let mut added: Vec<String> = input
        .iter()
        .filter(|actor| !current_set.contains(*actor))
        .cloned()
        .collect();
    added.sort();
    let change = ManagerSetChange {
        added: added.len() as u64,
        removed: removed.len() as u64,
        total: input.len() as u64,
    };

    let actor_kind = command.mutation.actor.kind().as_str().to_string();
    let actor_id = command.mutation.actor.actor_id();
    let mutation_id = command.mutation.mutation_id.clone();
    // Sequences: removed (sorted) first, then added
    // (sorted) — same sorted-diff shape as the SQL
    // store.
    let mut sequence = 0u64;
    for member in &removed {
        staged.edges.insert(
            (
                ctx.env.clone(),
                ctx.bot_id.clone(),
                member.clone(),
                MemoryAuthorityEdgeKind::Manager,
            ),
            (MemoryAuthorityEdgeStatus::Revoked, 0),
        );
        memory_append_audit(
            &mut staged,
            &ctx,
            "manager_revoke",
            &mutation_id,
            &actor_kind,
            &actor_id,
            member,
            Some("approved"),
            "revoked",
            sequence,
        )?;
        sequence += 1;
    }
    for member in &added {
        // The adds are a subset of the valid (registry-filtered)
        // remainder — no second existence pass here.
        let edge = (
            ctx.env.clone(),
            ctx.bot_id.clone(),
            member.clone(),
            MemoryAuthorityEdgeKind::Manager,
        );
        let restoring = staged
            .edges
            .get(&edge)
            .copied()
            == Some((MemoryAuthorityEdgeStatus::Revoked, 0));
        staged.edges.insert(edge, (MemoryAuthorityEdgeStatus::Approved, 0));
        if restoring {
            memory_append_audit(
                &mut staged,
                &ctx,
                "manager_restore",
                &mutation_id,
                &actor_kind,
                &actor_id,
                member,
                Some("revoked"),
                "approved",
                sequence,
            )?;
        } else {
            memory_append_audit(
                &mut staged,
                &ctx,
                "manager_grant",
                &mutation_id,
                &actor_kind,
                &actor_id,
                member,
                None,
                "approved",
                sequence,
            )?;
        }
        sequence += 1;
    }

    // Single atomic swap inside the write-guard span —
    // a failure above discarded the staged clone, and no
    // interleaved command can lose this commit.
    *state_guard = staged;
    Ok(change)
}
