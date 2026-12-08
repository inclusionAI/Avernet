//! Creation contracts on real migrated SQLite and MySQL databases.
use super::*;
use anyhow::Context;

/// On a retained CI/PAD SPACE key the upsert can hit a *revoked* row for a
/// different applicant. Such collisions must roll back; on an exact SQLite
/// key the distinct applicant can be granted without reviving the original.
pub(super) async fn verify_approval_identity(
    db: Arc<dyn DbPlugin>,
    flavor: DbSqlFlavor,
    env: &str,
) -> Result<()> {
    let service = connect_service(db.clone(), flavor, env, None);
    let grants = DbEdgeGrantStore::new(db.clone(), flavor);
    for (bot, alias, auto) in [
        ("manual-collision", "human_FIRST", false),
        ("auto-collision", "human_first ", true),
    ] {
        seed_bot(db.as_ref(), env, bot, "owner").await?;
        if auto {
            db.execute(DbStatement::with_params(
                "UPDATE bcs_bots SET friend_check_in_strategy='OPEN' WHERE env=? AND bot_uuid=?",
                vec![env.into(), bot.into()],
            ))
            .await?;
        }
        let original = "human_first";
        let first = service.create_connect(original, bot, None, None).await?;
        if !auto {
            service
                .approve(&first.request_ids[0], "owner", None)
                .await?;
        }
        service.revoke_friend(original, bot, None).await?;
        let second = service.create_connect(alias, bot, None, None).await;
        if flavor == DbSqlFlavor::Sqlite {
            // SQLite's binary unique key admits a genuinely distinct identity.
            // Granting it must not bring the original applicant back.
            let created = second?;
            if !auto { service.approve(&created.request_ids[0], "owner", None).await?; }
            assert!(!grants.has_friend_edge(original, bot, env).await?);
            assert!(grants.has_friend_edge(alias, bot, env).await?);
            continue;
        }
        if auto {
            anyhow::ensure!(second.is_err(), "colliding auto approval must roll back");
            let rows = db.query(DbStatement::with_params(
                "SELECT id FROM permission_requests WHERE env=? AND to_id=? AND CAST(from_id AS BINARY)=CAST(? AS BINARY)",
                vec![env.into(), bot.into(), alias.into()],
            )).await?;
            anyhow::ensure!(rows.is_empty(), "failed auto creation left a snapshot");
        } else {
            let id = second?.request_ids.remove(0);
            anyhow::ensure!(
                service.approve(&id, "owner", None).await.is_err(),
                "colliding approval must roll back"
            );
            let request = service.get_request(&id).await?;
            assert_eq!(request.status, RequestStatus::Pending);
            assert!(request.edge_id.is_none());
        }
        assert!(!grants.has_friend_edge(original, bot, env).await?);
        assert!(!grants.has_friend_edge(alias, bot, env).await?);
    }
    // A claimed request binds the exact edge returned by the upsert, even
    // when it already carries that binding. MySQL reports changed (not matched) rows.
    let bot = "bound-approval";
    let human = "human_bound";
    seed_bot(db.as_ref(), env, bot, "owner").await?;
    let pending = service.create_connect(human, bot, None, None).await?;
    let id = &pending.request_ids[0];
    let profile = DbPermissionProfileStore::new(db.clone(), flavor).ensure_default_profile(bot, env).await?;
    let edge = grants.insert_grant(grant(env, human, bot, profile)).await?;
    DbPermissionRequestStore::new(db, flavor).backfill_edge_id(id, env, edge).await?;
    assert_eq!(service.approve(id, "owner", None).await?, vec![edge]);
    let decided = service.get_request(id).await?;
    assert_eq!((decided.status, decided.edge_id), (RequestStatus::Approved, Some(edge)));
    Ok(())
}

/// A migrated edge is sufficient; only an actual tracked revoke may create a
/// delivery token. Two service instances must agree on ownership and completion.
pub(super) async fn verify_auth_revoke_tokens(db: Arc<dyn DbPlugin>, flavor: DbSqlFlavor, env: &str) -> Result<()> {
    let human = "human_sync";
    let bot = "sync:target";
    seed_bot(db.as_ref(), env, bot, "sync-owner").await?;
    let profile = DbPermissionProfileStore::new(db.clone(), flavor).ensure_default_profile(bot, env).await?;
    let first = DbEdgeGrantStore::new(db.clone(), flavor);
    let restarted = DbEdgeGrantStore::new(db, flavor);
    let id = first.insert_grant(grant(env, human, bot, profile)).await?;
    assert!(first.claim_friend_auth_revoke(human, bot, env).await?.is_none());
    assert_eq!(first.revoke_friend_relation_with_auth_sync(human, bot, env).await?, vec![id]);
    let a = first.claim_friend_auth_revoke(human, bot, env).await?.context("first revoke delivery")?;
    assert_eq!(a.edge_id, id);
    assert!(restarted.claim_friend_auth_revoke(human, bot, env).await?.is_none());
    first.finish_friend_auth_revoke(&a, env, false).await?;
    let b = restarted.claim_friend_auth_revoke(human, bot, env).await?.context("retry after failure")?;
    assert_eq!(a.request_id, b.request_id);
    assert_ne!(a.claim_id, b.claim_id);
    first.finish_friend_auth_revoke(&a, env, true).await?; // stale acknowledgement
    restarted.finish_friend_auth_revoke(&b, env, false).await?;
    let c = first.claim_friend_auth_revoke(human, bot, env).await?.context("stale claim must not acknowledge a newer attempt")?;
    first.finish_friend_auth_revoke(&c, env, true).await?;
    assert!(restarted.revoke_friend_relation_with_auth_sync(human, bot, env).await?.is_empty());
    assert!(restarted.claim_friend_auth_revoke(human, bot, env).await?.is_none());
    Ok(())
}

/// Call the claim directly, as if two services had both passed the preflight.
/// Even when the second transaction starts after the first commits, it must
/// return the original ID; opposite-direction creates take the same locks.
pub(super) async fn verify_concurrent_creation(db: Arc<dyn DbPlugin>, flavor: DbSqlFlavor, env: &str) -> Result<()> {
    use bcs_domain::edge_permission::RequestKind;
    use bcs_service_api::port::repo::ConnectCreationOutcome;
    let a = "create-race-a";
    let b = "create-race-b";
    seed_bot(db.as_ref(), env, a, "owner-a").await?;
    seed_bot(db.as_ref(), env, b, "owner-b").await?;
    let store = DbPermissionRequestStore::new(db.clone(), flavor);
    let pending = |id: &str, from: &str, to: &str, author: &str| PermissionRequest {
        request_id: id.into(),
        edge_id: None,
        env: env.into(),
        from_id: from.into(),
        to_id: to.into(),
        request_kind: RequestKind::Connect,
        requested_ref_id: None,
        requested_rules: None,
        message: None,
        status: RequestStatus::Pending,
        decision_reason: None,
        created_by: author.into(),
        decided_by: None,
        decided_at: None,
        created_at: 0,
        updated_at: 0,
    };
    let (first, second) = tokio::join!(
        store.create_connect_requests(
            vec![pending("race-f1", a, b, a), pending("race-r1", b, a, a)],
            vec![]
        ),
        store.create_connect_requests(
            vec![pending("race-f2", b, a, b), pending("race-r2", a, b, b)],
            vec![]
        ),
    );
    match (first?, second?) {
        (ConnectCreationOutcome::Created(_), ConnectCreationOutcome::ExistingPending(id)) => {
            assert_eq!(id, "race-f1")
        }
        (ConnectCreationOutcome::ExistingPending(id), ConnectCreationOutcome::Created(_)) => {
            assert_eq!(id, "race-f2")
        }
        other => anyhow::bail!("expected a single pending creation, got {other:?}"),
    }
    let rows = db
        .query(DbStatement::with_params(
            "SELECT request_id FROM permission_requests WHERE env=? AND from_id IN (?,?)",
            vec![env.into(), a.into(), b.into()],
        ))
        .await?;
    assert_eq!(rows.len(), 2);
    Ok(())
}

/// Exercise the production Bot Store page AND count join under the retained
/// edge/profile collations, not the separate candidate JSON friend-set query.
pub(super) async fn verify_discovery_join(db: Arc<dyn DbPlugin>, flavor: DbSqlFlavor) -> Result<()> {
    use bcs_service_api::BotRepoPort;
    let env = bcs_config::resolve_env_str();
    let marker = "phase4-discovery";
    let actor = "discovery-reader";
    let exact = "phase4-discovery-Peer";
    let case = "phase4-discovery-PEER";
    let padded = "phase4-discovery-Peer ";
    for bot in [exact, case, padded] {
        seed_bot(db.as_ref(), &env, bot, "discovery-owner").await?;
    }
    let profile = DbPermissionProfileStore::new(db.clone(), flavor).ensure_default_profile(exact, &env).await?;
    let grants = DbEdgeGrantStore::new(db.clone(), flavor);
    grants.insert_grant(grant(&env, actor, exact, profile)).await?;
    let repo = bcs_bot_store::PersistentBotRepo::with_sql_flavor(db, flavor);
    let (all, total) = repo.list_bots_by_name_and_cooperatable_with(marker, actor, false, 0, 10).await?;
    assert_eq!((all.len(), total), (3, 3));
    for (bot, is_friend) in all {
        assert!(is_friend == (bot.bot_uuid == exact), "only the exact peer may be marked as a friend");
    }
    for offset in [0, 1] {
        let (page, total) = repo.list_bots_by_name_and_cooperatable_with(marker, actor, true, offset, 1).await?;
        assert_eq!(total, 1);
        if offset == 0 {
            assert_eq!(page.len(), 1);
            assert!(page[0].0.bot_uuid == exact, "page must contain the exact peer");
            assert!(page[0].1);
        } else {
            assert!(page.is_empty());
        }
    }
    Ok(())
}
