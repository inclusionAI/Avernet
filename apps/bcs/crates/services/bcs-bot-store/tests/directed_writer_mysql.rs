//! Real MySQL cross-writer regression, using the complete production migrations.
//! The barrier aligns transaction entry, not individual InnoDB lock acquisition;
//! directed's unit-plan assertion separately pins the exact lock ordering.
#![allow(clippy::unwrap_used, clippy::expect_used)]

use std::sync::{Arc, atomic::{AtomicUsize, Ordering}};
use std::time::Duration;
use async_trait::async_trait;
use bcs_bot_store::DbProviderStore;
use bcs_db_api::{DbError, DbExecuteResult, DbHealth, DbPlugin, DbResult, DbRow,
    DbSqlFlavor, DbStatement, DbTransactionOptions, DbTransactionStep,
    DbTransactionStepResult};
use bcs_edge_permission_store::DbDirectedEdgeStore;
use bcs_service_api::{BotCapabilities, ProviderBotBindingRepoPort, ProviderRetire,
    ProviderRetireBranch, ServiceError};
use bcs_service_api::bot_provider::{BotConnectionMode, BotProviderRecord};
use bcs_service_api::port::repo::{bot_provider::BotProviderRepoPort,
    directed_edge::DirectedEdgeRepoPort};
use bcs_service_api::types::{AuthorityActor, AuthorityMutation, OwnershipInitialization};
use bcs_service_api::types::directed_edge::*;
use tokio::sync::Barrier;

#[path = "../../../test-support/authority_mysql_chain.rs"]
mod mysql_chain;

/// Delegates every SQL/transaction unchanged to MySQL, including deadlines.
/// Observe backend errors before a store's retries can hide a deadlock victim.
struct ConcurrentWriters {
    inner: Arc<dyn DbPlugin>,
    entrants: AtomicUsize,
    ready: Barrier,
    backend_failures: AtomicUsize,
}

impl ConcurrentWriters {
    async fn enter(&self, steps: &[DbTransactionStep]) {
        let mutation = matches!(steps.first(), Some(DbTransactionStep::Query(s))
            if s.sql().contains("FOR UPDATE"));
        if mutation && self.entrants.fetch_add(1, Ordering::SeqCst) < 2 {
            self.ready.wait().await;
        }
    }

    fn observe(&self, result: &DbResult<Vec<DbTransactionStepResult>>) {
        if matches!(result, Err(DbError::Backend(_) | DbError::Timeout)) {
            self.backend_failures.fetch_add(1, Ordering::SeqCst);
        }
    }
}

#[async_trait]
impl DbPlugin for ConcurrentWriters {
    async fn query(&self, s: DbStatement) -> DbResult<Vec<DbRow>> { self.inner.query(s).await }
    async fn execute(&self, s: DbStatement) -> DbResult<DbExecuteResult> { self.inner.execute(s).await }
    async fn health_check(&self) -> DbResult<DbHealth> { self.inner.health_check().await }
    async fn transaction(&self, steps: Vec<DbTransactionStep>) -> DbResult<Vec<DbTransactionStepResult>> {
        self.enter(&steps).await;
        let result = self.inner.transaction(steps).await;
        self.observe(&result);
        result
    }
    async fn transaction_with_options(&self, steps: Vec<DbTransactionStep>, options: DbTransactionOptions)
        -> DbResult<Vec<DbTransactionStepResult>> {
        self.enter(&steps).await;
        let result = self.inner.transaction_with_options(steps, options).await;
        self.observe(&result);
        result
    }
}

fn command(from: &str, to: &str) -> DirectedEdgeCommand {
    DirectedEdgeCommand { from_bot_id: from.into(), to_bot_id: to.into(), provider_id: "P".into() }
}

async fn register(store: &DbProviderStore, id: &str, gateway: bool) {
    store.create_provider_bot_with_ownership(
        BotProviderRecord {
            bot_uuid: id.into(), provider_id: "P".into(), provider_bot_ref: id.into(),
            connection_mode: if gateway { BotConnectionMode::Gateway } else { BotConnectionMode::Plugin },
            webhook_url: gateway.then(|| "https://example.org/before".into()),
            is_deleted: false,
        },
        BotCapabilities { name: Some(id.into()), ..Default::default() },
        "11111111", &format!("test-runtime-{id}"),
        OwnershipInitialization {
            owner_user_id: "11111111".into(), initial_manager_user_ids: vec![],
            mutation: AuthorityMutation {
                mutation_id: format!("register-{id}"),
                actor: AuthorityActor::Human { user_id: "11111111".into() },
            },
        },
    ).await.expect("register using the real Provider ownership composite");
}

async fn scenario(db: Arc<dyn DbPlugin>, env: &str, index: usize, reverse: bool,
    affected_b: bool, action: DirectedEdgeAction, both_gateway: bool, retire: bool) {
    let a = format!("directed-{index:02}-A");
    let b = format!("directed-{index:02}-B");
    let affected = if affected_b { &b } else { &a };
    let setup = DbProviderStore::mysql(db.clone());
    register(&setup, &a, both_gateway || !affected_b).await;
    register(&setup, &b, both_gateway || affected_b).await;
    let read = DbDirectedEdgeStore::new(db.clone(), DbSqlFlavor::Mysql, env.into());
    let (forward, backward) = if reverse { (command(&b, &a), command(&a, &b)) }
        else { (command(&a, &b), command(&b, &a)) };
    // An unrelated reverse edge must survive both writers.
    read.execute(&backward, DirectedEdgeAction::Grant).await.unwrap();
    if action == DirectedEdgeAction::Revoke {
        read.execute(&forward, DirectedEdgeAction::Grant).await.unwrap();
    }
    let racing = Arc::new(ConcurrentWriters {
        inner: db.clone(), entrants: AtomicUsize::new(0), ready: Barrier::new(2),
        backend_failures: AtomicUsize::new(0),
    });
    let directed = DbDirectedEdgeStore::new(racing.clone(), DbSqlFlavor::Mysql, env.into());
    let provider = DbProviderStore::mysql(racing.clone());
    let mutation_id = format!("retire-{index}");
    let (edge, ()) = tokio::time::timeout(Duration::from_secs(15), async {
        tokio::join!(directed.execute(&forward, action), async {
            if retire {
                let result = provider.retire_with_authority(ProviderRetire {
                    provider_id: "P".into(), bot_id: affected.clone(), provider_bot_ref: affected.clone(),
                    mutation: AuthorityMutation {
                        mutation_id: mutation_id.clone(),
                        actor: AuthorityActor::Provider { provider_id: "P".into() },
                    },
                    expected_branch: ProviderRetireBranch::Metadata,
                }).await.expect("retirement must commit");
                assert!(result.changed);
            } else {
                provider.update_provider_webhook("P", affected,
                    Some("https://example.org/after".into()), 1000).await.expect("webhook must commit");
            }
        })
    }).await.expect("both real MySQL writers must finish without a lock timeout");
    assert!(racing.entrants.load(Ordering::SeqCst) >= 2, "both mutations reached the barrier");
    assert_eq!(racing.backend_failures.load(Ordering::SeqCst), 0,
        "scenario {index}: backend/deadline failures must not be hidden by retries");
    let expected = if retire && action == DirectedEdgeAction::Grant {
        match edge {
            Ok(result) => { assert_eq!(result.state, DirectedEdgeState::Approved); DirectedEdgeState::Approved }
            Err(ServiceError::Forbidden(_)) => DirectedEdgeState::Absent,
            other => panic!("scenario {index}: only success or lifecycle rejection is legal: {other:?}"),
        }
    } else {
        let result = edge.expect("directed writer must succeed");
        let state = if action == DirectedEdgeAction::Grant { DirectedEdgeState::Approved }
            else { DirectedEdgeState::Revoked };
        assert_eq!(result.state, state);
        state
    };
    assert_eq!(read.execute(&forward, DirectedEdgeAction::Get).await.unwrap().state, expected);
    assert_eq!(read.execute(&backward, DirectedEdgeAction::Get).await.unwrap().state, DirectedEdgeState::Approved);
    let record = setup.get_provider_bot(affected).await.unwrap().unwrap();
    // Use an uncached store for post-commit projection verification.
    let binding = DbProviderStore::mysql(db.clone()).get_binding_by_bot_uuid(affected).await.unwrap().unwrap();
    assert_eq!(record.is_deleted, retire);
    assert_eq!(binding.disabled, retire);
    assert_eq!(record.webhook_url, binding.webhook_url);
    if retire {
        let rows = db.query(DbStatement::with_params(
            "SELECT COUNT(*) AS n FROM bot_authority_changes WHERE env = ? AND bot_id = ? AND action = 'retire' AND mutation_id = ?",
            vec![env.into(), affected.clone().into(), mutation_id.into()],
        )).await.unwrap();
        assert_eq!(rows[0].get_i64("n").unwrap(), Some(1));
    } else {
        assert_eq!(record.webhook_url.as_deref(), Some("https://example.org/after"));
    }
}

#[tokio::test]
#[ignore = "requires isolated EMPTY BCS_TEST_MYSQL_URL; applies full migration chain"]
async fn mysql_directed_webhook_and_retirement_lock_order() {
    let fixture = mysql_chain::MysqlConformanceDb::open_empty().await;
    fixture.apply_full_migration_chain().await;
    let env = bcs_config::resolve_env_str();
    let mut count = 0;
    for reverse in [false, true] {
        for affected_b in [false, true] {
            for action in [DirectedEdgeAction::Grant, DirectedEdgeAction::Revoke] {
                for both_gateway in [false, true] {
                    for retire in [false, true] {
                        scenario(fixture.plugin.clone(), &env, count, reverse,
                            affected_b, action, both_gateway, retire).await;
                        count += 1;
                    }
                }
            }
        }
    }
    assert_eq!(count, 32);
    fixture.close().await;
    println!("directed-mysql-gate=cross-writer scenarios={count}");
}
