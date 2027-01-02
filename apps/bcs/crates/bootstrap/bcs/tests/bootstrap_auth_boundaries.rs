#[test]
fn config_and_migration_exports_remain_stable() {
    let config = bcs::BcsConfig::default();
    assert_eq!(config.gateway_principal.audience, "bcs");
    // 52 since the 1205 rework appended the idempotent event-scope epoch
    // backfill (sqlite migration 052, alongside MySQL 056).
    assert_eq!(bcs::migrations::sqlite_target_version(), 52);
}
