//! No Connect history: retry authority derives only from an actual transition.
use super::*;

const HUMAN: &str = "human_4939";
const BOT: &str = "tc:4939";
const ENV: &str = "test";

async fn fixture() -> (MemoryEdgeGrantStore, EdgeGrant) {
    let profiles = Arc::new(MemoryPermissionProfileStore::new());
    let profile = profiles.ensure_default_profile(BOT, ENV).await.unwrap();
    let store = MemoryEdgeGrantStore::new(profiles);
    let mut edge = EdgeGrant {
        edge_id: 0, env: ENV.into(), from_id: HUMAN.into(), to_id: BOT.into(),
        grant_kind: GrantKind::PermissionProfile, grant_ref_id: profile, rules: None,
        status: EdgeStatus::Approved, originator_policy_type: bcs_domain::edge_permission::OriginatorPolicyType::Any,
        originator_policy_data: None,
    };
    edge.edge_id = store.insert_grant(edge.clone()).await.unwrap();
    (store, edge)
}

#[tokio::test]
async fn ordinary_revoke_does_not_create_sync_eligibility() {
    let (store, edge) = fixture().await;
    assert_eq!(store.revoke_friend_relation(HUMAN, BOT, ENV).await.unwrap(), vec![edge.edge_id]);
    assert!(store.claim_friend_auth_revoke(HUMAN, BOT, ENV).await.unwrap().is_none());
    assert!(store.revoke_friend_relation_with_auth_sync(HUMAN, BOT, ENV).await.unwrap().is_empty());
    assert!(store.claim_friend_auth_revoke(HUMAN, BOT, ENV).await.unwrap().is_none());
}

#[tokio::test]
async fn tracked_revoke_without_connect_history_retries_only_until_success() {
    let (store, edge) = fixture().await;
    assert!(store.claim_friend_auth_revoke(HUMAN, BOT, ENV).await.unwrap().is_none());
    assert_eq!(store.revoke_friend_relation_with_auth_sync(HUMAN, BOT, ENV).await.unwrap(), vec![edge.edge_id]);
    let first = store.claim_friend_auth_revoke(HUMAN, BOT, ENV).await.unwrap().unwrap();
    assert_eq!(first.edge_id, edge.edge_id);
    assert!(store.revoke_friend_relation_with_auth_sync(HUMAN, BOT, ENV).await.unwrap().is_empty());
    assert!(store.claim_friend_auth_revoke(HUMAN, BOT, ENV).await.unwrap().is_none());
    store.finish_friend_auth_revoke(&first, ENV, false).await.unwrap();
    let retry = store.claim_friend_auth_revoke(HUMAN, BOT, ENV).await.unwrap().unwrap();
    assert_eq!(first.request_id, retry.request_id);
    assert_ne!(first.claim_id, retry.claim_id);
    store.finish_friend_auth_revoke(&first, ENV, true).await.unwrap();
    assert!(store.claim_friend_auth_revoke(HUMAN, BOT, ENV).await.unwrap().is_none(), "stale ack cannot release current claim");
    store.finish_friend_auth_revoke(&retry, ENV, true).await.unwrap();
    assert!(store.claim_friend_auth_revoke(HUMAN, BOT, ENV).await.unwrap().is_none());
    assert!(store.revoke_friend_relation_with_auth_sync(HUMAN, BOT, ENV).await.unwrap().is_empty());
    assert!(store.claim_friend_auth_revoke(HUMAN, BOT, ENV).await.unwrap().is_none(), "success must not be replayed");
}

#[tokio::test]
async fn concurrent_memory_consumers_get_only_one_claim() {
    let (store, _) = fixture().await;
    store.revoke_friend_relation_with_auth_sync(HUMAN, BOT, ENV).await.unwrap();
    let (a, b) = tokio::join!(store.claim_friend_auth_revoke(HUMAN, BOT, ENV), store.claim_friend_auth_revoke(HUMAN, BOT, ENV));
    assert_eq!(usize::from(a.unwrap().is_some()) + usize::from(b.unwrap().is_some()), 1);
}

#[tokio::test]
async fn abandoned_memory_lease_is_reclaimable_and_fences_stale_completion() {
    let (store, _) = fixture().await;
    store.revoke_friend_relation_with_auth_sync(HUMAN, BOT, ENV).await.unwrap();
    let old = store.claim_friend_auth_revoke(HUMAN, BOT, ENV).await.unwrap().unwrap();
    store.pending_auth_revokes.lock().unwrap().get_mut(&(HUMAN.into(), BOT.into(), ENV.into()))
        .unwrap().claimed_at_ms = 0;
    let current = store.claim_friend_auth_revoke(HUMAN, BOT, ENV).await.unwrap().unwrap();
    assert_ne!(old.claim_id, current.claim_id);
    store.finish_friend_auth_revoke(&old, ENV, true).await.unwrap();
    store.finish_friend_auth_revoke(&old, ENV, false).await.unwrap();
    assert!(store.claim_friend_auth_revoke(HUMAN, BOT, ENV).await.unwrap().is_none());
    store.finish_friend_auth_revoke(&current, ENV, true).await.unwrap();
    assert!(store.claim_friend_auth_revoke(HUMAN, BOT, ENV).await.unwrap().is_none());
}

#[tokio::test]
async fn new_transition_has_new_token_and_is_not_completed_by_old_response() {
    let (store, edge) = fixture().await;
    store.revoke_friend_relation_with_auth_sync(HUMAN, BOT, ENV).await.unwrap();
    let old = store.claim_friend_auth_revoke(HUMAN, BOT, ENV).await.unwrap().unwrap();
    store.insert_grant(edge).await.unwrap();
    assert!(store.claim_friend_auth_revoke(HUMAN, BOT, ENV).await.unwrap().is_none(), "never tear down a live friend");
    store.revoke_friend_relation_with_auth_sync(HUMAN, BOT, ENV).await.unwrap();
    store.finish_friend_auth_revoke(&old, ENV, true).await.unwrap();
    let current = store.claim_friend_auth_revoke(HUMAN, BOT, ENV).await.unwrap().unwrap();
    assert_ne!(old.request_id, current.request_id);
    store.finish_friend_auth_revoke(&old, ENV, false).await.unwrap();
    assert!(store.claim_friend_auth_revoke(HUMAN, BOT, ENV).await.unwrap().is_none());
    store.finish_friend_auth_revoke(&current, ENV, true).await.unwrap();
}

#[tokio::test]
async fn memory_tokens_require_exact_actor_pair_and_environment() {
    let (store, _) = fixture().await;
    for (human, bot, env) in [("human_other", BOT, ENV), (HUMAN, "other:4939", ENV), (HUMAN, BOT, "prod")] {
        assert!(store.revoke_friend_relation_with_auth_sync(human, bot, env).await.unwrap().is_empty());
        assert!(store.claim_friend_auth_revoke(human, bot, env).await.unwrap().is_none());
    }
    store.revoke_friend_relation_with_auth_sync(HUMAN, BOT, ENV).await.unwrap();
    for (human, bot, env) in [("human_4939 ", BOT, ENV), (HUMAN, "TC:4939", ENV), (HUMAN, BOT, "TEST")] {
        assert!(store.claim_friend_auth_revoke(human, bot, env).await.unwrap().is_none());
    }
    let claim = store.claim_friend_auth_revoke(HUMAN, BOT, ENV).await.unwrap().unwrap();
    store.finish_friend_auth_revoke(&claim, "prod", true).await.unwrap();
    store.finish_friend_auth_revoke(&claim, ENV, false).await.unwrap();
    assert!(store.claim_friend_auth_revoke(HUMAN, BOT, ENV).await.unwrap().is_some());
}

#[tokio::test]
async fn rules_and_nondefault_grants_never_create_retry_tokens() {
    let (store, mut edge) = fixture().await;
    store.revoke_friend_relation(HUMAN, BOT, ENV).await.unwrap();
    edge.grant_ref_id += 1;
    store.insert_grant(edge.clone()).await.unwrap();
    edge.grant_kind = GrantKind::Rules;
    store.insert_grant(edge).await.unwrap();
    assert!(store.revoke_friend_relation_with_auth_sync(HUMAN, BOT, ENV).await.unwrap().is_empty());
    assert!(store.claim_friend_auth_revoke(HUMAN, BOT, ENV).await.unwrap().is_none());
    assert!(store.pending_auth_revokes.lock().unwrap().is_empty());
}
