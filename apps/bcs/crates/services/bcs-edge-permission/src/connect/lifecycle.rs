//! Connect request lifecycle and listing.
use super::*;

/// Bot↔Bot creation stores a generated reverse row for the second directed
/// edge. It is not an independent request from the peer and must not be exposed
/// as one. A genuine peer-initiated request has `created_by == from_id`.
fn is_internal_reverse_connect(request: &PermissionRequest) -> bool {
    request.request_kind == RequestKind::Connect && request.created_by != request.from_id
}

#[async_trait]
impl ConnectService for DbConnectService {
    async fn create_connect(
        &self,
        caller: &str,
        to_bot: &str,
        message: Option<String>,
        request_auth: Option<RequestAuthHeaders>,
    ) -> ServiceResult<ConnectResult> {
        // 1. Self-add guard.
        if caller == to_bot {
            return Err(ServiceError::CannotAddSelf);
        }

        // 2. Direction validity (D3): only Human→Bot and Bot↔Bot are valid.
        let caller_kind = actor_kind_of(caller);
        let target_kind = actor_kind_of(to_bot);
        let valid_direction = match (caller_kind, target_kind) {
            (ActorKind::Human, ActorKind::Bot) => true,
            (ActorKind::Bot, ActorKind::Bot) => true,
            _ => false,
        };
        if !valid_direction {
            return Err(ServiceError::InvalidOperation {
                message: format!(
                    "unsupported connect direction: caller={:?} kind={:?}, to_bot={:?} kind={:?} \
                     (valid: Human→Bot, Bot↔Bot)",
                    caller, caller_kind, to_bot, target_kind
                ),
                request_id: None,
            });
        }

        // 3. Load target bot config.
        let cfg = self
            .bot_config
            .get(to_bot, &self.env)
            .await
            .ok_or_else(|| ServiceError::BotNotFound(to_bot.to_string()))?;

        let same_owner = match &self.collaboration_registry {
            Some(registry) => registry.collaboration_owner(&[caller.into(), to_bot.into()]).await?.is_some(),
            None => false,
        };
        // 4. Idempotency: already friends → Approved (no new ids).
        if self.edge_grants.has_friend_edge(caller, to_bot, &self.env).await? {
            return Ok(ConnectResult {
                request_ids: vec![],
                edge_ids: vec![],
                status: ConnectStatus::Approved,
                auto_accepted: false,
            });
        }
        // Idempotency: pending connect already exists in this direction →
        // Pending (don't re-insert, don't 409 — return the existing state).
        let pending = self.find_pending_connect(caller, to_bot).await?;
        if !pending.is_empty() {
            let mut request_ids: Vec<String> = pending
                .iter()
                .filter(|request| !is_internal_reverse_connect(request))
                .map(|request| request.request_id.clone())
                .collect();
            if request_ids.is_empty() {
                // A peer creating in the opposite direction finds our generated
                // reverse mirror. Return the original logical request instead
                // of an internal ID that cannot be decided directly.
                request_ids = self
                    .find_pending_connect(to_bot, caller)
                    .await?
                    .into_iter()
                    .filter(|request| !is_internal_reverse_connect(request))
                    .map(|request| request.request_id)
                    .collect();
            }
            if request_ids.is_empty() {
                return Err(ServiceError::InternalError(
                    "pending connect pair has no user-authored request".to_string(),
                ));
            }
            return Ok(ConnectResult {
                request_ids,
                edge_ids: vec![],
                status: ConnectStatus::Pending,
                auto_accepted: false,
            });
        }

        // 5. Existing visibility/status gates.
        // Bots collaborate under `visibility`; humans add under `user_visibility`
        // (mirrors /bots/search viewer-kind selection). `visibility=private`
        // blocks bot→bot collaboration; `user_visibility=private` blocks human→bot
        // add. The bot-facing `visibility` no longer gates human callers, so a
        // `visibility=private` + `user_visibility=public` bot stays human-addable.
        if cfg.status == "hidden" {
            return Err(ServiceError::BotHidden(to_bot.to_string()));
        }
        if caller_kind == ActorKind::Bot && !same_owner && is_private_visibility(&cfg.visibility) {
            return Err(ServiceError::PrivateBotCannotCollaborate);
        }
        if caller_kind == ActorKind::Human && !same_owner && is_private_visibility(&cfg.user_visibility) {
            return Err(ServiceError::Forbidden(format!(
                "bot '{to_bot}' is not human-addable"
            )));
        }

        if caller_kind == ActorKind::Human && !same_owner && normalize_policy_value(&cfg.user_visibility) == "protected" {
            let user_friend_scope = bot_friend_ext_view_scope_user_friend_deps(&cfg.friend_ext);
            if !user_friend_scope.is_empty()
                && !self
                    .actor_department_matches_friend_scope(caller, &user_friend_scope, request_auth.as_ref())
                    .await
            {
                return Err(ServiceError::Forbidden(format!(
                    "caller '{caller}' is not within target bot '{to_bot}' friend scope"
                )));
            }
        }
        if caller_kind == ActorKind::Bot && !same_owner && normalize_policy_value(&cfg.visibility) == "protected" {
            let agent_friend_scope = bot_friend_ext_view_scope_agent_friend_deps(&cfg.friend_ext);
            if !agent_friend_scope.is_empty()
                && !self
                    .actor_department_matches_friend_scope(caller, &agent_friend_scope, request_auth.as_ref())
                    .await
            {
                return Err(ServiceError::Forbidden(format!(
                    "bot owner '{caller}' is not within target bot '{to_bot}' friend scope"
                )));
            }
        }

        let friend_strategy = normalize_policy_value(&cfg.friend_check_in_strategy);
        let dept_free_auto_approved = friend_strategy == "dept_free"
            && self
                .caller_department_matches_friend_allowlist(caller, &cfg, request_auth.as_ref())
                .await;
        let needs_approval = !(same_owner || friend_strategy == "open" || dept_free_auto_approved);
        // Dispatch on the caller-appropriate visibility: bots on `visibility`,
        // humans on `user_visibility`. The matching `private` case is rejected
        // above for that kind, so only public/protected reach here in practice.
        let collab_visibility = if same_owner { "protected".to_string() } else if caller_kind == ActorKind::Human {
            normalize_policy_value(&cfg.user_visibility)
        } else {
            normalize_policy_value(&cfg.visibility)
        };
        match collab_visibility.as_str() {
            "public" | "protected" => {
                if needs_approval {
                    let request_ids = self
                        .insert_pending_connect(caller, to_bot, caller_kind, target_kind, message.clone())
                        .await?;
                    // Spec §12.3: the pending rows are already written and the
                    // friend request must stay runnable, so a notification
                    // transport failure (e.g. backend intake rejects the call)
                    // degrades to warn+skip instead of failing the create.
                    if let Err(error) = self
                        .emit_friend_connect_notification(
                            FriendConnectNotificationKind::ApprovalRequested,
                            request_ids.clone(),
                            caller,
                            to_bot,
                            self.target_notification_recipients(to_bot, &cfg).await,
                            message.as_deref(),
                            request_auth.clone(),
                        )
                        .await
                    {
                        warn!(
                            error = %error,
                            request_ids = ?request_ids,
                            target_bot_id = %to_bot,
                            "friend connect notification failed; continuing without it"
                        );
                    }
                    Ok(ConnectResult {
                        request_ids,
                        edge_ids: vec![],
                        status: ConnectStatus::Pending,
                        auto_accepted: false,
                    })
                } else {
                    let approval_edges = self
                        .connect_approval_edges(caller, to_bot, caller_kind, target_kind)
                        .await?;
                    let (request_ids, edge_ids) = self
                        .insert_approved_connect_requests(
                            caller,
                            to_bot,
                            caller_kind,
                            target_kind,
                            "auto",
                            approval_edges,
                            message.as_deref(),
                        )
                        .await?;

                    // 11c: best-effort friend-auth-sync grant trigger (auto-
                    // approve, human→bot). Principal = the applicant (caller),
                    // since the auto-approve is decided on visibility/allowlist,
                    // not a separate owner action.
                    if caller_kind == ActorKind::Human && target_kind == ActorKind::Bot {
                        let owner_work_no = self
                            .owner_work_no_from_bot_config(&to_bot, &self.env)
                            .await
                            .unwrap_or_default();
                        let command = FriendAuthSyncCommand {
                            env: self.env.clone(),
                            bot_id: to_bot.to_string(),
                            owner_work_no,
                            human_work_no: caller
                                .strip_prefix("human_")
                                .unwrap_or(&caller)
                                .to_string(),
                            action: FriendAuthSyncAction::Grant,
                            request_id: request_ids.first().map(|s| s.to_string()),
                            request_auth: request_auth.clone(),
                        };
                        if let Err(err) = self.friend_auth_sync.sync(command).await {
                            warn!(
                                error = %err,
                                bot_id = %to_bot,
                                "friend-auth-sync grant (auto) failed"
                            );
                        }
                    }

                    Ok(ConnectResult {
                        request_ids,
                        edge_ids,
                        status: ConnectStatus::Approved,
                        auto_accepted: true,
                    })
                }
            }
            other => Err(ServiceError::InvalidOperation {
                message: format!("unsupported bot visibility '{other}' for '{to_bot}'"),
                request_id: None,
            }),
        }
    }

    async fn approve(
        &self,
        request_id: &str,
        decider: &str,
        request_auth: Option<RequestAuthHeaders>,
    ) -> ServiceResult<Vec<u64>> {
        let req = self
            .requests
            .get_strict(request_id, &self.env)
            .await?
            .ok_or_else(|| {
                self.log_request_lookup_miss("approve", request_id, Some(decider));
                ServiceError::FriendRequestNotFound(request_id.to_string())
            })?;

        if is_internal_reverse_connect(&req) {
            return Err(ServiceError::Forbidden(format!(
                "request '{}' is a generated reverse mirror and cannot be decided directly",
                req.request_id
            )));
        }

        if let Some(registry) = &self.collaboration_registry {
            registry.collaboration_owner(&[req.from_id.clone(), req.to_id.clone()]).await?;
        }

        // Only pending requests can be approved.
        if req.status == RequestStatus::Approved {
            // Historical approval is not evidence of a current friendship for
            // either actor direction; an approved replay never recreates edges.
            if !self.edge_grants.has_friend_edge(&req.from_id, &req.to_id, &self.env).await? {
                return Ok(vec![]);
            }
            return Ok(req.edge_id.into_iter().collect());
        }
        if req.status != RequestStatus::Pending {
            return Err(ServiceError::CannotAcceptRejected);
        }
        if req.request_kind != RequestKind::Connect {
            return Err(ServiceError::InvalidOperation {
                message: format!(
                    "approve: request {} is not a connect request (kind={:?})",
                    req.request_id, req.request_kind
                ),
                request_id: Some(req.request_id.to_string()),
            });
        }

        let caller = req.from_id.clone();
        let to_bot = req.to_id.clone();
        let caller_kind = actor_kind_of(&caller);
        let target_kind = actor_kind_of(&to_bot);

        let reverse_request_id = if caller_kind == ActorKind::Bot && target_kind == ActorKind::Bot {
            let generated = self
                .requests
                .find_generated_reverse_connect(&to_bot, &caller, &self.env)
                .await?
                .filter(|request| is_internal_reverse_connect(request))
                .ok_or_else(|| ServiceError::InternalError(format!(
                    "approve: Bot↔Bot request {} has no generated reverse row",
                    req.request_id
                )))?;
            Some(generated.request_id)
        } else {
            None
        };
        let approval_edges = self
            .connect_approval_edges(&caller, &to_bot, caller_kind, target_kind)
            .await?;
        let decision = self.requests.decide_connect(ConnectDecisionCommand {
            request_id: req.request_id.clone(),
            env: self.env.clone(),
            status: RequestStatus::Approved,
            decided_by: decider.to_string(),
            decision_reason: None,
            reverse_request_id,
            approval_edges,
        }).await?;
        let edge_ids = match decision {
            ConnectDecisionOutcome::Applied { edge_ids } => edge_ids,
            ConnectDecisionOutcome::NotPending => {
                let committed = self.requests.get_strict(request_id, &self.env).await?.ok_or_else(|| {
                    ServiceError::FriendRequestNotFound(request_id.to_string())
                })?;
                match committed.status {
                    RequestStatus::Approved => {
                        if self.edge_grants.has_friend_edge(&committed.from_id, &committed.to_id, &self.env).await? {
                            return Ok(committed.edge_id.into_iter().collect());
                        }
                        return Ok(vec![]);
                    }
                    RequestStatus::Rejected | RequestStatus::Cancelled => {
                        return Err(ServiceError::CannotAcceptRejected);
                    }
                    RequestStatus::Pending => {
                        return Err(ServiceError::InternalError(format!(
                            "approve: request {request_id} remained pending after decision contention"
                        )));
                    }
                }
            }
        };

        // 11b: best-effort friend-auth-sync grant trigger (manual approve,
        // human→bot). The inbound principal (owner doing the approving) is
        // forwarded so the backend can authenticate the work-order call.
        if caller_kind == ActorKind::Human && target_kind == ActorKind::Bot {
            let owner_work_no = self
                .owner_work_no_from_bot_config(&to_bot, &self.env)
                .await
                .unwrap_or_default();
            let command = FriendAuthSyncCommand {
                env: self.env.clone(),
                bot_id: to_bot.clone(),
                owner_work_no,
                human_work_no: caller
                    .strip_prefix("human_")
                    .unwrap_or(&caller)
                    .to_string(),
                action: FriendAuthSyncAction::Grant,
                request_id: Some(request_id.to_string()),
                request_auth: request_auth.clone(),
            };
            if let Err(err) = self.friend_auth_sync.sync(command).await {
                warn!(
                    error = %err,
                    bot_id = %to_bot,
                    "friend-auth-sync grant (manual) failed"
                );
            }
        }

        Ok(edge_ids)
    }

    async fn reject(
        &self,
        request_id: &str,
        decider: &str,
        reason: Option<String>,
    ) -> ServiceResult<()> {
        let req = self
            .requests
            .get_strict(request_id, &self.env)
            .await?
            .ok_or_else(|| {
                self.log_request_lookup_miss("reject", request_id, Some(decider));
                ServiceError::FriendRequestNotFound(request_id.to_string())
            })?;

        if is_internal_reverse_connect(&req) {
            return Err(ServiceError::Forbidden(format!(
                "request '{}' is a generated reverse mirror and cannot be decided directly",
                req.request_id
            )));
        }

        if req.status == RequestStatus::Approved {
            return Err(ServiceError::CannotRejectAccepted);
        }
        if req.status != RequestStatus::Pending {
            // Already rejected/cancelled — idempotent no-op.
            return Ok(());
        }

        let reverse_request_id = if actor_kind_of(&req.from_id) == ActorKind::Bot
            && actor_kind_of(&req.to_id) == ActorKind::Bot
            && req.request_kind == RequestKind::Connect
        {
            self.requests
                .find_generated_reverse_connect(&req.to_id, &req.from_id, &self.env)
                .await?
                .filter(|reverse| is_internal_reverse_connect(reverse))
                .map(|reverse| reverse.request_id)
        } else {
            None
        };
        let outcome = self.requests.decide_connect(ConnectDecisionCommand {
            request_id: req.request_id,
            env: self.env.clone(),
            status: RequestStatus::Rejected,
            decided_by: decider.to_string(),
            decision_reason: reason,
            reverse_request_id,
            approval_edges: vec![],
        }).await?;
        if outcome == ConnectDecisionOutcome::NotPending {
            let committed = self.requests.get_strict(request_id, &self.env).await?.ok_or_else(|| {
                ServiceError::FriendRequestNotFound(request_id.to_string())
            })?;
            return match committed.status {
                RequestStatus::Approved => Err(ServiceError::CannotRejectAccepted),
                RequestStatus::Rejected | RequestStatus::Cancelled => Ok(()),
                RequestStatus::Pending => Err(ServiceError::InternalError(format!(
                    "reject: request {request_id} remained pending after decision contention"
                ))),
            };
        }
        Ok(())
    }

    async fn cancel(&self, request_id: &str) -> ServiceResult<()> {
        let req = self
            .requests
            .get_strict(request_id, &self.env)
            .await?
            .ok_or_else(|| {
                self.log_request_lookup_miss("cancel", request_id, None);
                ServiceError::FriendRequestNotFound(request_id.to_string())
            })?;

        // Idempotent: an already-cancelled or rejected request is a no-op Ok
        // (spec: "已 rejected/cancelled 幂等"). Only pending requests can be
        // transitioned to Cancelled; an Approved request cannot be cancelled
        // (that's an unfriend/revoke, not a cancel).
        match req.status {
            RequestStatus::Pending => {}
            RequestStatus::Cancelled | RequestStatus::Rejected => return Ok(()),
            RequestStatus::Approved => {
                return Err(ServiceError::InvalidOperation {
                    message: format!(
                        "cancel: request {} is approved (cancel not allowed; use revoke_friend)",
                        req.request_id
                    ),
                    request_id: Some(req.request_id.to_string()),
                });
            }
        }

        // The trait passes only request_id; use the request's own `created_by`
        // as the decider (the original requester is the one withdrawing).
        let decider = req.created_by.clone();
        let reverse_request_id = if actor_kind_of(&req.from_id) == ActorKind::Bot
            && actor_kind_of(&req.to_id) == ActorKind::Bot
            && req.request_kind == RequestKind::Connect
        {
            self.requests
                .find_generated_reverse_connect(&req.to_id, &req.from_id, &self.env)
                .await?
                .filter(|reverse| is_internal_reverse_connect(reverse))
                .map(|reverse| reverse.request_id)
        } else {
            None
        };
        let outcome = self.requests.decide_connect(ConnectDecisionCommand {
            request_id: req.request_id,
            env: self.env.clone(),
            status: RequestStatus::Cancelled,
            decided_by: decider,
            decision_reason: Some("cancelled by caller".into()),
            reverse_request_id,
            approval_edges: vec![],
        }).await?;
        if outcome == ConnectDecisionOutcome::NotPending {
            let committed = self.requests.get_strict(request_id, &self.env).await?.ok_or_else(|| {
                ServiceError::FriendRequestNotFound(request_id.to_string())
            })?;
            return match committed.status {
                RequestStatus::Cancelled | RequestStatus::Rejected => Ok(()),
                RequestStatus::Approved => Err(ServiceError::InvalidOperation {
                    message: format!("cancel: request {request_id} is approved (cancel not allowed; use revoke_friend)"),
                    request_id: Some(request_id.to_string()),
                }),
                RequestStatus::Pending => Err(ServiceError::InternalError(format!(
                    "cancel: request {request_id} remained pending after decision contention"
                ))),
            };
        }
        Ok(())
    }

    async fn get_request(&self, request_id: &str) -> ServiceResult<PermissionRequest> {
        self.requests
            .get_strict(request_id, &self.env)
            .await?
            .ok_or_else(|| {
                self.log_request_lookup_miss("get_request", request_id, None);
                ServiceError::FriendRequestNotFound(request_id.to_string())
            })
    }

    async fn revoke_friend(
        &self,
        caller: &str,
        target: &str,
        request_auth: Option<RequestAuthHeaders>,
    ) -> ServiceResult<Vec<u64>> {
        // The store owns strict default-profile selection and relation-wide
        // atomicity; no optional profile reads or per-edge partial writes here.
        let revoked = self
            .edge_grants
            .revoke_friend_relation(caller, target, &self.env)
            .await?;

        // 11d: best-effort friend-auth-sync revoke trigger (human→bot). The
        // inbound principal (the user doing the unfriend) is forwarded so the
        // backend can authenticate the work-order teardown call.
        let caller_kind = actor_kind_of(caller);
        let target_kind = actor_kind_of(target);
        if !revoked.is_empty() && caller_kind == ActorKind::Human && target_kind == ActorKind::Bot {
            let owner_work_no = self
                .owner_work_no_from_bot_config(target, &self.env)
                .await
                .unwrap_or_default();
            let command = FriendAuthSyncCommand {
                env: self.env.clone(),
                bot_id: target.to_string(),
                owner_work_no,
                human_work_no: caller
                    .strip_prefix("human_")
                    .unwrap_or(caller)
                    .to_string(),
                action: FriendAuthSyncAction::Revoke,
                request_id: None,
                request_auth: request_auth.clone(),
            };
            if let Err(err) = self.friend_auth_sync.sync(command).await {
                warn!(
                    error = %err,
                    bot_id = %target,
                    "friend-auth-sync revoke failed (best-effort)"
                );
            }
        }

        // TODO(installment-5): spec §4.1 models unfriend as a Revoke-kind
        // request that the owner directly approves; this direct-revoke path is
        // sufficient for T13. The revoke-request flow can layer on later.

        Ok(revoked)
    }

    /// Owner-initiated removal (bot friend roster): the same friend-edge
    /// selection as `revoke_friend`, but every candidate transitions through
    /// the atomic conditional revoke — only edges THIS call transitioned
    /// count, so concurrent removals transition exactly once. A non-empty
    /// transition set then emits one `RemovedByOwner` notice (best-effort).
    /// The auth-sync teardown runs exactly like `revoke_friend`: the
    /// owner-removal orientation keeps the human first
    /// so the human→bot trigger still fires.
    async fn revoke_friend_as_owner(
        &self,
        first: &str,
        second: &str,
        request_auth: Option<RequestAuthHeaders>,
    ) -> ServiceResult<Vec<u64>> {
        let revoked = self
            .edge_grants
            .revoke_friend_relation(first, second, &self.env)
            .await?;

        // 11d: best-effort friend-auth-sync revoke trigger (human→bot), same
        // as `revoke_friend`.
        if !revoked.is_empty()
            && actor_kind_of(first) == ActorKind::Human
            && actor_kind_of(second) == ActorKind::Bot
        {
            let owner_work_no = self
                .owner_work_no_from_bot_config(second, &self.env)
                .await
                .unwrap_or_default();
            let command = FriendAuthSyncCommand {
                env: self.env.clone(),
                bot_id: second.to_string(),
                owner_work_no,
                human_work_no: first
                    .strip_prefix("human_")
                    .unwrap_or(first)
                    .to_string(),
                action: FriendAuthSyncAction::Revoke,
                request_id: None,
                request_auth: request_auth.clone(),
            };
            if let Err(err) = self.friend_auth_sync.sync(command).await {
                warn!(
                    error = %err,
                    bot_id = %second,
                    "friend-auth-sync revoke failed (best-effort)"
                );
            }
        }

        // No real transition → silent no-op (idempotent re-remove / lost
        // race): a notice would lie about a removal that did not happen.
        if revoked.is_empty() {
            return Ok(revoked);
        }

        // One `RemovedByOwner` notice for the transitioned set, addressed to
        // the removed party (or the removed Bot's CURRENT owner). The
        // applicant actor drives the adapter's HUMAN2BOT/BOT2BOT event-type
        // split (pinned by the bcs crate's payload tests).
        let request_ids: Vec<String> = revoked.iter().map(u64::to_string).collect();
        let notified = match actor_kind_of(first) {
            ActorKind::Human => {
                let staff_no = first.strip_prefix("human_").unwrap_or(first).to_string();
                self.emit_friend_connect_notification(
                    FriendConnectNotificationKind::RemovedByOwner,
                    request_ids.clone(),
                    first,
                    second,
                    vec![staff_no],
                    None,
                    request_auth,
                )
                .await
            }
            ActorKind::Bot => match self.bot_config.get(second, &self.env).await {
                Some(cfg) => {
                    let recipients = self.target_notification_recipients(second, &cfg).await;
                    self.emit_friend_connect_notification(
                        FriendConnectNotificationKind::RemovedByOwner,
                        request_ids.clone(),
                        second,
                        first,
                        recipients,
                        None,
                        request_auth,
                    )
                    .await
                }
                None => {
                    warn!(
                        bot_id = %second,
                        env = %self.env,
                        "RemovedByOwner notice skipped: the removed Bot's config \
                         is unavailable; recipients are unresolvable"
                    );
                    Ok(())
                }
            },
        };
        // Best-effort (Review Focus #4): a notification failure must not roll
        // back the removal — the edges already transitioned.
        if let Err(error) = notified {
            warn!(
                error = %error,
                request_ids = ?request_ids,
                first = %first,
                second = %second,
                "RemovedByOwner notification failed; continuing without it"
            );
        }
        Ok(revoked)
    }

    async fn list_friends(&self, actor: &str) -> ServiceResult<Vec<FriendListEntry>> {
        let ids = self.edge_grants.list_friends(actor, &self.env).await?;
        let entries = ids
            .into_iter()
            .map(|id| FriendListEntry {
                actor_id: id.clone(),
                // TODO(installment-3): enrich name/summary/is_online via the
                // bot registry / presence port. Left None for now; the plan
                // marks enrichment as optional for T13.
                name: None,
                summary: None,
                is_online: false,
                kind: actor_kind_of(&id),
            })
            .collect();
        Ok(entries)
    }

    async fn list_friends_paginated(
        &self,
        actor: &str,
        query: FriendListQuery,
    ) -> ServiceResult<FriendEntriesPage> {
        let page = self.edge_grants.list_friends_paginated(actor, &self.env, query).await?;
        let items = page.items.into_iter().map(|id| FriendListEntry {
            kind: actor_kind_of(&id),
            actor_id: id,
            name: None,
            summary: None,
            is_online: false,
        }).collect();
        Ok(FriendEntriesPage { items, total: page.total })
    }

    async fn find_human_friend_bots(
        &self,
        human_id: &str,
        bot_ids: &[String],
    ) -> ServiceResult<HashSet<String>> {
        self.edge_grants.find_human_friend_bots(human_id, &self.env, bot_ids).await
    }

    async fn list_requests(
        &self,
        actor: &str,
        direction: RequestDirection,
        status: Option<RequestStatus>,
        page: u32,
        page_size: u32,
    ) -> ServiceResult<RequestsPage> {
        // Received: to_id == actor (inbox). Sent: from_id == actor (outbox).
        // All: inbox ∪ sent, deduped by request_id. Each branch is backed by a
        // repo call; status is pushed down to SQL where possible (the All
        // union filters in memory after the two repo calls, since the two
        // queries are independent and a single SQL UNION would bypass the
        // repo-port abstraction).
        let all: Vec<PermissionRequest> = match direction {
            RequestDirection::Received => {
                self.requests.list_inbox(actor, &self.env, status).await?
            }
            RequestDirection::Sent => {
                self.requests.list_sent(actor, &self.env, status).await?
            }
            RequestDirection::All => {
                let inbox = self.requests.list_inbox(actor, &self.env, status).await?;
                let sent = self.requests.list_sent(actor, &self.env, status).await?;
                // Dedup by request_id (a self-connect Bot↔Bot produces two
                // rows for the same pair, but request_ids are unique per row,
                // so dedup only collapses the identity overlap where the same
                // request is both from+to — which cannot happen here; this is
                // defensive). Each repo list is already `gmt_modified DESC`,
                // so chaining inbox then sent preserves recency within each
                // direction (a global re-sort would need a row timestamp the
                // domain `PermissionRequest` no longer carries).
                let mut seen: HashSet<String> =
                    HashSet::new();
                let mut combined: Vec<PermissionRequest> = Vec::with_capacity(
                    inbox.len() + sent.len(),
                );
                for r in inbox.into_iter().chain(sent.into_iter()) {
                    if seen.insert(r.request_id.clone()) {
                        combined.push(r);
                    }
                }
                combined
            }
        };

        // Hide generated reverse Connect rows before computing totals or
        // slicing the page. They implement the second directed edge, not a
        // second user-facing request from the peer.
        let all: Vec<PermissionRequest> = all
            .into_iter()
            .filter(|request| !is_internal_reverse_connect(request))
            .collect();
        let total = all.len() as u32;
        let page_size = if page_size == 0 { 20 } else { page_size };
        let page = if page == 0 { 1 } else { page };
        let start = ((page - 1) * page_size) as usize;
        let items = if start >= all.len() {
            Vec::new()
        } else {
            let end = (start + page_size as usize).min(all.len());
            all[start..end].to_vec()
        };

        Ok(RequestsPage {
            items,
            total,
            page,
            page_size,
        })
    }

    async fn find_pending_self_connect(
        &self,
        caller: &str,
        to: &str,
    ) -> ServiceResult<Option<PermissionRequest>> {
        // Bounded existence read (LIMIT 1 at the store): the legacy
        // duplicate-pending guard must not page the caller's whole history.
        self.requests
            .find_request_strict(
                caller,
                to,
                &self.env,
                RequestKind::Connect,
                RequestStatus::Pending,
                caller,
            )
            .await
    }
}
