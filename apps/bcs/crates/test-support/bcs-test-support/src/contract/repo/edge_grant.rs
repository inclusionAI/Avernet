//! `EdgeGrantRepoPort` conformance harness (Rule 25).
//!
//! Concrete implementations (SQLite, MySQL, in-memory …) call
//! [`run_edge_grant_repo_contract`] from a `tests/conformance_edge_grant.rs`
//! driver, passing grant and profile ports backed by the same store.

use bcs_domain::edge_permission::{
    EdgeGrant, EdgeStatus, GrantKind, OriginatorPolicyType,
};
use bcs_service_api::port::repo::{EdgeGrantRepoPort, PermissionProfileRepoPort};
use bcs_service_api::ServiceError;

use crate::friend_edges::seed_friend_grant;

/// Rule 25 conformance suite for `EdgeGrantRepoPort`.
///
/// Covers reciprocal Bot and directed Human friendship, wrong-ref discrimination,
/// idempotent insert on the `(from, to, env, grant_ref_id)` unique key,
/// `list_active_grants`, `list_friends`, `revoke_grant`, and the default
/// profile id read. `env` / `target_bot` / `human` are driver-supplied so the
/// same suite can target either seeded or fresh state.
pub async fn run_edge_grant_repo_contract(
    repo: &dyn EdgeGrantRepoPort,
    profiles: &dyn PermissionProfileRepoPort,
    env: &str,
    target_bot: &str,
    human: &str,
) {
    // 1. No friend edge initially (no grants seeded for this human→target pair).
    assert!(
        !repo.has_friend_edge(human, target_bot, env).await.unwrap(),
        "no friend edge before any grant"
    );

    // 2. The grant port must see the default profile created through the profile port.
    let default_id = profiles.ensure_default_profile(target_bot, env).await.unwrap();
    assert_eq!(repo.get_default_profile_id(target_bot, env).await, Some(default_id));

    // 3. Insert a friend edge (human → target, grant_ref = target's default).
    let edge = EdgeGrant {
        edge_id: 0,
        env: env.into(),
        from_id: human.into(),
        to_id: target_bot.into(),
        grant_kind: GrantKind::PermissionProfile,
        grant_ref_id: default_id,
        rules: None,
        status: EdgeStatus::Approved,
        originator_policy_type: OriginatorPolicyType::Any,
        originator_policy_data: None,
    };
    let edge_id = repo.insert_grant(edge.clone()).await.unwrap();

    // 4. has_friend_edge both directions (D12 symmetric).
    assert!(
        repo.has_friend_edge(human, target_bot, env).await.unwrap(),
        "friend edge after insert (forward)"
    );
    assert!(
        repo.has_friend_edge(target_bot, human, env).await.unwrap(),
        "friend edge after insert (reverse)"
    );

    let candidates = [target_bot.to_owned()];
    let human_friends = repo.find_human_friend_bots(human, env, &candidates).await.unwrap();
    assert!(human_friends.contains(target_bot));

    // The same outbound grant from a Bot authorizes only that direction, not friendship.
    let peer = format!("{target_bot}:peer");
    profiles.ensure_default_profile(&peer, env).await.unwrap();
    seed_friend_grant(profiles, repo, &peer, target_bot, env).await;
    assert!(repo.is_authorized(&peer, target_bot, env).await);
    assert!(!repo.has_friend_edge(&peer, target_bot, env).await.unwrap());
    assert!(!repo.has_friend_edge(target_bot, &peer, env).await.unwrap());
    assert!(
        matches!(repo.find_human_friend_bots(&peer, env, &candidates).await,
            Err(ServiceError::InvalidOperation { .. })),
        "a Bot must not use the Human-only lookup"
    );
    seed_friend_grant(profiles, repo, target_bot, &peer, env).await;
    assert!(repo.has_friend_edge(&peer, target_bot, env).await.unwrap());
    assert!(repo.has_friend_edge(target_bot, &peer, env).await.unwrap());

    // 5. list_active_grants has exactly the friend edge.
    let grants = repo.list_active_grants(human, target_bot, env).await;
    assert_eq!(grants.len(), 1, "one active grant after friend insert");
    assert_eq!(grants[0].edge_id, edge_id);

    // 6. list_friends(human) contains target.
    assert!(
        repo.list_friends(human, env)
            .await
            .unwrap()
            .iter()
            .any(|f| f == target_bot),
        "target appears in human's friend list"
    );

    // 7. Insert a WRONG-ref edge (same pair, wrong grant_ref_id). It is active
    //    but is NOT a friend edge (D12 discrimination: only the default-ref
    //    edge counts as a friend).
    let wrong = EdgeGrant {
        edge_id: 0,
        grant_ref_id: default_id + 1,
        ..edge.clone()
    };
    repo.insert_grant(wrong).await.unwrap();
    let grants2 = repo.list_active_grants(human, target_bot, env).await;
    assert_eq!(grants2.len(), 2, "both edges active (friend + wrong-ref)");

    //    friend list still contains target exactly once (wrong-ref excluded by D12).
    let friends2: Vec<_> = repo
        .list_friends(human, env)
        .await
        .unwrap()
        .into_iter()
        .filter(|f| f == target_bot)
        .collect();
    assert_eq!(
        friends2.len(),
        1,
        "target appears once in friend list (D12 wrong-ref excluded)"
    );

    // 8. Idempotent insert: duplicate (from,to,env,grant_ref) upserts in
    //    place (SQLite ON CONFLICT DO UPDATE / MySQL ON DUPLICATE KEY
    //    UPDATE). A second insert with the same key — even under a different
    //    `edge_id` — does NOT add a new active grant and returns the
    //    existing row id.
    let dup = EdgeGrant {
        edge_id: 1234,
        ..edge.clone()
    };
    let dup_id = repo.insert_grant(dup)
        .await
        .expect("dup insert must not error (ON CONFLICT)");
    assert_eq!(dup_id, edge_id, "duplicate insert returns existing id");
    assert_eq!(
        repo.list_active_grants(human, target_bot, env).await.len(),
        2,
        "dup blocked by unique key — still two active grants"
    );

    // 9. Revoke the friend edge → has_friend_edge false (default revoked, the
    //    wrong-ref edge cannot substitute for a friend edge).
    repo.revoke_grant(edge_id, env).await.unwrap();
    assert!(
        !repo.has_friend_edge(human, target_bot, env).await.unwrap(),
        "revoked friend edge → not friends (wrong-ref does not count)"
    );
    assert_eq!(
        repo.list_active_grants(human, target_bot, env).await.len(),
        1,
        "wrong-ref still active after friend revoke"
    );
}