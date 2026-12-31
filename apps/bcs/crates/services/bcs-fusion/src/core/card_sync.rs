//! Coalesced, ordered publication of BCS discovery Cards.

use std::collections::{HashMap, VecDeque};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use async_trait::async_trait;
use bcs_fuse_client::{CardResourceType, CardWriteRequest, FuseClient};
use bcs_service_api::lifecycle::{LifecycleError, ServiceLifecycle};
use bcs_service_api::port::{BotCatalogCleanupPort, CatalogChangePort, repo::a2a_bot::{A2aCatalogRepoPort, CatalogCardSnapshot}};
use bcs_service_api::{ActorKind, BotControlPlaneRecord, BotControlPlaneRepoPort, GroupCoreService, GroupKind, GroupStrategy, UserVisibility};
use bcs_service_api::types::{GroupCardSnapshot, a2a_card_projection::{project_agent_card_capabilities, ProjectedAgentCardCapabilities}};
use serde_json::{Value, json};
use tokio::sync::Notify;
use tokio::task::JoinHandle;

use super::fuse_backed_sync::{MAX_SYNC_BACKOFF, MAX_SYNC_RETRIES};

#[derive(Debug, Clone, PartialEq, Eq, Hash)]
enum Resource { Agent(String), Group(String) }

/// Holds only identities, so retries and concurrent mutations never reuse an
/// old Card payload. One worker serializes all requests to the remote catalog.
#[derive(Default)]
pub struct CardChangeQueue {
    pending: Mutex<Pending>,
    changed: Notify,
}

#[derive(Default)]
struct Pending {
    attempts: HashMap<Resource, u32>,
    order: VecDeque<Resource>,
}

impl CatalogChangePort for CardChangeQueue {
    fn agent_changed(&self, id: &str) {
        self.changed(Resource::Agent(id.into()));
    }
    fn group_changed(&self, id: &str) {
        self.changed(Resource::Group(id.into()));
    }
}

#[async_trait]
impl BotCatalogCleanupPort for CardChangeQueue {
    async fn delete_bot(&self, id: &str) -> bcs_service_api::ServiceResult<()> {
        self.agent_changed(id);
        Ok(())
    }
}

impl CardChangeQueue {
    fn take_batch(&self) -> Vec<(Resource, u32)> {
        let mut pending = self.pending.lock().expect("Card change queue poisoned");
        (0..100).filter_map(|_| {
            let resource = pending.order.pop_front()?;
            let attempt = pending.attempts.remove(&resource).expect("queued Card attempt");
            Some((resource, attempt))
        }).collect()
    }

    fn changed(&self, resource: Resource) {
        let mut pending = self.pending.lock().expect("Card change queue poisoned");
        if pending.attempts.insert(resource.clone(), 0).is_none() {
            pending.order.push_back(resource);
        }
        self.changed.notify_one();
    }

    fn retry(&self, resource: Resource, attempt: u32) {
        let mut pending = self.pending.lock().expect("Card change queue poisoned");
        // A newer committed change already has its own fresh attempt budget.
        if let std::collections::hash_map::Entry::Vacant(entry) = pending.attempts.entry(resource.clone()) {
            entry.insert(attempt);
            pending.order.push_back(resource);
        }
    }
}

pub fn agent_card(bot: &BotControlPlaneRecord, agent_card: Option<&Value>) -> Result<Option<CardWriteRequest>, String> {
    if bot.kind == ActorKind::Human {
        return Ok(None);
    }
    let mut caps = bot.descriptor.clone();
    let ProjectedAgentCardCapabilities { summary, domains, skills, scopes } =
        project_agent_card_capabilities(agent_card).map_err(|error| error.to_string())?;
    if let Some(summary) = summary { caps.summary = summary; }
    if let Some(domains) = domains { caps.domains = domains; }
    if let Some(skills) = skills { caps.skills = skills; }
    if let Some(scopes) = scopes { caps.scopes = scopes; }
    let display_name = if bot.name.trim().is_empty() { bot.bot_id.as_str() } else { bot.name.as_str() };
    // Registered, updated and refreshed Cards publish verbatim; only the display
    // name keeps control-plane precedence. Bots without a committed Card keep
    // the generic projection so other bcs_bots flows publish as before.
    let card = match agent_card {
        Some(card) => {
            // The projected fields stay authoritative for bcs_bots.bot_info;
            // validating them here keeps the Card and any legacy Bot compatible.
            let mut full = card.as_object().cloned().ok_or("agent_card must be an object")?;
            full.insert("name".into(), json!(display_name));
            Value::Object(full)
        }
        None => json!({
            "name": display_name,
            "description": caps.summary,
            "skills": caps.skills.iter().map(|skill| json!({
                "id": skill.name, "name": skill.name,
                "description": skill.description.as_deref().unwrap_or_default(),
                "tags": skill.tags,
            })).collect::<Vec<_>>(),
            "domains": caps.domains,
            "scopes": caps.scopes,
        }),
    };
    Ok(Some(CardWriteRequest {
        resource_type: CardResourceType::Agent,
        labels: [
            ("status".into(), vec![match bot.status { bcs_service_api::ActorStatus::Online=>"online", bcs_service_api::ActorStatus::Hidden=>"hidden" }.into()]),
            ("visibility".into(), vec![bot.visibility.clone()]),
            ("user_visibility".into(), vec![match bot.user_visibility {
                UserVisibility::Public => "public",
                UserVisibility::Protected => "protected",
                UserVisibility::Private => "private",
            }.into()]),
        ].into(),
        card,
    }))
}

fn agent_catalog_card(bot: &BotControlPlaneRecord, snapshot: Option<&CatalogCardSnapshot>) -> Result<Option<CardWriteRequest>, String> {
    let mut published = agent_card(bot, snapshot.and_then(|snapshot| snapshot.agent_card.as_ref()))?;
    if let (Some(payload), Some(snapshot)) = (&mut published, snapshot) {
        let mut labels = snapshot.catalog_labels.as_map().clone();
        labels.extend(payload.labels.clone()); // Current control-plane system labels win.
        payload.labels = labels;
    }
    Ok(published)
}

pub fn group_card(group: GroupCardSnapshot) -> Result<Option<CardWriteRequest>, String> {
    if group.group_kind != GroupKind::Normal || group.visibility != "public"
        || group.record_status != "active"
        || !matches!(group.group_strategy, GroupStrategy::ManagerWorker | GroupStrategy::StateMachine) {
        return Ok(None);
    }
    let Some(mut card) = group.card_template else { return Ok(None); };
    card.as_object_mut().ok_or("Group Card template must be an object")?
        .insert("groupId".into(), json!(group.group_id));
    Ok(Some(CardWriteRequest {
        resource_type: CardResourceType::Group,
        labels: {let mut labels=group.catalog_labels.as_map().clone();labels.insert("visibility".into(),vec![group.visibility.clone()]);labels},
        card,
    }))
}

pub struct FuseCardSyncLifecycle {
    queue: Arc<CardChangeQueue>,
    client: Arc<FuseClient>,
    bots: Arc<dyn BotControlPlaneRepoPort>,
    cards: Option<Arc<dyn A2aCatalogRepoPort>>,
    groups: Arc<dyn GroupCoreService>,
    env: String,
    retry_delay: Duration,
    task: Mutex<Option<JoinHandle<()>>>,
}

impl FuseCardSyncLifecycle {
    pub fn new(
        queue: Arc<CardChangeQueue>, client: Arc<FuseClient>,
        bots: Arc<dyn BotControlPlaneRepoPort>, cards: Option<Arc<dyn A2aCatalogRepoPort>>,
        groups: Arc<dyn GroupCoreService>, env: String, retry_base_ms: u64,
    ) -> Self {
        Self { queue, client, bots, cards, groups, env,
            retry_delay: Duration::from_millis(retry_base_ms).min(MAX_SYNC_BACKOFF),
            task: Mutex::new(None) }
    }
}

/// A publish failure split by whether an identical retry can succeed.
enum PublishError {
    /// Stays at error: a permanent condition that is not a server content
    /// rejection of a Card write — a malformed local projection (no transport
    /// observation to fall back on), an auth-class 401/403 verdict, a routing
    /// 404, or a rejected delete that leaves uncorrected remote residue. These
    /// are genuine failures the online-error patrol should still surface.
    Permanent(String),
    /// A Card write treated as a content-class rejection (PUT 400). The client
    /// does not read the 400 response body, so this is the conservative
    /// approximation in [`FuseClientError::is_content_rejection`], not a parsed
    /// verdict: the actual root cause of a 400 is established by server-side
    /// observation, not by this status-code classification. The Fuse transport
    /// already records the failed write at warn through its observation layer;
    /// an identical snapshot reproduces the verdict so the write is not
    /// retried in place, and a later change that rebuilds a corrected payload
    /// retries on the next publish. Surfacing it at error reopens
    /// online-error patrols for what is treated, by this approximation, as a
    /// non-service fault.
    RejectedWrite(String),
    /// A transient infrastructure failure: backoff retry may still succeed.
    Retryable(String),
}

impl PublishError {
    fn retryable(error: impl std::fmt::Display) -> Self {
        PublishError::Retryable(error.to_string())
    }

    fn permanent(error: impl std::fmt::Display) -> Self {
        PublishError::Permanent(error.to_string())
    }

    fn rejected_write(error: impl std::fmt::Display) -> Self {
        PublishError::RejectedWrite(error.to_string())
    }
}

async fn publish(
    client: &FuseClient, bots: &dyn BotControlPlaneRepoPort,
    cards: Option<&dyn A2aCatalogRepoPort>, groups: &dyn GroupCoreService,
    env: &str, resource: &Resource,
) -> Result<(), PublishError> {
    let (id, card) = match resource {
        Resource::Agent(id) => {
            let bot = bots.get_control_plane(id, env).await.map_err(PublishError::retryable)?;
            // Human and absent (including soft-deleted) Bots must be removed
            // without reading stale or malformed Card/label columns.
            let published = match bot.as_ref() {
                None | Some(BotControlPlaneRecord { kind: ActorKind::Human, .. }) => None,
                Some(bot) => {
                    let snapshot = match cards {
                        Some(cards) => cards.catalog_snapshot(id).await.map_err(PublishError::retryable)?,
                        None => None,
                    };
                    match (cards, snapshot.as_ref()) {
                        // A control-plane read can race a soft delete. A missing
                        // live Card row then means DELETE, not an unlabelled PUT.
                        (Some(_), None) => None,
                        // Stored Card/label data is malformed; until it changes,
                        // an identical publish would fail the same way.
                        _ => agent_catalog_card(bot, snapshot.as_ref())
                            .map_err(PublishError::permanent)?,
                    }
                }
            };
            (id, published)
        }
        Resource::Group(id) => (
            id,
            groups.read_card_snapshot(id).await.map_err(PublishError::retryable)?
                .map(group_card).transpose()
                .map_err(|error| PublishError::Permanent(error))?.flatten(),
        ),
    };
    // A rejected publish self-heals: the next change to the resource rebuilds
    // the request. A rejected delete does not: once the resource is gone from
    // BCS no later change republishes it, and by contract there is no startup
    // or master-switch scan to clean the stale Fuse Card. So an auth-class
    // verdict (401/403) on a delete — which can be a transient server-side
    // auth configuration switch — stays retryable and keeps the bounded
    // backoff window instead of abandoning the residue.
    let delete = card.is_none();
    match card {
        Some(card) => client.put_card(id, &card).await.map(|_| ()),
        None => client.delete_card(id).await,
    }.map_err(|error| if error.is_content_rejection() && !delete {
        // A PUT rejected for its content (HTTP 400) self-heals on the next
        // change, and the Fuse observation layer already records it at warn,
        // so the worker surfaces it at warn instead of the error patrol.
        PublishError::rejected_write(error)
    } else if error.is_permanent_rejection()
        && !(delete && error.is_auth_class_rejection()) {
        PublishError::permanent(error)
    } else {
        PublishError::retryable(error)
    })
}

#[async_trait]
impl ServiceLifecycle for FuseCardSyncLifecycle {
    async fn initialize(&self) -> Result<(), LifecycleError> {
        let mut task = self.task.lock().expect("Card sync lifecycle poisoned");
        if task.is_some() { return Ok(()); }
        let (queue, client, bots, cards, groups, env, retry_delay) = (
            self.queue.clone(), self.client.clone(), self.bots.clone(), self.cards.clone(),
            self.groups.clone(), self.env.clone(), self.retry_delay,
        );
        *task = Some(tokio::spawn(async move {
            loop {
                let batch = queue.take_batch();
                if batch.is_empty() {
                    queue.changed.notified().await;
                    continue;
                }
                let mut backoff: Option<Duration> = None;
                for (resource, attempt) in batch {
                    if let Err(error) = publish(client.as_ref(), bots.as_ref(), cards.as_deref(), groups.as_ref(), &env, &resource).await {
                        match error {
                            PublishError::RejectedWrite(error) => {
                                // A Card write treated as a content-class rejection
                                // (for example HTTP 400, classified without reading the
                                // body) cannot be fixed by an identical retry; wait for
                                // the next change instead of burning the budget. The Fuse
                                // transport already records the failed write at warn
                                // through its observation layer; an identical snapshot
                                // reproduces the verdict so it is not retried in place,
                                // and a later change that rebuilds a corrected payload
                                // retries on the next publish. This rejection therefore
                                // stays at warn: surfacing it at error reopens
                                // online-error patrols for what is treated as a
                                // non-service fault, not a service failure.
                                tracing::warn!(?resource, %error,
                                    "Card sync rejected; not retrying; waiting for the next change");
                            }
                            PublishError::Permanent(error) => {
                                // Other permanent failures — a malformed local
                                // projection (no transport observation to fall back
                                // on), an auth-class 401/403 verdict, a routing 404,
                                // or a rejected delete with uncorrected remote residue
                                // — keep error-level visibility: unlike a write treated
                                // as a content rejection they are genuine failures the
                                // online-error patrol should surface, and a delete has
                                // no next-change recovery path.
                                tracing::error!(?resource, %error,
                                    "Card sync rejected; not retrying; waiting for the next change");
                            }
                            PublishError::Retryable(error) if attempt + 1 < MAX_SYNC_RETRIES => {
                                tracing::warn!(?resource, attempt = attempt + 1, %error, "Card sync failed; queued for retry");
                                queue.retry(resource, attempt + 1);
                                let delay = retry_delay.saturating_mul(2u32.pow(attempt.min(5))).min(MAX_SYNC_BACKOFF);
                                backoff = Some(backoff.unwrap_or_default().max(delay));
                            }
                            PublishError::Retryable(error) => {
                                tracing::error!(?resource, attempts = MAX_SYNC_RETRIES, %error, "Card sync exhausted retries; waiting for the next change");
                            }
                        }
                    }
                }
                if let Some(delay) = backoff { tokio::time::sleep(delay).await; }
            }
        }));
        Ok(())
    }

    async fn shutdown(&self) -> Result<(), LifecycleError> {
        let task = self.task.lock().expect("Card sync lifecycle poisoned").take();
        if let Some(task) = task { task.abort(); let _ = task.await; }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use bcs_service_api::{ActorStatus, BotControlPlaneDescriptor};

    #[test]
    fn projections_preserve_discovery_visibility_and_clearable_fields() {
        let mut bot = BotControlPlaneRecord {
            bot_id: "agent".into(), name: "Billing".into(), visibility: "protected".into(),
            descriptor: BotControlPlaneDescriptor {
                summary: String::new(), domains: vec![], skills: vec![], scopes: vec![],
            }, env: "local".into(), created_by: None, kind: ActorKind::Bot, status: ActorStatus::Hidden,
            agent_code: None, task_claim_mode: false, task_dream_mode: false,
            created_at: 0, updated_at: 0, user_visibility: UserVisibility::Protected,
            friend_ext: Default::default(), friend_check_in_strategy: Default::default(),
        };
        let card = agent_card(&bot, None).unwrap().unwrap();
        assert_eq!(card.card["description"], "");
        assert_eq!(card.card["skills"], json!([]));
        assert!(card.card.get("visibility").is_none());
        bot.descriptor.summary = "Invoicing agent".into();
        bot.descriptor.domains = vec!["invoicing".into()];
        let fuse_card = agent_card(&bot, None).unwrap().unwrap();
        assert_eq!(fuse_card.card["description"], "Invoicing agent");
        assert_eq!(fuse_card.card["domains"], json!(["invoicing"]));
        for visibility in ["public", "protected", "private"] {
            for user_visibility in [UserVisibility::Public, UserVisibility::Protected, UserVisibility::Private] {
                for (status, status_label) in [(ActorStatus::Online, "online"), (ActorStatus::Hidden, "hidden")] {
                    bot.visibility = visibility.into();
                    bot.user_visibility = user_visibility;
                    bot.status = status;
                    let card = serde_json::to_value(agent_card(&bot, None).unwrap().unwrap()).unwrap();
                    assert_eq!(card["labels"]["visibility"], json!([visibility]));
                    assert_eq!(card["labels"]["status"], json!([status_label]));
                    assert_eq!(card["labels"]["user_visibility"], json!([user_visibility]));
                    assert_eq!(card["labels"].as_object().unwrap().len(), 3);
                }
            }
        }
        bot.kind = ActorKind::Human;
        assert!(agent_card(&bot, None).unwrap().is_none());

        let template = json!({"name": "Stored name", "description": "Stored goal", "skills": [{"id":"group.execute"}],
            "supportedInterfaces": [{"url":"local://groups/group", "protocolBinding":"LOCAL"}],
            "capabilities":{"extensions":[{"params":{"groupKind":"manager_worker"}}]}, "opaque":{"keep":[1,2]}});
        let mut group = GroupCardSnapshot { version: 0, catalog_labels:Default::default(),
            group_id: "group".into(), group_kind: GroupKind::Normal, group_strategy: GroupStrategy::ManagerWorker,
            visibility: "private".into(), record_status: "active".into(), card_template: Some(template.clone()),
        };
        assert!(group_card(group.clone()).unwrap().is_none());
        group.visibility = "public".into();
        let card = group_card(group.clone()).unwrap().unwrap();
        let mut expected = template;
        expected["groupId"] = json!("group");
        assert_eq!(card.card, expected);
        assert_eq!(serde_json::to_value(card).unwrap()["labels"], json!({"visibility":["public"]}));
        group.record_status = "provisioning".into();
        assert!(group_card(group.clone()).unwrap().is_none());
        group.record_status = "active".into();
        group.group_kind = GroupKind::Dm;
        assert!(group_card(group.clone()).unwrap().is_none());
        group.group_kind = GroupKind::Normal;
        group.group_strategy = GroupStrategy::Chat;
        assert!(group_card(group.clone()).unwrap().is_none());
        group.group_strategy = GroupStrategy::StateMachine;
        group.card_template = None;
        assert!(group_card(group.clone()).unwrap().is_none());
        group.card_template = Some(json!("malformed template"));
        assert!(group_card(group).is_err());
    }

    #[test]
    fn committed_agent_cards_publish_verbatim_and_empty_lists_still_clear() {
        let bot = BotControlPlaneRecord {
            bot_id: "agent".into(), name: "Billing".into(), visibility: "protected".into(),
            descriptor: BotControlPlaneDescriptor {
                summary: "Legacy summary".into(), domains: vec!["legacy".into()],
                skills: vec![bcs_service_api::types::Skill::new("legacy")],
                scopes: vec!["legacy:read".into()],
            }, env: "local".into(), created_by: None, kind: ActorKind::Bot, status: ActorStatus::Hidden,
            agent_code: None, task_claim_mode: false, task_dream_mode: false,
            created_at: 0, updated_at: 0, user_visibility: UserVisibility::Public,
            friend_ext: Default::default(), friend_check_in_strategy: Default::default(),
        };
        let card = json!({
            "version": "1.0.0",
            "description": "Card summary",
            "capabilities": {"streaming": true},
            "defaultInputModes": ["text/plain"],
            "defaultOutputModes": ["text/plain"],
            "supportedInterfaces": [{"url": "https://example.org/agent", "protocolBinding": "JSONRPC", "protocolVersion": "1.0", "tenant": "default:39464"}],
            "skills": [{"id": "orders", "name": "Orders", "description": "Order queries", "tags": ["orders", "billing"]}],
            "domains": ["billing"],
            "scopes": ["orders:read"],
            "extra": {"keep": true}
        });
        // Card content publishes verbatim, including non-capability fields; only
        // the display name keeps control-plane precedence.
        let mut expected = card.clone();
        expected["name"] = json!("Billing");
        let projected=agent_card(&bot,Some(&card)).unwrap().unwrap().card;
        assert_eq!(projected,expected);
        let mut unnamed=bot.clone();
        unnamed.name="  ".into();
        let projected=agent_card(&unnamed,Some(&card)).unwrap().unwrap().card;
        assert_eq!(projected["name"],"agent");

        // Empty lists stay present as raw Card values, so Fuse merges still clear them.
        let card=json!({"description":"Card summary","skills":[{"id":"profile"}],"domains":[],"scopes":[]});
        let mut expected = card.clone();
        expected["name"] = json!("Billing");
        let projected=agent_card(&bot,Some(&card)).unwrap().unwrap().card;
        assert_eq!(projected,expected);
        assert_eq!(projected["skills"],json!([{"id":"profile"}]));
        assert_eq!(projected["domains"],json!([]));
        assert_eq!(projected["scopes"],json!([]));
    }

    #[test]
    fn catalog_snapshot_preserves_labels_for_plain_and_complete_cards() {
        use bcs_service_api::types::catalog_labels::CatalogLabels;
        let bot = BotControlPlaneRecord {
            bot_id: "plain".into(), name: "Catalog Bot".into(), visibility: "protected".into(),
            descriptor: BotControlPlaneDescriptor {
                summary: "Legacy summary".into(), domains: vec![], skills: vec![], scopes: vec![],
            }, env: "local".into(), created_by: None, kind: ActorKind::Bot, status: ActorStatus::Hidden,
            agent_code: None, task_claim_mode: false, task_dream_mode: false,
            created_at: 0, updated_at: 0, user_visibility: UserVisibility::Private,
            friend_ext: Default::default(), friend_check_in_strategy: Default::default(),
        };
        let labels = CatalogLabels::from_storage(Some(r#"{"stage":["trial"],"audience":["staff"]}"#)).unwrap();
        let snapshot = CatalogCardSnapshot { agent_card: None, catalog_labels: labels };
        let plain = agent_catalog_card(&bot, Some(&snapshot)).unwrap().unwrap();
        assert_eq!(plain.card["description"], "Legacy summary");
        assert_eq!(plain.labels.get("stage"), Some(&vec!["trial".into()]));
        assert_eq!(plain.labels.get("audience"), Some(&vec!["staff".into()]));
        assert_eq!(plain.labels.get("status"), Some(&vec!["hidden".into()]));
        assert_eq!(plain.labels.get("visibility"), Some(&vec!["protected".into()]));
        assert_eq!(plain.labels.get("user_visibility"), Some(&vec!["private".into()]));
        assert_eq!(plain.labels.len(), 5);

        let complete = json!({"name":"original", "description":"from Card", "version":"1.0.0",
            "supportedInterfaces":[{"protocolBinding":"JSONRPC", "tenant":"plain"}],
            "capabilities":{"streaming":true}});
        let snapshot = CatalogCardSnapshot { agent_card: Some(complete.clone()), ..snapshot };
        let published = agent_catalog_card(&bot, Some(&snapshot)).unwrap().unwrap();
        let mut expected = complete;
        expected["name"] = json!("Catalog Bot");
        assert_eq!(published.card, expected);
        assert_eq!(published.labels, plain.labels);
    }

    #[test]
    fn control_plane_labels_remain_authoritative() {
        use bcs_service_api::types::catalog_labels::CatalogLabels;
        let bot = BotControlPlaneRecord {
            bot_id: "plain".into(), name: "Catalog Bot".into(), visibility: "public".into(),
            descriptor: BotControlPlaneDescriptor { summary: String::new(), domains: vec![], skills: vec![], scopes: vec![] },
            env: "local".into(), created_by: None,
            kind: ActorKind::Bot, status: ActorStatus::Online, agent_code: None,
            task_claim_mode: false, task_dream_mode: false, created_at: 0, updated_at: 0,
            user_visibility: UserVisibility::Protected, friend_ext: Default::default(),
            friend_check_in_strategy: Default::default(),
        };
        // Normalized persisted labels prohibit reserved keys; exercise merge
        // precedence directly to protect against a future storage-policy change.
        let mut merged = [
            ("status".to_string(), vec!["stale".to_string()]),
            ("visibility".to_string(), vec!["stale".to_string()]),
            ("user_visibility".to_string(), vec!["stale".to_string()]),
        ].into_iter().collect::<std::collections::BTreeMap<_, _>>();
        let current = agent_catalog_card(&bot, Some(&CatalogCardSnapshot {
            agent_card: None, catalog_labels: CatalogLabels::default(),
        })).unwrap().unwrap();
        merged.extend(current.labels);
        assert_eq!(merged.get("status"), Some(&vec!["online".into()]));
        assert_eq!(merged.get("visibility"), Some(&vec!["public".into()]));
        assert_eq!(merged.get("user_visibility"), Some(&vec!["protected".into()]));
    }

    #[test]
    fn changes_coalesce_and_failed_batches_do_not_starve_later_ids() {
        let queue = CardChangeQueue::default();
        for id in 0..105 { queue.agent_changed(&format!("bot-{id}")); }
        queue.agent_changed("bot-0");
        let batch = queue.take_batch();
        assert_eq!(batch.len(), 100);
        for (resource, attempt) in batch { queue.retry(resource, attempt + 1); }
        let next = queue.take_batch();
        assert_eq!(next[0], (Resource::Agent("bot-100".into()), 0));
        assert_eq!(next[4], (Resource::Agent("bot-104".into()), 0));
        assert_eq!(next[5], (Resource::Agent("bot-0".into()), 1));
        assert_eq!(queue.take_batch().len(), 5);
    }

    #[test]
    fn new_changes_refresh_retry_budget_without_being_overwritten_by_old_failures() {
        let queue = CardChangeQueue::default();
        queue.retry(Resource::Agent("agent".into()), 9);
        queue.agent_changed("agent");
        queue.retry(Resource::Agent("agent".into()), 9);
        assert_eq!(queue.take_batch(), vec![(Resource::Agent("agent".into()), 0)]);
    }
}

#[cfg(test)]
#[path = "../../tests/support/card_sync_worker.rs"]
mod worker_tests;
