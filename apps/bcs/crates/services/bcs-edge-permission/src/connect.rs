//! DB-backed `ConnectService` for the edge-permission model.
//!
//! Moved verbatim from `lib.rs` during the crate split; see the
//! crate-level module docs for the D3 edge rules and spec links.

mod audit;

use std::collections::HashSet;
use std::sync::Arc;

use async_trait::async_trait;
use tracing::{info, warn};
use uuid::Uuid;
use bcs_domain::actor::ActorKind;
use bcs_domain::edge_permission::{
    EdgeGrant, EdgeStatus,
    FriendListEntry, GrantKind, OriginatorPolicyType, PermissionRequest, RequestKind,
    RequestStatus,
};
use bcs_service_api::application::connect::{
    ConnectResult, ConnectService, ConnectStatus, FriendEntriesPage, FriendListQuery, RequestDirection, RequestsPage,
};
use bcs_service_api::port::{
    FriendAuthSyncAction, FriendAuthSyncCommand, FriendAuthSyncPort,
    FriendConnectIdentity, FriendConnectNotificationCommand, FriendConnectNotificationKind,
    FriendConnectParty,
    FriendConnectNotificationPort,
};
use bcs_service_api::RequestAuthHeaders;
use bcs_service_api::port::repo::{
    BotActorConfigRepoPort, BotAuthorityRepoPort, ConnectCreationOutcome, ConnectDecisionCommand, ConnectDecisionOutcome,
    EdgeGrantRepoPort, PermissionProfileRepoPort, PermissionRequestRepoPort,
};
use bcs_service_api::{ServiceError, ServiceResult};
use bcs_user_directory_api::{UserDirectoryLookupContext, UserDirectoryPlugin};

/// Keep the public forward ID a simple v4 UUID. The generated mirror uses the
/// same random payload in the disjoint v8 namespace: an immutable one-to-one
/// link, without a new column or a deployment-time backfill of older requests.
fn mirror_id(forward: Uuid) -> String {
    uuid::Builder::from_custom_bytes(*forward.as_bytes()).into_uuid().simple().to_string()
}

fn creation_result(outcome: ConnectCreationOutcome, ids: Vec<String>, auto: bool) -> (ConnectResult, bool) {
    let created = matches!(outcome, ConnectCreationOutcome::Created(_));
    let (request_ids, edge_ids, status) = match outcome {
        ConnectCreationOutcome::Created(edges) => (ids, edges, if auto { ConnectStatus::Approved } else { ConnectStatus::Pending }),
        ConnectCreationOutcome::ExistingPending(id) => (vec![id], vec![], ConnectStatus::Pending),
        ConnectCreationOutcome::AlreadyFriends => (vec![], vec![], ConnectStatus::Approved),
    };
    (ConnectResult { request_ids, edge_ids, status, auto_accepted: auto && created }, created)
}

/// DB-backed `ConnectService` implementation.
///
/// Holds the four repo ports (injected as `Arc<dyn ...>`) plus the
/// env-isolation string. The env is a service-level concern (the composition
/// root knows which environment this process serves); the `ConnectService`
/// trait methods carry no env parameter, so the service owns it.
pub struct DbConnectService {
    collaboration_registry: Option<Arc<dyn bcs_service_api::BotRegistryCoreService>>,
    edge_grants: Arc<dyn EdgeGrantRepoPort>,
    profiles: Arc<dyn PermissionProfileRepoPort>,
    requests: Arc<dyn PermissionRequestRepoPort>,
    bot_config: Arc<dyn BotActorConfigRepoPort>,
    user_directory: Option<Arc<dyn UserDirectoryPlugin>>,
    friend_connect_notification: Arc<dyn FriendConnectNotificationPort>,
    /// BCS→backend friend-auth-sync; used by Task 11 triggers (grant/revoke).
    friend_auth_sync: Arc<dyn FriendAuthSyncPort>,
    /// Strict authority reads for the CURRENT owner: friend-request
    /// notifications must reach the owner edge holder, not the historical
    /// `created_by` fact (ownership may have been transferred since).
    /// `None` = degrade to the `created_by` fallback (tests that do not
    /// seed authority state).
    authority: Option<Arc<dyn BotAuthorityRepoPort>>,
    env: String,
}

impl DbConnectService {
    pub fn with_collaboration_registry(mut self, registry: Arc<dyn bcs_service_api::BotRegistryCoreService>) -> Self {
        self.collaboration_registry = Some(registry);
        self
    }

    pub fn new(
        edge_grants: Arc<dyn EdgeGrantRepoPort>,
        profiles: Arc<dyn PermissionProfileRepoPort>,
        requests: Arc<dyn PermissionRequestRepoPort>,
        bot_config: Arc<dyn BotActorConfigRepoPort>,
        user_directory: Option<Arc<dyn UserDirectoryPlugin>>,
        friend_connect_notification: Arc<dyn FriendConnectNotificationPort>,
        friend_auth_sync: Arc<dyn FriendAuthSyncPort>,
        env: String,
    ) -> Self {
        Self {
            collaboration_registry: None,
            edge_grants,
            profiles,
            requests,
            bot_config,
            user_directory,
            friend_connect_notification,
            friend_auth_sync,
            authority: None,
            env,
        }
    }

    /// The env this service is scoped to.
    pub fn env(&self) -> &str {
        &self.env
    }

    /// Inject the strict authority read port used to resolve the CURRENT
    /// owner for friend-request notifications. Builder style (consumes and
    /// returns self) so the existing `new` signature and all current callers
    /// stay untouched; the composition root wires it.
    pub fn with_bot_authority_port(
        mut self,
        authority: Option<Arc<dyn BotAuthorityRepoPort>>,
    ) -> Self {
        self.authority = authority;
        self
    }

    /// All friend endpoints share this boundary, including idempotent decisions.
    /// A different permission workflow's ID is not a friend request ID.
    async fn load_connect_request(
        &self,
        request_id: &str,
        operation: &str,
        decider: Option<&str>,
    ) -> ServiceResult<PermissionRequest> {
        self.requests.get_strict(request_id, &self.env).await?
            .filter(|row| row.request_kind == RequestKind::Connect)
            .ok_or_else(|| {
                self.log_request_lookup_miss(operation, request_id, decider);
                ServiceError::FriendRequestNotFound(request_id.to_string())
            })
    }

    fn log_request_lookup_miss(&self, operation: &str, request_id: &str, extra: Option<&str>) {
        match extra {
            Some(extra) => warn!(
                env = %self.env,
                operation = %operation,
                request_id = %request_id,
                extra = %extra,
                "permission request lookup missed"
            ),
            None => warn!(
                env = %self.env,
                operation = %operation,
                request_id = %request_id,
                "permission request lookup missed"
            ),
        }
    }
}

/// Id-by-prefix actor-kind discriminator (D11).
///
/// `human_` prefix → [`ActorKind::Human`]; anything else (composite ids with
/// `:` AND bare BCS-native bot uuids without `:`) → [`ActorKind::Bot`]. The
/// direction-validity gate in `create_connect` is what rejects invalid
/// directions (Human↔Human / Bot→Human) — not this helper.
pub(super) fn actor_kind_of(id: &str) -> ActorKind {
    if id.starts_with("human_") {
        ActorKind::Human
    } else {
        ActorKind::Bot
    }
}

fn normalize_policy_value(value: &str) -> String {
    value.trim().to_ascii_lowercase()
}

fn department_matches_allowlist_entry(actual: &str, allowed: &str) -> bool {
    actual == allowed || actual.starts_with(&format!("{allowed}-"))
}

fn is_private_visibility(value: &str) -> bool {
    matches!(normalize_policy_value(value).as_str(), "private")
}

/// Match label of a department-scope allowlist entry. The legacy form is a
/// bare string kept verbatim after trim; the new form is a
/// `{deptNo, deptName}` object (also accepting dept_no/dept_name/name keys):
/// the department name wins by key order, falling back to the department code
/// when no name is present.
///
/// Entries that yield no department (blank strings, misspelled or unrelated
/// object fields, other shapes) are dropped with a WARN recording the key,
/// index and raw entry — silently reading the allowlist as empty once routed
/// in-scope approval-exempt applicants into the approval flow with no trace,
/// so every drop must leave a record.
fn friend_ext_scope_entry_match_label(item: &serde_json::Value) -> Option<String> {
    if let Some(value) = item.as_str() {
        let trimmed = value.trim();
        return if trimmed.is_empty() { None } else { Some(trimmed.to_owned()) };
    }
    let object = item.as_object()?;
    ["deptName", "dept_name", "name", "deptNo", "dept_no"]
        .into_iter()
        .find_map(|key| object.get(key).and_then(|value| value.as_str()).map(str::trim))
        .filter(|label| !label.is_empty())
        .map(str::to_owned)
}

fn bot_friend_ext_scope_friend_deps(
    friend_ext: &serde_json::Map<String, serde_json::Value>,
    key: &str,
) -> HashSet<String> {
    friend_ext
        .get(key)
        .and_then(|value| value.as_array())
        .map(|items| {
            let mut deps: HashSet<String> = HashSet::new();
            for (index, item) in items.iter().enumerate() {
                if let Some(label) = friend_ext_scope_entry_match_label(item) {
                    deps.insert(label);
                } else {
                    warn!(
                        friend_ext_key = key,
                        entry_index = index,
                        entry_kind = %item,
                        "friend_ext scope entry yielded no department: expected a department string or a {{deptNo, deptName}} object",
                    );
                }
            }
            deps
        })
        .unwrap_or_default()
}

pub(crate) fn bot_friend_ext_no_check_scope_friend_deps(
    friend_ext: &serde_json::Map<String, serde_json::Value>,
) -> HashSet<String> {
    bot_friend_ext_scope_friend_deps(friend_ext, "no_check_scope_friend_deps")
}

pub(crate) fn bot_friend_ext_view_scope_user_friend_deps(
    friend_ext: &serde_json::Map<String, serde_json::Value>,
) -> HashSet<String> {
    bot_friend_ext_scope_friend_deps(friend_ext, "view_scope_user_friend_deps")
}

pub(crate) fn bot_friend_ext_view_scope_agent_friend_deps(
    friend_ext: &serde_json::Map<String, serde_json::Value>,
) -> HashSet<String> {
    bot_friend_ext_scope_friend_deps(friend_ext, "view_scope_agent_friend_deps")
}

fn user_directory_lookup_context(request_auth: Option<&RequestAuthHeaders>) -> UserDirectoryLookupContext {
    let Some(request_auth) = request_auth else {
        return UserDirectoryLookupContext::default();
    };
    if !request_auth.forwarded_headers.is_empty() {
        return UserDirectoryLookupContext {
            forwarded_headers: request_auth.forwarded_headers.clone(),
        };
    }
    let mut forwarded_headers = Vec::new();
    if let Some(value) = &request_auth.authorization {
        forwarded_headers.push(("authorization".to_string(), value.clone()));
    }
    if let Some(value) = &request_auth.cookie {
        forwarded_headers.push(("cookie".to_string(), value.clone()));
    }
    UserDirectoryLookupContext { forwarded_headers }
}

mod lifecycle;

// ---- private helpers ------------------------------------------------------

impl DbConnectService {
    /// Resolve the OWNER work no of `bot` from its `BotActorConfig.created_by`.
    ///
    /// `created_by` is normally a bare staff no (e.g. `"85020"`); if a legacy
    /// or migration-shaped `human_<staff>` value is encountered, the `human_`
    /// prefix is stripped. Returns `None` when the bot is unknown or has no
    /// `created_by` (legacy bot) — callers pass `String::new()` downstream so
    /// the friend-auth-sync backend best-effort fails safely on a missing owner.
    async fn owner_work_no_from_bot_config(
        &self,
        bot: &str,
        env: &str,
    ) -> Option<String> {
        self.bot_config.get(bot, env).await.and_then(|c| {
            c.created_by.map(|owner| {
                owner
                    .strip_prefix("human_")
                    .unwrap_or(&owner)
                    .to_string()
            })
        })
    }

    pub(super) async fn resolve_user_department_code(
        &self,
        actor_id: &str,
        request_auth: Option<&RequestAuthHeaders>,
    ) -> Option<String> {
        let Some(user_directory) = self.user_directory.as_ref() else {
            info!(
                actor_id = %actor_id,
                env = %self.env,
                "skip user department lookup because user directory is not configured"
            );
            return None;
        };
        let staff_no = match actor_kind_of(actor_id) {
            ActorKind::Human => match actor_id.strip_prefix("human_").filter(|staff_no| !staff_no.is_empty()) {
                Some(staff_no) => staff_no.to_string(),
                None => {
                    warn!(
                        actor_id = %actor_id,
                        env = %self.env,
                        "skip user department lookup because human actor id has no staff_no"
                    );
                    return None;
                }
            },
            ActorKind::Bot => {
                let Some(cfg) = self.bot_config.get(actor_id, &self.env).await else {
                    info!(
                        actor_id = %actor_id,
                        env = %self.env,
                        "skip user department lookup because bot config was not found"
                    );
                    return None;
                };
                let Some(created_by) = cfg.created_by else {
                    info!(
                        actor_id = %actor_id,
                        env = %self.env,
                        "skip user department lookup because bot owner staff_no is missing"
                    );
                    return None;
                };
                created_by
            }
        };
        let lookup_context = user_directory_lookup_context(request_auth);
        match user_directory
            .lookup_department_by_staff_no_with_context(&staff_no, &lookup_context)
            .await
        {
            Ok(department) => {
                info!(
                    actor_id = %actor_id,
                    staff_no = %staff_no,
                    department_code = department.as_deref().unwrap_or(""),
                    found = department.is_some(),
                    env = %self.env,
                    "resolved user department for friend connect allowlist check"
                );
                department
            }
            Err(error) => {
                warn!(
                    actor_id = %actor_id,
                    staff_no = %staff_no,
                    error = %error,
                    env = %self.env,
                    "failed to resolve user department for friend connect allowlist check"
                );
                None
            }
        }
    }

    async fn caller_department_matches_friend_allowlist(
        &self,
        caller: &str,
        cfg: &bcs_domain::edge_permission::BotActorConfig,
        request_auth: Option<&RequestAuthHeaders>,
    ) -> bool {
        let allowlist = bot_friend_ext_no_check_scope_friend_deps(&cfg.friend_ext);
        if allowlist.is_empty() {
            return false;
        }
        let Some(caller_department) = self.resolve_user_department_code(caller, request_auth).await else {
            return false;
        };
        allowlist
            .iter()
            .any(|allowed| department_matches_allowlist_entry(&caller_department, allowed))
    }

    async fn actor_department_matches_friend_scope(
        &self,
        actor: &str,
        allowed_departments: &HashSet<String>,
        request_auth: Option<&RequestAuthHeaders>,
    ) -> bool {
        if allowed_departments.is_empty() {
            return false;
        }
        let Some(actor_department) = self.resolve_user_department_code(actor, request_auth).await else {
            return false;
        };
        allowed_departments
            .iter()
            .any(|allowed| department_matches_allowlist_entry(&actor_department, allowed))
    }

    /// Recipients of the friend-request approval notification.
    ///
    /// The CURRENT authority owner of the target bot decides pending
    /// requests, so the current owner must be notified. `created_by` is only
    /// a historical creator fact: after an ownership transfer the former
    /// creator keeps receiving nothing-relevant pings while the new owner
    /// stays unaware. When the authority port is unwired or its read fails
    /// (uninitialized legacy ownership, transient lookup failure), degrade
    /// to the `created_by` fallback with a WARN so ownerless/legacy bots
    /// keep their existing notification behavior.
    async fn target_notification_recipients(
        &self,
        to_bot: &str,
        cfg: &bcs_domain::edge_permission::BotActorConfig,
    ) -> Vec<String> {
        if let Some(authority) = &self.authority {
            match authority.ownership(to_bot).await {
                Ok(view) if !view.owner_user_id.is_empty() => {
                    return vec![view.owner_user_id];
                }
                Ok(_) => {
                    warn!(
                        target_bot_id = %to_bot,
                        env = %self.env,
                        "authority ownership resolved to an empty owner id; \
                         falling back to bot created_by for friend notification"
                    );
                }
                Err(error) => {
                    warn!(
                        target_bot_id = %to_bot,
                        env = %self.env,
                        error = %error,
                        "authority ownership read failed; \
                         falling back to bot created_by for friend notification"
                    );
                }
            }
        }
        cfg.created_by.clone().into_iter().collect()
    }

    async fn emit_friend_connect_notification(
        &self,
        kind: FriendConnectNotificationKind,
        request_ids: Vec<String>,
        applicant_actor_id: &str,
        target_bot_id: &str,
        recipient_user_ids: Vec<String>,
        message: Option<&str>,
        request_auth: Option<RequestAuthHeaders>,
        authenticated_legacy_bot: bool,
    ) -> ServiceResult<()> {
        if recipient_user_ids.is_empty() {
            warn!(
                request_ids = ?request_ids,
                target_bot_id = %target_bot_id,
                env = %self.env,
                "friend connect notification skipped: no recipients"
            );
            return Ok(());
        }
        // Resolve human-readable display names so the notification body says
        // "李四 申请添加你的 Bot「本地代码专家」…" instead of raw actor ids. Falls
        // back to None (the adapter then renders the actor id) on any miss.
        let applicant_name = self.resolve_actor_display_name(applicant_actor_id).await;
        let target_bot_name = self.resolve_actor_display_name(target_bot_id).await;
        // The approver must be able to tell "the human" from "their Bot" and
        // see who owns the Bot being added. Resolve both Owners here while the
        // service still holds the authority/user-directory ports; the adapter
        // only formats what it is given.
        let identity = if kind == FriendConnectNotificationKind::ApprovalRequested {
            Some(FriendConnectIdentity {
                applicant_owner: if actor_kind_of(applicant_actor_id) == ActorKind::Bot {
                    self.resolve_bot_owner_party(applicant_actor_id).await
                } else {
                    None
                },
                target_bot_owner: self.resolve_bot_owner_party(target_bot_id).await,
            })
        } else {
            None
        };
        let command = FriendConnectNotificationCommand {
            kind,
            env: self.env.clone(),
            request_ids,
            applicant_actor_id: applicant_actor_id.to_string(),
            target_bot_id: target_bot_id.to_string(),
            recipient_user_ids,
            message: message.map(ToOwned::to_owned),
            request_auth,
            applicant_name,
            target_bot_name,
            applicant_user_id: None,
            identity,
        };
        if authenticated_legacy_bot {
            self.friend_connect_notification.notify_legacy_bot_request(command).await
        } else {
            self.friend_connect_notification.notify(command).await
        }
    }

    /// Resolve a display name for an actor id: a human's nick name (via the user
    /// directory) or a bot's `name` (from its control-plane config). Returns
    /// `None` when no directory is wired, the staff_no is absent, the lookup
    /// misses, or the bot/config is unknown — callers fall back to the raw id.
    async fn resolve_actor_display_name(&self, actor_id: &str) -> Option<String> {
        match actor_kind_of(actor_id) {
            ActorKind::Human => {
                let user_directory = self.user_directory.as_ref()?;
                let staff_no = actor_id
                    .strip_prefix("human_")
                    .filter(|staff_no| !staff_no.is_empty())?;
                let profile = user_directory
                    .lookup_by_staff_no(staff_no)
                    .await
                    .ok()
                    .flatten()?;
                profile.nick_name.filter(|name| !name.is_empty())
            }
            ActorKind::Bot => {
                let name = self.bot_config.get(actor_id, &self.env).await?.name;
                if name.is_empty() {
                    None
                } else {
                    Some(name)
                }
            }
        }
    }

    /// Resolve a Bot's current Owner as a display party (staff id + nick name).
    ///
    /// Uses the same authority-first/`created_by`-fallback order as
    /// [`Self::target_notification_recipients`]; any read miss degrades to
    /// `None` so a profile lookup must never block a friend notification.
    async fn resolve_bot_owner_party(&self, bot_id: &str) -> Option<FriendConnectParty> {
        let owner_actor_id = self.resolve_bot_owner_actor_id(bot_id).await?;
        let user_id = owner_actor_id
            .strip_prefix("human_")
            .unwrap_or(&owner_actor_id)
            .to_string();
        if user_id.is_empty() {
            return None;
        }
        let name = self.resolve_actor_display_name(&owner_actor_id).await;
        Some(FriendConnectParty { user_id, name })
    }

    async fn resolve_bot_owner_actor_id(&self, bot_id: &str) -> Option<String> {
        if let Some(authority) = &self.authority {
            match authority.ownership(bot_id).await {
                Ok(view) if !view.owner_actor_id.is_empty() => {
                    return Some(view.owner_actor_id);
                }
                Ok(_) => {}
                Err(error) => {
                    warn!(
                        bot_id = %bot_id,
                        env = %self.env,
                        error = %error,
                        "authority ownership read failed; falling back to created_by for friend notification identity"
                    );
                }
            }
        }
        let created_by = self.bot_config.get(bot_id, &self.env).await?.created_by?;
        let trimmed = created_by.trim();
        if trimmed.is_empty() {
            return None;
        }
        if trimmed.starts_with("human_") {
            Some(trimmed.to_string())
        } else {
            Some(format!("human_{trimmed}"))
        }
    }

    async fn reverse_for_decision(&self, req: &PermissionRequest, decision: RequestStatus) -> ServiceResult<Option<String>> {
        if req.request_kind != RequestKind::Connect
            || actor_kind_of(&req.from_id) != ActorKind::Bot
            || actor_kind_of(&req.to_id) != ActorKind::Bot
        {
            return Ok(None);
        }
        let linked_id = Uuid::parse_str(&req.request_id).ok().filter(|id| id.get_version_num() == 4).map(mirror_id);
        if let Some(linked) = linked_id.as_deref() {
            if let Some(reverse) = self.requests.get_strict(linked, &self.env).await? {
                if reverse.request_id != linked || reverse.from_id != req.to_id || reverse.to_id != req.from_id
                    || reverse.env != req.env || reverse.request_kind != RequestKind::Connect || reverse.created_by != req.from_id
                {
                    return Err(ServiceError::InternalError("inconsistent linked Connect mirror".into()));
                }
                return Ok(linked_id);
            }
        }
        // Older Connect writers used independent IDs and could stop after writing
        // the forward row. A negative decision can close it without granting anything.
        if let Some(reverse) = self.requests.find_generated_reverse_connect(&req.to_id, &req.from_id, &self.env).await? {
            return Ok(Some(reverse.request_id));
        }
        if decision == RequestStatus::Approved {
            // Verify the required mirror in the transaction, after the pending claim:
            // a lost claim is a replay, not a reason to recreate or reapprove edges.
            return linked_id.map(Some)
                .ok_or_else(|| ServiceError::InternalError("missing generated reverse Connect request".into()));
        }
        Ok(None)
    }

    /// Insert pending `Connect` request(s) for a manual-approval connect.
    ///
    /// Human→Bot: 1 request (caller→to_bot). Bot↔Bot: 2 requests
    /// (caller→to_bot AND to_bot→caller), both pending.
    async fn insert_pending_connect(
        &self,
        caller: &str,
        to_bot: &str,
        caller_kind: ActorKind,
        target_kind: ActorKind,
        message: Option<String>,
    ) -> ServiceResult<(ConnectResult, bool)> {
        let bot_pair = caller_kind == ActorKind::Bot && target_kind == ActorKind::Bot;
        let forward = Uuid::new_v4();
        let mut requests = vec![PermissionRequest {
            request_id: forward.simple().to_string(),
            edge_id: None,
            env: self.env.clone(),
            from_id: caller.to_string(),
            to_id: to_bot.to_string(),
            request_kind: RequestKind::Connect,
            requested_ref_id: None,
            requested_rules: None,
            message,
            status: RequestStatus::Pending,
            decision_reason: None,
            created_by: caller.to_string(),
            decided_by: None,
            decided_at: None,
            created_at: 0,
            updated_at: 0,
        }];
        if bot_pair {
            requests.push(PermissionRequest {
                request_id: mirror_id(forward),
                edge_id: None,
                env: self.env.clone(),
                from_id: to_bot.to_string(),
                to_id: caller.to_string(),
                request_kind: RequestKind::Connect,
                requested_ref_id: None,
                requested_rules: None,
                message: None,
                status: RequestStatus::Pending,
                decision_reason: None,
                created_by: caller.to_string(),
                decided_by: None,
                decided_at: None,
                created_at: 0,
                updated_at: 0,
            });
        }
        let ids = requests.iter().map(|request| request.request_id.clone()).collect();
        let outcome = self.requests.create_connect_requests(requests, Vec::new()).await?;
        Ok(creation_result(outcome, ids, false))
    }

    /// Resolve the active default profiles and construct approved edge inputs
    /// without persisting them. The atomic request decision owns every write.
    async fn connect_approval_edges(
        &self,
        caller: &str,
        to_bot: &str,
        caller_kind: ActorKind,
        target_kind: ActorKind,
    ) -> ServiceResult<Vec<EdgeGrant>> {
        let target_default = self.profiles.ensure_default_profile(to_bot, &self.env).await?;
        let mut edges = vec![EdgeGrant {
            edge_id: 0,
            env: self.env.clone(),
            from_id: caller.to_string(),
            to_id: to_bot.to_string(),
            grant_kind: GrantKind::PermissionProfile,
            grant_ref_id: target_default,
            rules: None,
            status: EdgeStatus::Approved,
            originator_policy_type: OriginatorPolicyType::Any,
            originator_policy_data: None,
        }];
        if caller_kind == ActorKind::Bot && target_kind == ActorKind::Bot {
            let caller_default = self.profiles.ensure_default_profile(caller, &self.env).await?;
            edges.push(EdgeGrant {
                edge_id: 0,
                env: self.env.clone(),
                from_id: to_bot.to_string(),
                to_id: caller.to_string(),
                grant_kind: GrantKind::PermissionProfile,
                grant_ref_id: caller_default,
                rules: None,
                status: EdgeStatus::Approved,
                originator_policy_type: OriginatorPolicyType::Any,
                originator_policy_data: None,
            });
        }
        Ok(edges)
    }

    /// Atomically create already-approved snapshots and their friend edges for
    /// the `create_connect` auto path. Returns request and edge IDs in forward,
    /// then generated-reverse order. The manual path decides existing rows.
    async fn insert_approved_connect_requests(
        &self,
        caller: &str,
        to_bot: &str,
        caller_kind: ActorKind,
        target_kind: ActorKind,
        decider: &str,
        approval_edges: Vec<EdgeGrant>,
        message: Option<&str>,
    ) -> ServiceResult<(ConnectResult, bool)> {
        let bot_pair = caller_kind == ActorKind::Bot && target_kind == ActorKind::Bot;
        let forward = Uuid::new_v4();
        let mut requests = vec![PermissionRequest {
            request_id: forward.simple().to_string(),
            edge_id: None,
            env: self.env.clone(),
            from_id: caller.to_string(),
            to_id: to_bot.to_string(),
            request_kind: RequestKind::Connect,
            requested_ref_id: Some(approval_edges[0].grant_ref_id),
            requested_rules: None,
            message: message.map(ToOwned::to_owned),
            status: RequestStatus::Approved,
            decision_reason: None,
            created_by: caller.to_string(),
            decided_by: Some(decider.to_string()),
            decided_at: None,
            created_at: 0,
            updated_at: 0,
        }];
        if bot_pair {
            requests.push(PermissionRequest {
                request_id: mirror_id(forward),
                edge_id: None,
                env: self.env.clone(),
                from_id: to_bot.to_string(),
                to_id: caller.to_string(),
                request_kind: RequestKind::Connect,
                requested_ref_id: Some(approval_edges[1].grant_ref_id),
                requested_rules: None,
                message: None,
                status: RequestStatus::Approved,
                decision_reason: None,
                created_by: caller.to_string(),
                decided_by: Some(decider.to_string()),
                decided_at: None,
                created_at: 0,
                updated_at: 0,
            });
        }
        let request_ids = requests.iter().map(|request| request.request_id.clone()).collect();
        let outcome = audit::relationship_change("create_connect",
            self.requests.create_connect_requests(requests, approval_edges)).await?;
        Ok(creation_result(outcome, request_ids, true))
    }
}
