//! Seed the same default-profile edges that Connect approves, without invoking HTTP.
use bcs_domain::edge_permission::{EdgeGrant, EdgeStatus, GrantKind};
use bcs_service_api::port::repo::{EdgeGrantRepoPort, PermissionProfileRepoPort};

pub async fn seed_friend_grant(
    profiles: &dyn PermissionProfileRepoPort, grants: &dyn EdgeGrantRepoPort,
    from: &str, to: &str, env: &str,
) -> u64 {
    assert!(!to.starts_with("human_"));
    let profile = profiles.ensure_default_profile(to, env).await.expect("seed default profile");
    grants.insert_grant(EdgeGrant {
        edge_id: 0, env: env.into(), from_id: from.into(), to_id: to.into(),
        grant_kind: GrantKind::PermissionProfile, grant_ref_id: profile, rules: None,
        status: EdgeStatus::Approved, originator_policy_type: Default::default(),
        originator_policy_data: None,
    }).await.expect("seed friend grant")
}

pub async fn seed_friendship(
    profiles: &dyn PermissionProfileRepoPort, grants: &dyn EdgeGrantRepoPort,
    a: &str, b: &str, env: &str,
) {
    assert_ne!(a, b);
    assert!(!(a.starts_with("human_") && b.starts_with("human_")));
    for (from, to) in [(a, b), (b, a)] {
        if !to.starts_with("human_") {
            seed_friend_grant(profiles, grants, from, to, env).await;
        }
    }
}
