//! Run against a disposable database, with both production statement protocols.
use bcs_config_api::mysql::MysqlConnectionConfig;
use bcs_config_api::{MysqlDbConfig, StatementProtocol};
use bcs_db_api::{DbPlugin, DbStatement, DbValue, db_get_column};
use bcs_db_mysql::{MysqlDbManager, MysqlDbPlugin};
use bcs_message_store::MySqlMessageStore;
use bcs_test_support::contract::repo::message_delivery::{private_run_result_admission, state_machine_result_admission};
use mysql_async::Opts;
use std::sync::Arc;

const TABLES: [&str; 3] = ["bcs_message_deliveries", "bcs_messages", "bcs_group_sessions"];

#[tokio::test]
#[ignore = "requires BCS_TEST_MYSQL_URL pointing to a disposable MySQL database"]
async fn mysql_private_run_result_contract() -> Result<(), Box<dyn std::error::Error>> {
    let url = std::env::var("BCS_TEST_MYSQL_URL")?;
    let opts = Opts::from_url(&url)?;
    for protocol in [StatementProtocol::Text, StatementProtocol::Prepared] {
        let mut config = MysqlDbConfig::new()
            .with_database(opts.db_name().ok_or("test database required")?)
            .with_connection(MysqlConnectionConfig {
                connection_type: "direct".into(),
                host: Some(opts.ip_or_hostname().to_string()),
                port: Some(opts.tcp_port()),
                user: opts.user().map(str::to_owned),
                password: opts.pass().map(str::to_owned),
                extra: Default::default(),
            })
            .with_statement_protocol(protocol);
        config.pool_size = 4;
        config.min_pool_size = 1;
        let manager = MysqlDbManager::new(config).await?;
        let db = Arc::new(MysqlDbPlugin::new(manager.clone(), "bcs"));
        for table in TABLES {
            let rows = db.query(DbStatement::with_params(
                "SELECT COUNT(*) AS count FROM information_schema.tables WHERE table_schema = DATABASE() AND table_name = ?",
                vec![DbValue::from(table)],
            )).await?;
            assert_eq!(db_get_column::<i64>(&rows[0], "count")?, 0, "requires empty test schema: {table}");
        }
        // Reuse the current session and message definitions from the MySQL fixture.
        let fixture = include_str!("../../bcs-collaboration-store/tests/fixtures/mysql_pre_loop.sql");
        for sql in fixture.split(';').map(str::trim).filter(|sql| {
            sql.starts_with("CREATE TABLE IF NOT EXISTS `bcs_group_sessions`")
                || sql.starts_with("CREATE TABLE IF NOT EXISTS `bcs_messages`")
        }) {
            db.execute(DbStatement::new(sql)).await?;
        }
        for migration in [
            include_str!("../../../../migrations/mysql/021_message_deliveries.sql"),
            include_str!("../../../../migrations/mysql/023_delivery_worker_queries.sql"),
            include_str!("../../../../migrations/mysql/024_delivery_context_selection.sql"),
            include_str!("../../../../migrations/mysql/025_delivery_pending_abort.sql"),
        ] {
            for sql in migration.split(';').map(str::trim).filter(|sql| !sql.is_empty()) {
                db.execute(DbStatement::new(sql)).await?;
            }
        }
        db.execute(DbStatement::new(
            "INSERT INTO bcs_group_sessions (session_id, group_id, env, participants) VALUES ('contract-group:abcd1234', 'contract-group', 'dev', '[]')",
        )).await?;
        let repo = MySqlMessageStore::new(db.clone(), "dev".into());
        let result = async {
            state_machine_result_admission(&repo).await?;
            private_run_result_admission(&repo).await
        }.await;
        for table in TABLES {
            db.execute(DbStatement::new(format!("DROP TABLE `{table}`"))).await?;
        }
        manager.close().await;
        result?;
    }
    Ok(())
}
