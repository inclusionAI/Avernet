//! Runtime policy store and application admin service for `bcs-cli chat` A2A gray release.
//!
//! - Global switch (`mode`: `disable` / `gray` / `all`) is read strictly from
//!   static configuration (`[cli_chat_a2a_gray].mode`) and cannot be mutated
//!   over HTTP.
//! - When `mode = "gray"`, the target `bot_uuid` allowlist is hot-updatable and
//!   persisted in the shared [`CachePlugin`] (Redis-compatible cache in
//!   production; in-memory cache in local/dev). When the cache key is absent,
//!   static TOML `bot_uuids` is used as fallback.
//! - Concurrent stale cache refreshes are coalesced via `refresh_lock` and
//!   fenced with a local `generation` counter so a slow read never overwrites a
//!   newer `PUT`/`DELETE` mutation.

use std::collections::{BTreeSet, HashSet};
use std::sync::Arc;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use async_trait::async_trait;
use bcs_cache_api::{CachePlugin, CacheSetMode};
use bcs_config_api::{
    CliChatA2aGrayBotsSnapshot, CliChatA2aGrayBotsSource, CliChatA2aGrayConfig,
    CliChatA2aGrayMode, CliChatA2aGrayPolicyView, normalize_gray_bot_uuids,
};
use bcs_service_api::{
    CallerContext, CliChatA2aGrayAdminService, CliChatA2aGrayPolicyPort, HumanActor, ServiceError,
    ServiceResult,
};
use tokio::sync::{Mutex, RwLock};

const DEFAULT_REFRESH_INTERVAL: Duration = Duration::from_secs(5);

#[derive(Debug, Clone)]
struct CachedGrayBots {
    generation: u64,
    bot_set: HashSet<String>,
    bot_list: Vec<String>,
    source: CliChatA2aGrayBotsSource,
    updated_by: Option<String>,
    updated_at_ms: Option<i64>,
    fetched_at: Option<Instant>,
}

/// `CachePlugin`-backed implementation of [`CliChatA2aGrayPolicyPort`].
#[derive(Clone)]
pub struct CacheCliChatA2aGrayPolicy {
    mode: CliChatA2aGrayMode,
    default_bot_uuids: Vec<String>,
    cache: Arc<dyn CachePlugin>,
    cache_key: String,
    refresh_interval: Duration,
    snapshot: Arc<RwLock<CachedGrayBots>>,
    refresh_lock: Arc<Mutex<()>>,
}

impl CacheCliChatA2aGrayPolicy {
    pub fn new(
        config: &CliChatA2aGrayConfig,
        cache: Arc<dyn CachePlugin>,
        cache_key_prefix: &str,
        env: &str,
    ) -> Self {
        Self::with_refresh_interval(
            config,
            cache,
            cache_key_prefix,
            env,
            DEFAULT_REFRESH_INTERVAL,
        )
    }

    pub fn with_refresh_interval(
        config: &CliChatA2aGrayConfig,
        cache: Arc<dyn CachePlugin>,
        cache_key_prefix: &str,
        env: &str,
        refresh_interval: Duration,
    ) -> Self {
        let default_bot_uuids = normalize_gray_bot_uuids(config.bot_uuids.clone());
        let bot_set: HashSet<String> = default_bot_uuids.iter().cloned().collect();
        let cache_key = format!("{cache_key_prefix}cli_chat_a2a_gray:bots:{env}");
        Self {
            mode: config.mode,
            default_bot_uuids: default_bot_uuids.clone(),
            cache,
            cache_key,
            refresh_interval,
            snapshot: Arc::new(RwLock::new(CachedGrayBots {
                generation: 0,
                bot_set,
                bot_list: default_bot_uuids,
                source: CliChatA2aGrayBotsSource::Config,
                updated_by: None,
                updated_at_ms: None,
                fetched_at: None,
            })),
            refresh_lock: Arc::new(Mutex::new(())),
        }
    }

    pub fn cache_key(&self) -> &str {
        &self.cache_key
    }

    fn fallback_snapshot(&self, generation: u64, fetched_at: Instant) -> CachedGrayBots {
        CachedGrayBots {
            generation,
            bot_set: self.default_bot_uuids.iter().cloned().collect(),
            bot_list: self.default_bot_uuids.clone(),
            source: CliChatA2aGrayBotsSource::Config,
            updated_by: None,
            updated_at_ms: None,
            fetched_at: Some(fetched_at),
        }
    }

    fn to_view(&self, cached: &CachedGrayBots) -> CliChatA2aGrayPolicyView {
        CliChatA2aGrayPolicyView {
            mode: self.mode,
            bot_uuids: cached.bot_list.clone(),
            source: cached.source,
            updated_by: cached.updated_by.clone(),
            updated_at_ms: cached.updated_at_ms,
        }
    }

    async fn read_from_cache(&self) -> Result<Option<CliChatA2aGrayBotsSnapshot>, String> {
        let raw = self
            .cache
            .get_value(&self.cache_key)
            .await
            .map_err(|err| format!("cache read failed: {err}"))?;
        let Some(bytes) = raw else {
            return Ok(None);
        };
        let mut parsed: CliChatA2aGrayBotsSnapshot = serde_json::from_slice(&bytes)
            .map_err(|err| format!("invalid cached gray bots json: {err}"))?;
        parsed.bot_uuids = normalize_gray_bot_uuids(parsed.bot_uuids);
        Ok(Some(parsed))
    }

    fn is_fresh(&self, guard: &CachedGrayBots) -> bool {
        guard
            .fetched_at
            .is_some_and(|fetched_at| fetched_at.elapsed() < self.refresh_interval)
    }

    async fn refresh_snapshot_if_stale(&self) {
        {
            let guard = self.snapshot.read().await;
            if self.is_fresh(&guard) {
                return;
            }
        }
        // Singleflight refresh: coalesce concurrent stale readers.
        let _refresh_guard = self.refresh_lock.lock().await;
        let seen_generation = {
            let guard = self.snapshot.read().await;
            if self.is_fresh(&guard) {
                return;
            }
            guard.generation
        };
        let now = Instant::now();
        let read_result = self.read_from_cache().await;
        let mut guard = self.snapshot.write().await;
        // Generation fence: if a local PUT/DELETE updated the snapshot while
        // this read was in flight, never overwrite the newer write.
        if guard.generation != seen_generation {
            return;
        }
        match read_result {
            Ok(Some(stored)) => {
                let next_gen = guard.generation.wrapping_add(1);
                let bot_set = stored.bot_uuids.iter().cloned().collect();
                *guard = CachedGrayBots {
                    generation: next_gen,
                    bot_set,
                    bot_list: stored.bot_uuids,
                    source: CliChatA2aGrayBotsSource::Cache,
                    updated_by: Some(stored.updated_by),
                    updated_at_ms: Some(stored.updated_at_ms),
                    fetched_at: Some(now),
                };
            }
            Ok(None) => {
                let next_gen = guard.generation.wrapping_add(1);
                *guard = self.fallback_snapshot(next_gen, now);
            }
            Err(error) => {
                tracing::warn!(
                    cache_key = %self.cache_key,
                    %error,
                    "failed to refresh cli_chat_a2a_gray bots from cache; retaining previous snapshot"
                );
                guard.fetched_at = Some(now);
            }
        }
    }
}

fn now_ms_i64() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis()
        .min(i64::MAX as u128) as i64
}

#[async_trait]
impl CliChatA2aGrayPolicyPort for CacheCliChatA2aGrayPolicy {
    fn mode(&self) -> CliChatA2aGrayMode {
        self.mode
    }

    async fn matches_bot(&self, target_bot_id: &str) -> bool {
        match self.mode {
            CliChatA2aGrayMode::Disable => false,
            CliChatA2aGrayMode::All => true,
            CliChatA2aGrayMode::Gray => {
                let target = target_bot_id.trim();
                if target.is_empty() {
                    return false;
                }
                self.refresh_snapshot_if_stale().await;
                self.snapshot.read().await.bot_set.contains(target)
            }
        }
    }

    async fn get_policy(&self) -> ServiceResult<CliChatA2aGrayPolicyView> {
        let _refresh_guard = self.refresh_lock.lock().await;
        let seen_generation = self.snapshot.read().await.generation;
        let now = Instant::now();
        let read_result = self.read_from_cache().await;
        let mut guard = self.snapshot.write().await;
        if guard.generation != seen_generation {
            return Ok(self.to_view(&guard));
        }
        match read_result {
            Ok(Some(stored)) => {
                let next_gen = guard.generation.wrapping_add(1);
                *guard = CachedGrayBots {
                    generation: next_gen,
                    bot_set: stored.bot_uuids.iter().cloned().collect(),
                    bot_list: stored.bot_uuids,
                    source: CliChatA2aGrayBotsSource::Cache,
                    updated_by: Some(stored.updated_by),
                    updated_at_ms: Some(stored.updated_at_ms),
                    fetched_at: Some(now),
                };
                Ok(self.to_view(&guard))
            }
            Ok(None) => {
                let next_gen = guard.generation.wrapping_add(1);
                *guard = self.fallback_snapshot(next_gen, now);
                Ok(self.to_view(&guard))
            }
            Err(error) => Err(ServiceError::InternalError(format!(
                "cli_chat_a2a_gray cache read failed: {error}"
            ))),
        }
    }

    async fn replace_gray_bots(
        &self,
        bot_uuids: Vec<String>,
        updated_by: String,
    ) -> ServiceResult<CliChatA2aGrayPolicyView> {
        let normalized = normalize_gray_bot_uuids(bot_uuids);
        let snapshot = CliChatA2aGrayBotsSnapshot {
            bot_uuids: normalized.clone(),
            updated_by: updated_by.clone(),
            updated_at_ms: now_ms_i64(),
        };
        let bytes = serde_json::to_vec(&snapshot).map_err(|err| {
            ServiceError::InternalError(format!("serialize cli_chat_a2a_gray bots failed: {err}"))
        })?;
        self.cache
            .set_value(&self.cache_key, bytes, None, CacheSetMode::Upsert)
            .await
            .map_err(|err| {
                ServiceError::InternalError(format!("cli_chat_a2a_gray cache write failed: {err}"))
            })?;
        let mut guard = self.snapshot.write().await;
        let next_gen = guard.generation.wrapping_add(1);
        *guard = CachedGrayBots {
            generation: next_gen,
            bot_set: normalized.iter().cloned().collect(),
            bot_list: normalized,
            source: CliChatA2aGrayBotsSource::Cache,
            updated_by: Some(snapshot.updated_by),
            updated_at_ms: Some(snapshot.updated_at_ms),
            fetched_at: Some(Instant::now()),
        };
        let view = self.to_view(&guard);
        drop(guard);
        tracing::info!(
            cache_key = %self.cache_key,
            mode = self.mode.as_str(),
            bot_count = view.bot_uuids.len(),
            updated_by = %updated_by,
            "cli_chat_a2a_gray bot allowlist updated in cache"
        );
        Ok(view)
    }

    async fn clear_gray_bots_override(
        &self,
        cleared_by: String,
    ) -> ServiceResult<CliChatA2aGrayPolicyView> {
        self.cache.delete(&self.cache_key).await.map_err(|err| {
            ServiceError::InternalError(format!("cli_chat_a2a_gray cache delete failed: {err}"))
        })?;
        let mut guard = self.snapshot.write().await;
        let next_gen = guard.generation.wrapping_add(1);
        *guard = self.fallback_snapshot(next_gen, Instant::now());
        let view = self.to_view(&guard);
        drop(guard);
        tracing::info!(
            cache_key = %self.cache_key,
            mode = self.mode.as_str(),
            bot_count = view.bot_uuids.len(),
            cleared_by = %cleared_by,
            "cli_chat_a2a_gray cache override cleared; reverted to config defaults"
        );
        Ok(view)
    }
}

/// Application-layer service wrapping [`CliChatA2aGrayPolicyPort`] for Human-only
/// admin endpoints, keeping HTTP adapters decoupled from outbound cache ports.
#[derive(Clone)]
pub struct CliChatA2aGrayAdmin {
    policy: Arc<dyn CliChatA2aGrayPolicyPort>,
    operator_staff_nos: BTreeSet<String>,
}

impl CliChatA2aGrayAdmin {
    pub fn new(
        policy: Arc<dyn CliChatA2aGrayPolicyPort>,
        operator_staff_nos: BTreeSet<String>,
    ) -> Self {
        Self { policy, operator_staff_nos }
    }

    fn require_human(caller: &CallerContext) -> ServiceResult<&HumanActor> {
        match caller {
            CallerContext::Public => {
                Err(ServiceError::Unauthorized("authenticated Human required".into()))
            }
            CallerContext::Human(human)
                if !human.staff_no.trim().is_empty()
                    && human.actor_id == format!("human_{}", human.staff_no) =>
            {
                Ok(human)
            }
            _ => Err(ServiceError::Forbidden("authenticated Human required".into())),
        }
    }

    fn require_operator(&self, caller: &CallerContext) -> ServiceResult<String> {
        let human = Self::require_human(caller)?;
        if self.operator_staff_nos.contains(&human.staff_no) {
            Ok(human.actor_id.clone())
        } else {
            Err(ServiceError::Forbidden("gray policy operator required".into()))
        }
    }
}

#[async_trait]
impl CliChatA2aGrayAdminService for CliChatA2aGrayAdmin {
    async fn get_policy(&self, caller: CallerContext) -> ServiceResult<CliChatA2aGrayPolicyView> {
        Self::require_human(&caller)?;
        self.policy.get_policy().await
    }

    async fn replace_gray_bots(
        &self,
        caller: CallerContext,
        bot_uuids: Vec<String>,
    ) -> ServiceResult<CliChatA2aGrayPolicyView> {
        let actor = self.require_operator(&caller)?;
        self.policy.replace_gray_bots(bot_uuids, actor).await
    }

    async fn clear_gray_bots_override(
        &self,
        caller: CallerContext,
    ) -> ServiceResult<CliChatA2aGrayPolicyView> {
        let actor = self.require_operator(&caller)?;
        self.policy.clear_gray_bots_override(actor).await
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use bcs_cache_local::InMemoryCachePlugin;

    #[tokio::test]
    async fn disable_and_all_modes_ignore_bot_list() {
        let cache = Arc::new(InMemoryCachePlugin::new());
        let disabled = CacheCliChatA2aGrayPolicy::new(
            &CliChatA2aGrayConfig {
                mode: CliChatA2aGrayMode::Disable,
                bot_uuids: vec!["bot-1".into()],
                ..Default::default()
            },
            cache.clone(),
            "bcs:",
            "pre",
        );
        assert!(!disabled.matches_bot("bot-1").await);

        let all = CacheCliChatA2aGrayPolicy::new(
            &CliChatA2aGrayConfig {
                mode: CliChatA2aGrayMode::All,
                bot_uuids: vec![],
                ..Default::default()
            },
            cache,
            "bcs:",
            "pre",
        );
        assert!(all.matches_bot("any-bot").await);
    }

    #[tokio::test]
    async fn gray_mode_uses_config_fallback_then_hot_updates_via_cache() {
        let cache = Arc::new(InMemoryCachePlugin::new());
        let cfg = CliChatA2aGrayConfig {
            mode: CliChatA2aGrayMode::Gray,
            bot_uuids: vec!["bot-default".into()],
            ..Default::default()
        };
        let pod_a = CacheCliChatA2aGrayPolicy::with_refresh_interval(
            &cfg,
            cache.clone(),
            "bcs:",
            "pre",
            Duration::from_millis(0),
        );
        let pod_b = CacheCliChatA2aGrayPolicy::with_refresh_interval(
            &cfg,
            cache,
            "bcs:",
            "pre",
            Duration::from_millis(0),
        );

        let initial = pod_a.get_policy().await.unwrap();
        assert_eq!(initial.source, CliChatA2aGrayBotsSource::Config);
        assert_eq!(initial.bot_uuids, vec!["bot-default"]);
        assert!(pod_a.matches_bot("bot-default").await);
        assert!(!pod_a.matches_bot("bot-hot").await);

        let updated = pod_a
            .replace_gray_bots(
                vec![" bot-hot ".into(), "bot-hot".into(), "".into()],
                "human_1001".into(),
            )
            .await
            .unwrap();
        assert_eq!(updated.source, CliChatA2aGrayBotsSource::Cache);
        assert_eq!(updated.bot_uuids, vec!["bot-hot"]);
        assert_eq!(updated.updated_by.as_deref(), Some("human_1001"));

        // Another pod sharing the same cache sees the hot update immediately on refresh.
        assert!(pod_b.matches_bot("bot-hot").await);
        assert!(!pod_b.matches_bot("bot-default").await);

        let cleared = pod_a
            .clear_gray_bots_override("human_1001".into())
            .await
            .unwrap();
        assert_eq!(cleared.source, CliChatA2aGrayBotsSource::Config);
        assert_eq!(cleared.bot_uuids, vec!["bot-default"]);
        assert!(pod_b.matches_bot("bot-default").await);
        assert!(!pod_b.matches_bot("bot-hot").await);
    }

    #[tokio::test]
    async fn admin_service_enforces_human_caller() {
        let cache = Arc::new(InMemoryCachePlugin::new());
        let policy = Arc::new(CacheCliChatA2aGrayPolicy::new(
            &CliChatA2aGrayConfig {
                mode: CliChatA2aGrayMode::Gray,
                bot_uuids: vec![],
                ..Default::default()
            },
            cache,
            "bcs:",
            "pre",
        ));
        let read_only = CliChatA2aGrayAdmin::new(policy.clone(), Default::default());
        let admin = CliChatA2aGrayAdmin::new(policy, ["1001".to_owned()].into());

        assert!(matches!(
            admin.get_policy(CallerContext::Public).await,
            Err(ServiceError::Unauthorized(_))
        ));
        assert!(matches!(
            admin
                .replace_gray_bots(
                    CallerContext::Bot(bcs_service_api::BotActor {
                        bot_uuid: "bot-1".into()
                    }),
                    vec!["bot-1".into()]
                )
                .await,
            Err(ServiceError::Forbidden(_))
        ));
        let human = CallerContext::Human(HumanActor {
            actor_id: "human_1001".into(),
            staff_no: "1001".into(),
        });
        assert!(read_only.get_policy(human.clone()).await.is_ok());
        assert!(matches!(
            read_only.replace_gray_bots(human.clone(), vec![]).await,
            Err(ServiceError::Forbidden(_))
        ));
        assert!(matches!(
            read_only.clear_gray_bots_override(human.clone()).await,
            Err(ServiceError::Forbidden(_))
        ));
        let viewer = CallerContext::Human(HumanActor {
            actor_id: "human_01001".into(),
            staff_no: "01001".into(),
        });
        assert!(admin.get_policy(viewer.clone()).await.is_ok());
        assert!(matches!(
            admin.replace_gray_bots(viewer.clone(), vec!["bot-2".into()]).await,
            Err(ServiceError::Forbidden(_))
        ));
        assert!(matches!(
            admin.clear_gray_bots_override(viewer).await,
            Err(ServiceError::Forbidden(_))
        ));
        let updated = admin
            .replace_gray_bots(human, vec!["bot-1".into()])
            .await
            .unwrap();
        assert_eq!(updated.bot_uuids, vec!["bot-1"]);
        assert_eq!(updated.updated_by.as_deref(), Some("human_1001"));
    }
}
