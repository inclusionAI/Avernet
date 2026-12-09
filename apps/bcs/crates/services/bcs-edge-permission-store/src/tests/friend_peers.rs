use super::*;
use crate::memory::{MemoryEdgeGrantStore, MemoryPermissionProfileStore};

const HUMAN: &str = "human_Alice";

async fn seed_matrix(
    repo: &dyn EdgeGrantRepoPort,
    profiles: &dyn PermissionProfileRepoPort,
) -> u64 {
    let a = profiles.ensure_default_profile("A", "dev").await.unwrap();
    let b = profiles.ensure_default_profile("B", "dev").await.unwrap();
    repo.insert_grant(default_grant("A", "B", "dev", b)).await.unwrap();
    repo.insert_grant(default_grant("C", "A", "dev", a)).await.unwrap();
    // Both directions deduplicate to one candidate peer.
    repo.insert_grant(default_grant("B", "A", "dev", a)).await.unwrap();

    let trailing = profiles.ensure_default_profile("B ", "dev").await.unwrap();
    let mut revoked = default_grant("A", "B ", "dev", trailing);
    revoked.status = EdgeStatus::Revoked;
    repo.insert_grant(revoked).await.unwrap();

    let lower = profiles.ensure_default_profile("b", "dev").await.unwrap();
    repo.insert_grant(default_grant("A", "b", "dev", lower + 100)).await.unwrap();

    let other = profiles.ensure_default_profile("D", "other").await.unwrap();
    repo.insert_grant(default_grant("A", "D", "other", other)).await.unwrap();

    let rules = profiles.ensure_default_profile("E", "dev").await.unwrap();
    let mut rules_grant = default_grant("A", "E", "dev", rules);
    rules_grant.grant_kind = GrantKind::Rules;
    repo.insert_grant(rules_grant).await.unwrap();

    // Each of these reverse edges is valid; its opposite is revoked, wrong-ref,
    // in another environment, rules-typed or references an inactive profile.
    for peer in ["B ", "b", "D", "E", "F", "A"] {
        repo.insert_grant(default_grant(peer, "A", "dev", a)).await.unwrap();
    }
    let human_profile = profiles.ensure_default_profile(HUMAN, "dev").await.unwrap();
    for from in ["wrong-way", "human_other"] {
        repo.insert_grant(default_grant(from, HUMAN, "dev", human_profile)).await.unwrap();
    }
    let human_friend = profiles.ensure_default_profile("H", "dev").await.unwrap();
    repo.insert_grant(default_grant(HUMAN, "H", "dev", human_friend)).await.unwrap();

    let inactive = profiles.ensure_default_profile("F", "dev").await.unwrap();
    repo.insert_grant(default_grant("A", "F", "dev", inactive)).await.unwrap();
    inactive
}

async fn assert_matrix(repo: &dyn EdgeGrantRepoPort) {
    let candidates = ["B", "C", "B", "B ", "b", "D", "E"].map(str::to_owned);
    let peers = repo.find_friend_peers("A", "dev", &candidates).await.unwrap();
    assert_eq!(peers, HashSet::from(["B".into()]));
    assert!(!repo.has_friend_edge("C", "A", "dev").await.unwrap());
    assert!(!repo.has_friend_edge("A", "C", "dev").await.unwrap());
    assert!(!repo.has_friend_edge("A", "D", "dev").await.unwrap());
    assert!(repo.find_friend_peers("A", "dev", &[]).await.unwrap().is_empty());

    assert!(repo.find_friend_peers("A", "dev", &["F".into()]).await.unwrap().is_empty());
    assert!(repo.find_friend_peers("A ", "dev", &["B".into()]).await.unwrap().is_empty());
    assert!(repo.find_friend_peers("a", "dev", &["B".into()]).await.unwrap().is_empty());
    assert_eq!(repo.list_friends("A", "dev").await.unwrap(), vec!["B"]);

    assert!(!repo.has_friend_edge("A", "A", "dev").await.unwrap());
    for from in ["wrong-way", "human_other"] {
        assert!(!repo.has_friend_edge(from, HUMAN, "dev").await.unwrap());
        assert!(!repo.has_friend_edge(HUMAN, from, "dev").await.unwrap());
    }
    let page = FriendListQuery { target_type: None, offset: 0, limit: 100 };
    for (actor, expected) in [("A", vec!["B"]), ("B", vec!["A"]), ("C", vec![]),
                              (HUMAN, vec!["H"]), ("H", vec![HUMAN])] {
        let result = repo.list_friends_paginated(actor, "dev", page).await.unwrap();
        assert_eq!(result.total, expected.len() as u64);
        assert_eq!(result.items, expected, "roster for {actor}");
    }
    // Human→Bot keeps its direction, while friendship reads agree at both ends.
    assert_eq!(
        repo.find_friend_peers(HUMAN, "dev", &["H".into()]).await.unwrap(),
        HashSet::from(["H".into()])
    );
    assert!(repo.has_friend_edge(HUMAN, "H", "dev").await.unwrap());
    assert!(repo.has_friend_edge("H", HUMAN, "dev").await.unwrap());
    assert_eq!(repo.find_friend_peers("H", "dev", &[HUMAN.into()]).await.unwrap(), HashSet::from([HUMAN.into()]));
}

async fn assert_chunk_sizes(
    repo: &dyn EdgeGrantRepoPort,
    profiles: &dyn PermissionProfileRepoPort,
) {
    let all: Vec<String> = (0..257).map(|index| format!("chunk-{index:03}")).collect();
    let actor_profile = profiles.ensure_default_profile("A", "dev").await.unwrap();
    for peer in &all {
        let profile = profiles.ensure_default_profile(peer, "dev").await.unwrap();
        repo.insert_grant(default_grant("A", peer, "dev", profile)).await.unwrap();
        repo.insert_grant(default_grant(peer, "A", "dev", actor_profile)).await.unwrap();
    }
    for count in [0usize, 1, 100, 101, 257] {
        let mut candidates = all[..count].to_vec();
        if let Some(first) = candidates.first().cloned() {
            candidates.push(first);
            candidates.push(all[count - 1].clone());
        }
        let peers = repo.find_friend_peers("A", "dev", &candidates).await.unwrap();
        assert_eq!(peers, all[..count].iter().cloned().collect::<HashSet<_>>());
    }
}

#[tokio::test]
async fn sqlite_friend_peer_matrix() {
    let store = sqlite_store().await;
    let profiles = DbPermissionProfileStore::sqlite(store.db.clone());
    let inactive = seed_matrix(&store, &profiles).await;
    store.db.execute(DbStatement::with_params(
        "UPDATE permission_profiles SET status = 'inactive' WHERE id = ?",
        vec![DbValue::from(inactive)],
    )).await.unwrap();
    assert_matrix(&store).await;
    assert_chunk_sizes(&store, &profiles).await;

    store.db.execute(DbStatement::new("DROP TABLE permission_profiles")).await.unwrap();
    assert!(store.find_friend_peers("A", "dev", &["B".into()]).await.is_err());
    assert!(store.has_friend_edge("A", "B", "dev").await.is_err());
    assert!(store.list_friends("A", "dev").await.is_err());
    assert!(store.find_friend_peers("A", "dev", &[]).await.unwrap().is_empty());
}

#[tokio::test]
async fn memory_friend_peer_matrix_matches_sqlite() {
    let profiles = Arc::new(MemoryPermissionProfileStore::new());
    let store = MemoryEdgeGrantStore::new(profiles.clone());
    let inactive = seed_matrix(&store, profiles.as_ref()).await;
    profiles.set_profile_status_for_test(inactive, ProfileStatus::Deleted).await;
    assert_matrix(&store).await;
    assert_chunk_sizes(&store, profiles.as_ref()).await;
}

#[test]
fn friend_mysql_unbounded_query_keeps_exact_actor_predicates_and_matching_binds() {
    let (sql, params) = friend_peers_cte(EdgeGrantSqlFlavor::Mysql, "A", "dev", None);
    assert!(sql.contains("CAST(g.from_id AS BINARY) = CAST(? AS BINARY)"));
    assert!(sql.contains("CAST(g.to_id AS BINARY) = CAST(? AS BINARY)"));
    assert_eq!(sql.matches('?').count(), params.len());
}

#[test]
fn friend_mysql_query_binds_identities_and_preserves_exact_residuals() {
    let candidates = ["B ".to_string(), "b".to_string()];
    let (sql, params) = friend_peers_cte(
        EdgeGrantSqlFlavor::Mysql,
        "A'quote",
        "dev",
        Some(&candidates),
    );
    assert!(sql.starts_with("WITH friend_ids(peer_id) AS"));
    assert!(sql.contains("AND g.to_id IN (?, ?)"));
    assert!(sql.contains("AND g.from_id IN (?, ?)"));
    assert!(sql.contains("CAST(g.from_id AS BINARY) = CAST(? AS BINARY)"));
    assert!(sql.contains("CAST(g.to_id AS BINARY) = CAST(? AS BINARY)"));
    assert!(sql.contains("CAST(p.bot_id AS BINARY) = CAST(g.to_id AS BINARY)"));
    assert!(!sql.contains("A'quote"));
    assert!(!sql.contains("B "));
    assert_eq!(params.iter().filter(|value| **value == DbValue::from("A'quote")).count(), 4);
    assert_eq!(params.iter().filter(|value| **value == DbValue::from("B ")).count(), 4);
    assert_eq!(sql.matches('?').count(), params.len());
}
