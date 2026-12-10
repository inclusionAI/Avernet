//! Standalone MySQL entrypoint; CI also runs these cases in bcs-admin's full-chain gate.
#[path = "../../../test-support/authority_mysql_chain.rs"]
mod mysql_chain;
#[path = "support/directed_writer_mysql_cases.rs"]
mod cases;

#[tokio::test]
#[ignore = "requires isolated EMPTY BCS_TEST_MYSQL_URL; applies full migration chain"]
async fn mysql_directed_webhook_and_retirement_lock_order() {
    let fixture = mysql_chain::MysqlConformanceDb::open_empty().await;
    fixture.apply_full_migration_chain().await;
    cases::verify(fixture.plugin.clone()).await;
    fixture.close().await;
}
