//! Provider-admin -> real application/core/SQLite backfill contract.
#[path = "support/agentcard_backfill.rs"]
mod support;

use bcs_db_api::{DbPlugin, DbStatement};
use bcs_service_api::ProviderRepoPort;
use bcs_service_api::application::v1::a2a::A2aService;
use bcs_service_api::application::a2a_bot::BackfillAgentCardsCommand;
use serde_json::Value;
use support::{TOKEN, fixture};

fn command(ids: &[&str], token: &str) -> BackfillAgentCardsCommand {
    BackfillAgentCardsCommand {
        provider_id: "provider-a".into(),
        provider_admin_token: token.into(),
        bot_ids: ids.iter().map(|id| (*id).into()).collect(),
    }
}

#[tokio::test]
async fn historical_shapes_empty_description_and_corrupt_old_card_are_overwritten_card_only() {
    let f = fixture().await;
    let object = r#"{ "summary": "中文简介", "untouched": [1,2] }"#;
    let wrapped = serde_json::to_string(object).unwrap();
    f.seed("legacy-object", "provider-a", Some(object)).await;
    f.seed("legacy-encoded", "provider-a", Some(&wrapped)).await;
    f.seed("legacy-empty", "provider-a", Some(r#"{"summary":null}"#))
        .await;
    f.chain
        .db
        .execute(DbStatement::new(
            "UPDATE bcs_bots SET agent_card='{broken', agent_card_url='https://example.org/old', \
         catalog_labels='{\"owner\":[\"existing\"]}', visibility='private', status='hidden' \
         WHERE bot_uuid='legacy-object'",
        ))
        .await
        .unwrap();
    let protected_fields = [
        "name",
        "bot_info",
        "catalog_labels",
        "agent_card_url",
        "provider_id",
        "provider_bot_ref",
        "connection_mode",
        "visibility",
        "status",
        "user_visibility",
        "agent_code",
        "webhook_url",
        "session_token",
    ];
    let mut before = Vec::new();
    for field in protected_fields {
        before.push((field, f.field("legacy-object", field).await));
    }
    let result = f
        .api()
        .backfill(command(
            &["legacy-object", "legacy-encoded", "legacy-empty"],
            TOKEN,
        ))
        .await
        .unwrap();
    assert_eq!(
        (result.total, result.succeeded, result.failed),
        (3, 3, 0),
        "{result:?}"
    );
    assert!(result.items.iter().all(|item| item.success));
    for (id, description) in [
        ("legacy-object", "中文简介"),
        ("legacy-encoded", "中文简介"),
        ("legacy-empty", ""),
    ] {
        let raw = f.field(id, "agent_card").await.expect("committed Card");
        let card: Value = serde_json::from_str(&raw).unwrap();
        assert_eq!(card["description"], description);
        assert_eq!(card["supportedInterfaces"][0]["url"], format!("https://runtime.example.test/a2a/agents/{}", id.replace(':', "%3A")));
        assert!(card["supportedInterfaces"][0].get("tenant").is_none());
        assert_eq!(card["supportedInterfaces"][1]["tenant"], id);
        assert_eq!(card["supportedInterfaces"][0]["protocolBinding"], "JSONRPC");
        assert_eq!(card["version"], "1.0.0");
        assert_eq!(f.revision(id).await, 1);
    }
    for (field, original) in &before {
        assert_eq!(
            &f.field("legacy-object", field).await,
            original,
            "unexpected rewrite: {field}"
        );
    }
    let repeat = f
        .api()
        .backfill(command(&["legacy-object"], TOKEN))
        .await
        .unwrap();
    assert_eq!(repeat.succeeded, 1);
    assert_eq!(
        f.revision("legacy-object").await,
        2,
        "identical contents still write"
    );
    for (field, original) in &before {
        assert_eq!(
            &f.field("legacy-object", field).await,
            original,
            "repeat rewrote: {field}"
        );
    }
}

#[tokio::test]
async fn invalid_profiles_foreign_environment_and_deleted_bots_fail_individually_without_writes() {
    let f = fixture().await;
    f.seed("good", "provider-a", Some(r#"{"summary":"ok"}"#))
        .await;
    f.seed("broken", "provider-a", Some("not json")).await;
    f.seed("foreign", "provider-b", Some("{}")).await;
    f.seed("deleted", "provider-a", Some("{}")).await;
    f.chain
        .db
        .execute(DbStatement::new(
            "UPDATE bcs_bots SET is_deleted=1 WHERE bot_uuid='deleted'",
        ))
        .await
        .unwrap();
    let result = f
        .api()
        .backfill(command(
            &["broken", "foreign", "missing", "good", "deleted"],
            TOKEN,
        ))
        .await
        .unwrap();
    assert_eq!(
        (result.total, result.succeeded, result.failed),
        (5, 1, 4),
        "{result:?}"
    );
    assert_eq!(
        result
            .items
            .iter()
            .map(|i| i.bot_id.as_str())
            .collect::<Vec<_>>(),
        ["broken", "foreign", "missing", "good", "deleted"]
    );
    assert_eq!(result.items[0].code.as_deref(), Some("INVALID_BOT_INFO"));
    for index in [1, 2, 4] {
        assert_eq!(
            result.items[index].code.as_deref(),
            Some("BOT_NOT_ACCESSIBLE")
        );
    }
    assert!(result.items[3].success);
    for id in ["broken", "foreign", "deleted"] {
        assert_eq!(f.field(id, "agent_card").await, None);
    }
    assert!(f.field("good", "agent_card").await.is_some());
    // A correct id from a different service environment is never accessible.
    f.chain
        .db
        .execute(DbStatement::with_params(
            "UPDATE bcs_bots SET env='other-environment' WHERE bot_uuid=?",
            vec!["good".into()],
        ))
        .await
        .unwrap();
    let out = f.api().backfill(command(&["good"], TOKEN)).await.unwrap();
    assert_eq!(out.items[0].code.as_deref(), Some("BOT_NOT_ACCESSIBLE"));
}

#[tokio::test]
async fn batch_validation_and_admin_token_precede_any_sql_writes() {
    let f = fixture().await;
    f.seed("eligible", "provider-a", Some("{}")).await;
    for ids in [vec![], vec![""], vec![" eligible"], vec!["eligible"; 1001]] {
        assert!(
            f.api()
                .backfill(BackfillAgentCardsCommand {
                    provider_id: "provider-a".into(),
                    provider_admin_token: TOKEN.into(),
                    bot_ids: ids.into_iter().map(str::to_owned).collect()
                })
                .await
                .is_err()
        );
    }
    for token in ["invalid", "runtime-only-test"] {
        assert!(
            f.api()
                .backfill(command(&["eligible"], token))
                .await
                .is_err()
        );
    }
    assert_eq!(f.field("eligible", "agent_card").await, None);
    let disabled = f
        .chain
        .provider_repo
        .update_provider_disabled("provider-a", true, 0)
        .await
        .unwrap()
        .unwrap();
    assert!(disabled.disabled);
    assert!(
        f.api()
            .backfill(command(&["eligible"], TOKEN))
            .await
            .is_err()
    );
    assert_eq!(f.field("eligible", "agent_card").await, None);
}

#[tokio::test]
async fn path_provider_must_match_admin_token_before_loading_any_bot() {
    use std::sync::atomic::Ordering::SeqCst;
    let (f, counter) = support::fixture_with_counter(true).await;
    let counter = counter.unwrap();
    f.seed("eligible", "provider-a", Some("{}")).await;
    for provider_id in ["provider-b", "", " provider-a"] {
        let mut request = command(&["eligible"], TOKEN);
        request.provider_id = provider_id.into();
        assert!(f.api().backfill(request).await.is_err());
    }
    assert_eq!(counter.reads.load(SeqCst), 0, "mismatched scope must not load Bot snapshots");
    assert_eq!(counter.writes.load(SeqCst), 0);
    assert_eq!(counter.transactions.load(SeqCst), 0);
    assert_eq!(f.revision("eligible").await, 0);
    assert_eq!(f.field("eligible", "agent_card").await, None);
    assert_eq!(f.api().backfill(command(&["eligible"], TOKEN)).await.unwrap().succeeded, 1);
}

#[tokio::test(start_paused = true)]
async fn app_backfill_is_serial_and_sleeps_after_every_tenth_attempt_including_failures() {
    use bcs_service_api::application::a2a_bot::A2aBotManagementService;
    use std::sync::atomic::Ordering::SeqCst;
    use std::time::Duration;
    for (count, pauses) in [(9, 0), (10, 1), (11, 1), (1000, 100)] {
        let (service, core) = support::timed_fixture().await;
        let ids: Vec<String> = (0..count)
            .map(|i| {
                if i % 3 == 0 {
                    format!("fail-{i}")
                } else {
                    format!("ok-{i}")
                }
            })
            .collect();
        let start = tokio::time::Instant::now();
        let result = service
            .backfill_agent_cards(BackfillAgentCardsCommand {
                provider_id: "provider-a".into(),
                provider_admin_token: TOKEN.into(),
                bot_ids: ids.clone(),
            })
            .await
            .unwrap();
        assert_eq!(
            tokio::time::Instant::now().duration_since(start),
            Duration::from_millis(pauses * 500),
            "count={count}"
        );
        assert_eq!(result.total, count);
        assert_eq!(
            result
                .items
                .iter()
                .map(|item| item.bot_id.clone())
                .collect::<Vec<_>>(),
            ids
        );
        assert_eq!(result.failed, (0..count).filter(|i| i % 3 == 0).count());
        assert_eq!(result.succeeded + result.failed, count);
        assert_eq!(
            core.peak.load(SeqCst),
            1,
            "no overlapping per-item Core calls"
        );
        assert_eq!(core.visited.lock().unwrap().len(), count);
    }
}

#[tokio::test(start_paused = true)]
async fn max_batch_real_sqlite_card_store_counts_success_and_failure_without_retries() {
    use std::sync::atomic::Ordering::SeqCst;
    use std::time::Duration;

    // Instantiate the shared real SQLite/Provider contract harness in this
    // conformance entrypoint, then instrument only its Card-store DB port.
    let chain = bcs_test_support::contract::bot_registration_chain::registration_chain().await;
    let (f, counter) = support::fixture_with_counter_from_chain(chain, true).await;
    let counter = counter.unwrap();
    let mut ids = Vec::with_capacity(1000);
    for i in 0..1000 {
        let id = format!("batch-{i}");
        f.seed(&id, "provider-a", Some("{}")).await;
        ids.push(id);
    }
    let begin = tokio::time::Instant::now();
    let success = f
        .api()
        .backfill(BackfillAgentCardsCommand {
            provider_id: "provider-a".into(),
            provider_admin_token: TOKEN.into(),
            bot_ids: ids.clone(),
        })
        .await
        .unwrap();
    assert_eq!(
        (success.total, success.succeeded, success.failed),
        (1000, 1000, 0)
    );
    assert_eq!(
        success
            .items
            .iter()
            .map(|item| &item.bot_id)
            .collect::<Vec<_>>(),
        ids.iter().collect::<Vec<_>>()
    );
    assert_eq!(
        tokio::time::Instant::now().duration_since(begin),
        Duration::from_secs(50)
    );
    assert_eq!(
        counter.reads.load(SeqCst),
        1000,
        "one indexed source lookup per successful Bot"
    );
    assert_eq!(
        counter.writes.load(SeqCst),
        1000,
        "one guarded Card update per successful Bot"
    );
    assert_eq!(
        counter.transactions.load(SeqCst),
        0,
        "no bulk transactions or retries"
    );
    assert_eq!(counter.peak.load(SeqCst), 1, "SQL calls remain serial");
    assert_eq!(f.revision(&ids[0]).await, 1);
    assert_eq!(f.revision(&ids[999]).await, 1);

    let missing: Vec<String> = (0..1000).map(|i| format!("absent-{i}")).collect();
    let begin = tokio::time::Instant::now();
    let failed = f
        .api()
        .backfill(BackfillAgentCardsCommand {
            provider_id: "provider-a".into(),
            provider_admin_token: TOKEN.into(),
            bot_ids: missing.clone(),
        })
        .await
        .unwrap();
    assert_eq!(
        (failed.total, failed.succeeded, failed.failed),
        (1000, 0, 1000)
    );
    assert_eq!(
        failed
            .items
            .iter()
            .map(|item| &item.bot_id)
            .collect::<Vec<_>>(),
        missing.iter().collect::<Vec<_>>()
    );
    assert!(
        failed
            .items
            .iter()
            .all(|item| item.code.as_deref() == Some("BOT_NOT_ACCESSIBLE"))
    );
    assert_eq!(
        tokio::time::Instant::now().duration_since(begin),
        Duration::from_secs(50)
    );
    assert_eq!(
        counter.reads.load(SeqCst),
        2000,
        "failed lookup is attempted once only"
    );
    assert_eq!(
        counter.writes.load(SeqCst),
        1000,
        "missing Bot must not write"
    );
    assert_eq!(counter.transactions.load(SeqCst), 0);
    assert_eq!(counter.peak.load(SeqCst), 1);
    let statements = counter.statements.lock().unwrap();
    assert_eq!(statements.len(), 3000);
    assert!(
        statements
            .iter()
            .take(2000)
            .step_by(2)
            .all(|sql| sql.contains("b.bot_uuid=?") && sql.contains("LIMIT 1"))
    );
    assert!(
        statements
            .iter()
            .take(2000)
            .skip(1)
            .step_by(2)
            .all(|sql| sql.starts_with("UPDATE bcs_bots SET agent_card="))
    );
    assert!(
        statements
            .iter()
            .skip(2000)
            .all(|sql| sql.contains("b.bot_uuid=?") && sql.contains("LIMIT 1"))
    );
}

#[tokio::test]
async fn plugin_affiliation_without_gateway_binding_is_backfillable() {
    let f = fixture().await;
    f.seed_plugin_without_gateway_binding("plugin-history", r#"{"summary":"plugin description"}"#)
        .await;
    let result = f
        .api()
        .backfill(command(&["plugin-history"], TOKEN))
        .await
        .unwrap();
    assert_eq!(
        (result.total, result.succeeded, result.failed),
        (1, 1, 0),
        "{result:?}"
    );
    let raw = f.field("plugin-history", "agent_card").await.unwrap();
    let card: Value = serde_json::from_str(&raw).unwrap();
    assert_eq!(card["description"], "plugin description");
    assert_eq!(card["supportedInterfaces"][1]["tenant"], "plugin-history");
    assert_eq!(f.revision("plugin-history").await, 1);
    let bindings = f
        .chain
        .db
        .query(DbStatement::with_params(
            "SELECT bot_uuid FROM bcs_provider_bot_bindings WHERE bot_uuid=?",
            vec!["plugin-history".into()],
        ))
        .await
        .unwrap();
    assert!(
        bindings.is_empty(),
        "backfill must not manufacture gateway binding"
    );
}

#[tokio::test]
async fn same_batch_duplicate_commits_twice_and_notifies_fuse_after_each_commit() {
    use bcs_service_api::lifecycle::ServiceLifecycle;
    use bcs_test_support::contract::a2a_catalog_stack::fuse_card_sync_worker;
    use std::time::Duration;

    let f = fixture().await;
    f.seed("duplicate", "provider-a", Some(r#"{"summary":"identical"}"#)).await;
    let (api, observed) = support::observed_api(&f, None);
    let (addr, mut published, server) = support::fuse_probe().await;
    let worker = fuse_card_sync_worker(&f.chain, f.stack.queue.clone(), f.stack.cards.clone(), addr);
    worker.initialize().await.unwrap();
    // Network PUTs may coalesce; each successful DB commit must still notify
    // the catalog-change port, including a duplicate within one request.
    let result = api.backfill(command(&["duplicate", "absent", "duplicate"], TOKEN)).await.unwrap();
    assert_eq!((result.total, result.succeeded, result.failed), (3, 2, 1));
    assert_eq!(result.items.iter().map(|item| item.bot_id.as_str()).collect::<Vec<_>>(),
        ["duplicate", "absent", "duplicate"]);
    assert!(result.items[0].success && !result.items[1].success && result.items[2].success);
    assert_eq!(f.revision("duplicate").await, 2);
    assert_eq!(observed.events(), ["duplicate", "duplicate"]);
    let first_or_latest = tokio::time::timeout(Duration::from_secs(2), published.recv()).await.unwrap().unwrap();
    assert_eq!(first_or_latest["card"]["description"], "identical");
    assert_eq!(first_or_latest["card"]["supportedInterfaces"][1]["tenant"], "duplicate");
    worker.shutdown().await.unwrap();
    server.abort();
}

#[tokio::test]
async fn failed_write_and_sql_statement_abort_do_not_notify_but_later_item_commits_and_notifies() {
    use bcs_service_api::lifecycle::ServiceLifecycle;
    use bcs_test_support::contract::a2a_catalog_stack::fuse_card_sync_worker;
    use std::{sync::atomic::Ordering::SeqCst, time::Duration};

    let (f, counter) = support::fixture_with_counter(true).await;
    let counter = counter.unwrap();
    for id in ["injected-write", "sqlite-abort", "after-failure"] {
        f.seed(id, "provider-a", Some("{}")).await;
    }
    // A real SQLite AFTER UPDATE trigger aborts the SQL statement. This
    // does not simulate a separate transaction COMMIT failure.
    f.chain.db.execute(DbStatement::new(
        "CREATE TRIGGER abort_card_statement AFTER UPDATE OF agent_card ON bcs_bots \
         WHEN NEW.bot_uuid='sqlite-abort' BEGIN SELECT RAISE(ABORT, 'injected SQLite statement abort'); END"
    )).await.unwrap();
    counter.fail_write_at.store(1, SeqCst);
    let (api, observed) = support::observed_api(&f, Some(counter.clone()));
    let (addr, mut published, server) = support::fuse_probe().await;
    let worker = fuse_card_sync_worker(&f.chain, f.stack.queue.clone(), f.stack.cards.clone(), addr);
    worker.initialize().await.unwrap();
    let result = api.backfill(command(&["injected-write", "sqlite-abort", "after-failure"], TOKEN)).await.unwrap();
    assert_eq!((result.total, result.succeeded, result.failed), (3, 1, 2));
    assert_eq!(result.items.iter().map(|item| (item.bot_id.as_str(), item.code.as_deref())).collect::<Vec<_>>(),
        [("injected-write", Some("STORAGE_ERROR")), ("sqlite-abort", Some("STORAGE_ERROR")), ("after-failure", None)]);
    assert_eq!(counter.writes.load(SeqCst), 3, "failure must not retry or stop later items");
    assert_eq!(observed.events(), ["after-failure"], "aborted statements cannot notify");
    for id in ["injected-write", "sqlite-abort"] {
        assert_eq!(f.field(id, "agent_card").await, None);
        assert_eq!(f.revision(id).await, 0);
    }
    assert_eq!(f.revision("after-failure").await, 1);
    let only = tokio::time::timeout(Duration::from_secs(2), published.recv()).await.unwrap().unwrap();
    assert_eq!(only["card"]["supportedInterfaces"][1]["tenant"], "after-failure");
    assert!(tokio::time::timeout(Duration::from_millis(100), published.recv()).await.is_err(), "failed writes must not notify Fuse");
    worker.shutdown().await.unwrap();
    server.abort();
}

#[tokio::test]
async fn cancel_during_throttle_preserves_committed_prefix_and_retry_rewrites_it() {
    use std::sync::atomic::Ordering::SeqCst;
    let (f, counter) = support::fixture_with_counter(true).await;
    let counter = counter.unwrap();
    let ids: Vec<String> = (0..11).map(|i| format!("cancel-{i}")).collect();
    for id in &ids { f.seed(id, "provider-a", Some("{}")).await; }
    let (api, observed) = support::observed_api(&f, Some(counter.clone()));
    let request_ids = ids.clone();
    let (start, ready) = tokio::sync::oneshot::channel::<()>();
    let task = tokio::spawn(async move {
        ready.await.unwrap();
        api.backfill(BackfillAgentCardsCommand { provider_id: "provider-a".into(), provider_admin_token: TOKEN.into(), bot_ids: request_ids }).await
    });
    // Abort synchronously at the tenth post-commit notification. The next
    // await is the existing 500ms throttle; there is no wall-clock race.
    observed.abort_on(10, task.abort_handle());
    start.send(()).unwrap();
    assert!(task.await.unwrap_err().is_cancelled());
    assert_eq!(observed.events(), ids[..10]);
    assert_eq!(counter.writes.load(SeqCst), 10, "item eleven was not attempted");
    for id in &ids[..10] {
        assert_eq!(f.revision(id).await, 1);
        assert!(f.field(id, "agent_card").await.is_some());
    }
    assert_eq!(f.revision(&ids[10]).await, 0);
    assert_eq!(f.field(&ids[10], "agent_card").await, None);
    let (retry_api, retry_observed) = support::observed_api(&f, Some(counter.clone()));
    let retry = retry_api.backfill(BackfillAgentCardsCommand { provider_id: "provider-a".into(), provider_admin_token: TOKEN.into(), bot_ids: ids.clone() }).await.unwrap();
    assert_eq!((retry.total, retry.succeeded, retry.failed), (11, 11, 0));
    assert_eq!(retry_observed.events(), ids);
    for id in &ids[..10] { assert_eq!(f.revision(id).await, 2); }
    assert_eq!(f.revision(&ids[10]).await, 1);
    assert_eq!(counter.writes.load(SeqCst), 21);
}

#[tokio::test]
async fn binding_only_legacy_bots_obey_authenticated_provider_and_preserve_raw_metadata() {
    let f = fixture().await;
    for (id,provider) in [("binding-null","provider-a"),("binding-empty","provider-a"),
        ("binding-foreign","provider-b"),("binding-disabled","provider-a"),
        ("binding-conflict","provider-a"),("binding-absent","provider-a")] {
        f.seed(id,provider,Some(r#"{"summary":"legacy","keep":[1]}"#)).await;
    }
    f.chain.db.execute(DbStatement::new(
        "UPDATE bcs_bots SET provider_id=NULL,provider_bot_ref=NULL,connection_mode=NULL WHERE bot_uuid LIKE 'binding-%'"
    )).await.unwrap();
    f.chain.db.execute(DbStatement::new(
        "UPDATE bcs_bots SET provider_id='',provider_bot_ref='',connection_mode='' WHERE bot_uuid='binding-empty'"
    )).await.unwrap();
    f.chain.db.execute(DbStatement::new(
        "UPDATE bcs_provider_bot_bindings SET disabled=1 WHERE bot_uuid='binding-disabled'"
    )).await.unwrap();
    f.chain.db.execute(DbStatement::new(
        "UPDATE bcs_bots SET provider_id='provider-b',provider_bot_ref='binding-conflict',connection_mode='gateway' WHERE bot_uuid='binding-conflict'"
    )).await.unwrap();
    f.chain.db.execute(DbStatement::new(
        "DELETE FROM bcs_provider_bot_bindings WHERE bot_uuid='binding-absent'"
    )).await.unwrap();
    let result = f.api().backfill(command(&["binding-null","binding-empty","binding-foreign",
        "binding-disabled","binding-conflict","binding-absent"],TOKEN)).await.unwrap();
    assert_eq!((result.total,result.succeeded,result.failed),(6,2,4));
    for item in &result.items[2..] {
        assert_eq!(item.code.as_deref(),Some("BOT_NOT_ACCESSIBLE"));
        assert_eq!(f.revision(&item.bot_id).await,0);
        assert_eq!(f.field(&item.bot_id,"agent_card").await,None);
    }
    for (id,raw) in [("binding-null",None),("binding-empty",Some(""))] {
        assert_eq!(f.revision(id).await,1);
        for field in ["provider_id","provider_bot_ref","connection_mode"] {
            assert_eq!(f.field(id,field).await.as_deref(),raw,"{id}: {field}");
        }
        assert_eq!(f.field(id,"bot_info").await.as_deref(),Some(r#"{"summary":"legacy","keep":[1]}"#));
        let card: Value = serde_json::from_str(&f.field(id,"agent_card").await.unwrap()).unwrap();
        assert_eq!(card["description"],"legacy");
        assert_eq!(card["supportedInterfaces"][1]["tenant"],id);
    }
}
