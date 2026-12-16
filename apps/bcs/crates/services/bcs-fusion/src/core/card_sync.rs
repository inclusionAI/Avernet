//! Coalesced, ordered publication of BCS discovery Cards.

use std::collections::{HashMap, VecDeque};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use async_trait::async_trait;
use bcs_fuse_client::{CardResourceType, CardWriteRequest, FuseClient};
use bcs_service_api::lifecycle::{LifecycleError, ServiceLifecycle};
use bcs_service_api::port::{BotCatalogCleanupPort, CatalogChangePort, repo::a2a_bot::A2aBotRepoPort};
use bcs_service_api::{ActorKind, BotControlPlaneRecord, BotControlPlaneRepoPort, UserVisibility};
use bcs_service_api::types::a2a_card_projection::{project_agent_card_capabilities, ProjectedAgentCardCapabilities};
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

/// Group publication and source-ownership checks for a configured v2 catalog.
#[derive(Clone)]
pub struct GroupCatalogProjection {
    pub service: Arc<dyn bcs_service_api::application::group_publication::GroupPublicationService>,
    pub public_base: Option<String>,
    pub enabled: bool,
    pub documentation_url: Option<String>,
}

impl GroupCatalogProjection {
    async fn card(&self, id: &str) -> Result<Option<CardWriteRequest>, String> {
        use bcs_service_api::application::group_publication::PublicationError;
        // A disabled HTTP entry cannot publish, but its notifications must
        // still withdraw proven local source cards from the v2 catalog.
        if !self.enabled { return Ok(None); }
        let base = self.public_base.as_deref().ok_or("missing group publication base")?;
        let group = match self.service.published(id).await {
            Ok(group) => group,
            Err(PublicationError::NotPublished) => return Ok(None),
            Err(PublicationError::DependencyUnavailable(error)) => return Err(error),
        };
        let card = bcs_group_a2a_card::documented_group_card(base, &group.group_id,
            &group.display_name, self.documentation_url.as_deref()).map_err(|e| e.to_string())?;
        let mut card = serde_json::to_value(card).map_err(|e| e.to_string())?;
        card["groupId"] = json!(group.group_id);
        let mut labels = group.labels.as_map().clone();
        labels.insert("visibility".into(), vec!["public".into()]);
        Ok(Some(CardWriteRequest { resource_type: CardResourceType::Group, card, labels }))
    }
}

// Same class is not enough: do not adopt an unrelated group already using
// this ID. Legacy BCS LOCAL cards in an operator-isolated namespace have
// the same groupId and a single local://groups/{id} interface.
fn matches_group_source(card: &Value, id: &str, public_base: Option<&str>) -> bool {
    if card.get("groupId").and_then(Value::as_str) != Some(id) { return false; }
    let Some([interface]) = card.get("supportedInterfaces").and_then(Value::as_array).map(Vec::as_slice) else { return false; };
    let expected = match interface.get("protocolBinding").and_then(Value::as_str) {
        Some("LOCAL") => format!("local://groups/{id}"),
        Some("HTTP+JSON") => {
            let Some(base) = public_base.filter(|b| !b.trim().is_empty()) else { return false; };
            format!("{}{}/{id}", base.trim().trim_end_matches('/'), bcs_group_a2a_card::GROUP_A2A_GROUP_PATH)
        }
        _ => return false,
    };
    interface.get("url").and_then(Value::as_str) == Some(expected.as_str())
}

// Fuse merges objects recursively but replaces arrays and scalar values. Omitted
// keys on an existing source object would survive an ordinary PUT.
fn would_retain_fields(old: &Value, new: &Value) -> bool {
    match (old.as_object(), new.as_object()) {
        (Some(old), Some(new)) => old.iter().any(|(key, value)| {
            new.get(key).is_none_or(|next| would_retain_fields(value, next))
        }),
        _ => false,
    }
}

pub struct FuseCardSyncLifecycle {
    queue: Arc<CardChangeQueue>,
    client: Arc<FuseClient>,
    bots: Arc<dyn BotControlPlaneRepoPort>,
    cards: Option<Arc<dyn A2aBotRepoPort>>,
    groups: Option<GroupCatalogProjection>,
    env: String,
    retry_delay: Duration,
    task: Mutex<Option<JoinHandle<()>>>,
}

impl FuseCardSyncLifecycle {
    pub fn new(
        queue: Arc<CardChangeQueue>, client: Arc<FuseClient>,
        bots: Arc<dyn BotControlPlaneRepoPort>, cards: Option<Arc<dyn A2aBotRepoPort>>,
        groups: Option<GroupCatalogProjection>, env: String, retry_base_ms: u64,
    ) -> Self {
        Self { queue, client, bots, cards, groups, env,
            retry_delay: Duration::from_millis(retry_base_ms).min(MAX_SYNC_BACKOFF),
            task: Mutex::new(None) }
    }
}

async fn publish(
    client: &FuseClient, bots: &dyn BotControlPlaneRepoPort,
    cards: Option<&dyn A2aBotRepoPort>, groups: Option<&GroupCatalogProjection>,
    env: &str, resource: &Resource,
) -> Result<(), String> {
    let (id, card) = match resource {
        Resource::Agent(id) => {
            let bot = bots.get_control_plane(id, env).await.map_err(|e| e.to_string())?;
            let card = match (bot.as_ref(), cards) {
                (Some(_), Some(cards)) => cards.get(id).await.map_err(|e| e.to_string())?,
                (Some(_), None) | (None, _) => None,
            };
            let mut published = bot.as_ref().map_or(Ok(None), |bot| agent_card(bot, card.as_ref().map(|record|&record.agent_card)))?;
            if let (Some(payload),Some(record))=(&mut published,&card) {
                let mut labels=record.catalog_labels.as_map().clone();
                labels.extend(payload.labels.clone());
                payload.labels=labels;
            }
            (id, published)
        }
        Resource::Group(id) => {
            if !bcs_service_api::types::is_supported_a2a_group_id(id) { return Ok(()) }
            let Some(groups) = groups else { return Ok(()) };
            (id, groups.card(id).await?)
        }
    };
    // Best effort on the same exclusive catalog namespace as dev. Never overwrite
    // or withdraw an observed card of the other resource class. This check is not
    // a distributed lock; deployments must still allocate non-overlapping IDs.
    let mut card = card;
    if let Some(groups) = groups.filter(|g| g.enabled || g.public_base.is_some() || matches!(resource, Resource::Group(_))) {
        let source = client.get_card(id).await.map_err(|e| e.to_string())?;
        if source.is_none() && card.is_none() { return Ok(()); }
        if let Some(source) = source {
            let kind = match resource { Resource::Agent(_) => "agent", Resource::Group(_) => "group" };
            if source.resource_type != kind ||
                (kind == "group" && !matches_group_source(&source.card, id, groups.public_base.as_deref())) {
                tracing::warn!(id, expected = kind, actual = %source.resource_type, "catalog ID conflict: leaving source untouched");
                return Ok(());
            }
            if kind == "group" && card.as_ref().is_some_and(|next| would_retain_fields(&source.card, &next.card)) {
                client.delete_card(id).await.map_err(|e| e.to_string())?;
                // The group may have been disabled or deleted while Fuse was responding.
                card = groups.card(id).await?;
                if card.is_none() { return Ok(()) }
            }
        }
    }
    match card {
        Some(card) => client.put_card(id, &card).await.map(|_| ()),
        None => client.delete_card(id).await,
    }.map_err(|e| e.to_string())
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
                        if attempt + 1 < MAX_SYNC_RETRIES {
                            tracing::warn!(?resource, attempt = attempt + 1, %error, "Card sync failed; queued for retry");
                            queue.retry(resource, attempt + 1);
                            let delay = retry_delay.saturating_mul(2u32.pow(attempt.min(5))).min(MAX_SYNC_BACKOFF);
                            backoff = Some(backoff.unwrap_or_default().max(delay));
                        } else {
                            tracing::error!(?resource, attempts = MAX_SYNC_RETRIES, %error, "Card sync exhausted retries; waiting for the next change");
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
    fn same_type_is_not_proof_of_a_managed_group_card() {
        let source = json!({"groupId":"g", "supportedInterfaces":[{"protocolBinding":"HTTP+JSON",
            "url":"https://a.invalid/api/v1/collaboration/a2a/groups/g"}]});
        assert!(matches_group_source(&source, "g", Some("https://a.invalid/")));
        assert!(!matches_group_source(&source, "g", Some("https://b.invalid")));
        assert!(!matches_group_source(&source, "other", Some("https://a.invalid")));
        assert!(!matches_group_source(&source, "g", None));
        let legacy = json!({"groupId":"g", "supportedInterfaces":[{"protocolBinding":"LOCAL", "url":"local://groups/g"}]});
        assert!(matches_group_source(&legacy, "g", None));
        assert!(!matches_group_source(&json!({"groupId":"g"}), "g", Some("https://a.invalid")));
    }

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
                bot.visibility = visibility.into();
                bot.user_visibility = user_visibility;
                let card = serde_json::to_value(agent_card(&bot, None).unwrap().unwrap()).unwrap();
                assert_eq!(card["labels"]["visibility"], json!([visibility]));
                assert_eq!(card["labels"]["status"], json!(["hidden"]));
                assert_eq!(card["labels"]["user_visibility"], json!([user_visibility]));
                assert_eq!(card["labels"].as_object().unwrap().len(), 3);
            }
        }
        bot.kind = ActorKind::Human;
        assert!(agent_card(&bot, None).unwrap().is_none());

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
            "supportedInterfaces": [{"url": "https://example.org/agent", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}],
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
