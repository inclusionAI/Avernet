use super::*;
use bcs_config_api::mysql::MysqlConnectionConfig;
use bcs_config_api::{MysqlDbConfig, StatementProtocol};
use bcs_db_api::{DbPlugin, DbStatement, db_get_column};
use mysql_async::Opts;

fn write_migration(
    dir: &Path,
    name: &str,
    sql: &str,
) -> Result<(), Box<dyn std::error::Error>> {
    fs::write(dir.join(name), sql)?;
    Ok(())
}

fn migrate_args(dir: &Path) -> MigrateArgs {
    MigrateArgs {
        dialect: None,
        migrations_dir: Some(dir.to_path_buf()),
        sqlite_path: None,
        emit_sql: true,
        check_files: false,
        check_db: false,
        apply: false,
        yes: false,
        only: Vec::new(),
        from: None,
        to: None,
            }
}

#[test]
fn emit_sql_selects_only_requested_migration() -> Result<(), Box<dyn std::error::Error>> {
    let temp_dir = tempfile::tempdir()?;
    write_migration(temp_dir.path(), "001_first.sql", "SELECT 1;")?;
    write_migration(temp_dir.path(), "016_templates.sql", "SELECT 16;")?;

    let mut args = migrate_args(temp_dir.path());
    args.only = vec![16];
    let sql = emit_migration_sql(&args)?;

    assert!(sql.contains("Migration 016"));
    assert!(sql.contains("SELECT 16;"));
    assert!(!sql.contains("SELECT 1;"));
    Ok(())
}

#[test]
fn rejects_duplicate_numbers_in_selection() -> Result<(), Box<dyn std::error::Error>> {
    let temp_dir = tempfile::tempdir()?;
    write_migration(temp_dir.path(), "012_a.sql", "SELECT 1;")?;
    write_migration(temp_dir.path(), "012_b.sql", "SELECT 2;")?;

    let mut args = migrate_args(temp_dir.path());
    args.only = vec![12];
    let error = load_selected_migrations(&args)
    .err()
    .ok_or_else(|| io::Error::other("expected duplicate error"))?;

    assert!(error.to_string().contains("duplicate migration numbers"));
    Ok(())
}

#[test]
fn emit_sql_allows_duplicate_numbers_for_inspection() -> Result<(), Box<dyn std::error::Error>> {
    let temp_dir = tempfile::tempdir()?;
    write_migration(temp_dir.path(), "012_a.sql", "SELECT 1;")?;
    write_migration(temp_dir.path(), "012_b.sql", "SELECT 2;")?;

    let args = migrate_args(temp_dir.path());
    let sql = emit_migration_sql(&args)?;

    assert!(sql.contains("012: a"));
    assert!(sql.contains("012: b"));
    assert!(sql.contains("SELECT 1;"));
    assert!(sql.contains("SELECT 2;"));
    Ok(())
}

#[test]
fn migration_mode_requires_exactly_one_mode() {
    let mut args = migrate_args(Path::new("."));
    args.emit_sql = false;
    let error = MigrationMode::from_args(&args).expect_err("missing mode should fail");
    assert!(error.to_string().contains("choose exactly one"));

    args.emit_sql = true;
    args.check_files = true;
    let error = MigrationMode::from_args(&args).expect_err("multiple modes should fail");
    assert!(error.to_string().contains("choose exactly one"));
}

#[test]
fn mysql_check_files_validates_baseline_record() -> Result<(), Box<dyn std::error::Error>> {
    let temp_dir = tempfile::tempdir()?;
    write_migration(
        temp_dir.path(),
        "001_init_schema.sql",
        "CREATE TABLE IF NOT EXISTS `bcs_schema_migrations` (
            `version` int(11) NOT NULL,
            PRIMARY KEY (`version`)
        );
        INSERT IGNORE INTO `bcs_schema_migrations` (`version`, `name`, `dialect`, `checksum`)
        VALUES (1, 'init_schema', 'mysql', 'abc');",
    )?;

    let mut args = migrate_args(temp_dir.path());
    args.emit_sql = false;
    args.check_files = true;

    let summary = check_mysql_migration_files(&args)?;

    assert!(summary.contains("MySQL/OceanBase migration files check ok"));
    assert!(summary.contains("versions=001"));
    Ok(())
}

#[test]
fn mysql_check_files_rejects_overlong_utf8mb4_index() -> Result<(), Box<dyn std::error::Error>> {
    let temp_dir = tempfile::tempdir()?;
    write_migration(
        temp_dir.path(),
        "001_init_schema.sql",
        "CREATE TABLE IF NOT EXISTS `bcs_schema_migrations` (
            `version` int(11) NOT NULL,
            PRIMARY KEY (`version`)
        ) DEFAULT CHARSET = utf8mb4;
        INSERT IGNORE INTO `bcs_schema_migrations` (`version`, `name`, `dialect`, `checksum`)
        VALUES (1, 'init_schema', 'mysql', 'abc');
        CREATE TABLE IF NOT EXISTS `too_wide` (
            `name` varchar(1024) NOT NULL,
            KEY `idx_name` (`name`)
        ) DEFAULT CHARSET = utf8mb4;",
    )?;

    let mut args = migrate_args(temp_dir.path());
    args.emit_sql = false;
    args.check_files = true;
    let error = check_mysql_migration_files(&args)
        .expect_err("overlong utf8mb4 index should fail static validation");

    assert!(error.to_string().contains("too_wide.idx_name"));
    Ok(())
}

#[tokio::test]
#[ignore = "requires BCS_TEST_MYSQL_URL; CI runs this test against its MySQL service"]
async fn eventing_mysql_migration_applies_to_real_mysql() -> Result<()> {
    let mysql_url = std::env::var("BCS_TEST_MYSQL_URL")
        .context("BCS_TEST_MYSQL_URL must be set for the ignored migration test")?;
    let opts = Opts::from_url(&mysql_url)
        .map_err(|error| anyhow!("BCS_TEST_MYSQL_URL is invalid: {error}"))?;
    let database = opts
        .db_name()
        .ok_or_else(|| anyhow!("BCS_TEST_MYSQL_URL must include a database name"))?;
    let mut config = MysqlDbConfig::new()
        .with_database(database)
        .with_connection(MysqlConnectionConfig {
            connection_type: "direct".to_string(),
            host: Some(opts.ip_or_hostname().to_string()),
            port: Some(opts.tcp_port()),
            user: opts.user().map(str::to_string),
            password: opts.pass().map(str::to_string),
            extra: BTreeMap::new(),
        })
        .with_statement_protocol(StatementProtocol::Text);
    config.pool_size = 2;
    config.min_pool_size = 1;

    let manager = MysqlDbManager::new(config)
        .await
        .map_err(|error| anyhow!("open MySQL migration test datasource: {error}"))?;
    let plugin = MysqlDbPlugin::new(manager.clone(), "bcs");
    let result = async {
        plugin
            .execute(DbStatement::new(
                "CREATE TABLE IF NOT EXISTS bcs_schema_migrations (
                    version int NOT NULL PRIMARY KEY,
                    name varchar(255) NOT NULL,
                    dialect varchar(32) NOT NULL,
                    checksum varchar(64) NOT NULL,
                    applied_at timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP
                )",
            ))
            .await?;

        let mut args = migrate_args(&bcs_root().join("migrations").join("mysql"));
        args.only = vec![9];
        let migrations = load_selected_migrations(&args)?;
        let migration = migrations
            .first()
            .ok_or_else(|| anyhow!("migration 009 was not loaded"))?;
        let plan = mysql_migration_plan(migration);
        apply_mysql_migration(&plugin, migration, &plan).await?;
        apply_mysql_migration(&plugin, migration, &plan).await?;

        for table in [
            "bcs_event_subscriptions",
            "bcs_event_subscription_revisions",
            "bcs_event_scope_epochs",
            "bcs_event_streams",
            "bcs_events",
            "bcs_event_fanout_targets",
            "bcs_event_deliveries",
            "bcs_event_delivery_attempts",
            "bcs_event_subscription_audits",
        ] {
            let rows = plugin
                .query(DbStatement::with_params(
                    "SELECT COUNT(*) AS table_count FROM information_schema.tables \
                     WHERE table_schema = DATABASE() AND table_name = ?",
                    vec![DbValue::from(table)],
                ))
                .await?;
            let count: i64 = db_get_column(
                rows.first()
                    .ok_or_else(|| anyhow!("missing table count row for {table}"))?,
                "table_count",
            )?;
            if count != 1 {
                bail!("MySQL Eventing migration did not create {table}");
            }
        }

        let primary_rows = plugin
            .query(DbStatement::new(
                "SELECT column_name AS column_name FROM information_schema.statistics \
                 WHERE table_schema = DATABASE() \
                   AND table_name = 'bcs_event_scope_epochs' \
                   AND index_name = 'PRIMARY' ORDER BY seq_in_index",
            ))
            .await?;
        let primary_columns = primary_rows
            .iter()
            .map(|row| db_get_column::<String>(row, "column_name"))
            .collect::<std::result::Result<Vec<_>, _>>()?;
        if primary_columns != ["env", "scope_type", "scope_id"] {
            bail!("unexpected scope epoch primary key: {primary_columns:?}");
        }
        Ok(())
    }
    .await;
    manager.close().await;
    result
}

#[test]
fn mysql_migration_plan_uses_declared_record_checksum() -> Result<(), Box<dyn std::error::Error>> {
    let temp_dir = tempfile::tempdir()?;
    write_migration(
        temp_dir.path(),
        "001_init_schema.sql",
        "CREATE TABLE IF NOT EXISTS `bcs_schema_migrations` (
            `version` int(11) NOT NULL,
            PRIMARY KEY (`version`)
        );
        INSERT IGNORE INTO `bcs_schema_migrations` (`version`, `name`, `dialect`, `checksum`)
        VALUES (1, 'init_schema', 'mysql', 'declared-checksum');",
    )?;

    let args = migrate_args(temp_dir.path());
    let migrations = load_selected_migrations(&args)?;
    let plan = mysql_migration_plan(&migrations[0]);

    assert_eq!(plan.checksum, "declared-checksum");
    Ok(())
}

#[test]
fn mysql_migration_plan_picks_up_comment_only_declared_record_checksum_056()
-> Result<(), Box<dyn std::error::Error>> {
    // 056's marker is a `--` comment (the applier writes the record), not an
    // executable INSERT. The parser must still recognize it, and must NOT be
    // tricked by a prose comment that restates the `VALUES (56, ...)` pattern
    // before the real marker. This test exercises the real fragile path, not a
    // trivial one: the adversarial restatement quotes its own
    // `(name, 'mysql', <ck>)` triple AND is preceded by an earlier prose
    // `bcs_schema_migrations` mention (the applier-writes-the-row note), so a
    // loose "bcs_schema_migrations appears somewhere before" anchor would
    // accept the prose tuple and yield the wrong checksum. The parser must
    // instead require the tuple to be the VALUES clause of an INSERT into
    // bcs_schema_migrations -- the prose window has prose, not a column list --
    // skip it, and pick the real marker, whose VALUES tuple is preceded by the
    // `bcs_schema_migrations (<column list>)` of the `-- INSERT IGNORE INTO`
    // line above it.
    let temp_dir = tempfile::tempdir()?;
    write_migration(
        temp_dir.path(),
        "056_event_scope_epoch_backfill.sql",
        "-- 056 event scope epoch backfill header prose; do not treat as marker.\n\
         -- The applier writes the `bcs_schema_migrations` row, not this prose line.\n\
         -- For reference only, restating the tuple shape: see VALUES (56, 'not_this', 'mysql', 'not_the_marker') above.\n\
         -- INSERT IGNORE INTO `bcs_schema_migrations` (`version`, `name`, `dialect`, `checksum`)\n\
         -- VALUES (56, 'event_scope_epoch_backfill', 'mysql', 'a64-charhexplaceholder-recorded-by-applier');\n\
         INSERT IGNORE INTO bcs_event_scope_epochs (env, scope_type, scope_id, epoch)\n\
         SELECT env, 'group', group_id, 0 FROM bcs_groups g\n\
         WHERE NOT EXISTS (\n\
           SELECT 1 FROM bcs_event_scope_epochs e\n\
           WHERE e.env = g.env AND e.scope_type = 'group' AND e.scope_id = g.group_id\n\
         );",
    )?;

    let args = migrate_args(temp_dir.path());
    let migrations = load_selected_migrations(&args)?;
    let plan = mysql_migration_plan(&migrations[0]);

    assert_eq!(plan.version, 56);
    assert_eq!(plan.name, "event_scope_epoch_backfill");
    assert_eq!(plan.checksum, "a64-charhexplaceholder-recorded-by-applier");
    // Sanity check the fallback: without any marker, the checksum would be the
    // whole-file sha256, which is distinct from the declared placeholder.
    assert_ne!(
        plan.checksum,
        sha256_hex(migrations[0].sql.as_bytes()),
        "declared marker must win over the whole-file sha256 fallback"
    );
    Ok(())
}

#[test]
fn mysql_declared_checksum_pins_pre_shim_file_sha256_for_056()
-> Result<(), Box<dyn std::error::Error>> {
    // Simulate the 056 cut-over invariant the header documents: the comment
    // marker records the sha256 of the migration file *before* the marker was
    // added. A database that applied the pre-shim file (whole-file sha256
    // recorded by the applier fallback) and a database that applies the
    // post-shim file (declared marker recorded) must end up with the same
    // recorded checksum, so `--check-db` stays continuous across the shim.
    let temp_dir = tempfile::tempdir()?;
    let body = "-- event scope epoch backfill, executable prose only.\n\
         INSERT IGNORE INTO bcs_event_scope_epochs (env, scope_type, scope_id, epoch)\n\
         SELECT env, 'group', group_id, 0 FROM bcs_groups g\n\
         WHERE NOT EXISTS (\n\
           SELECT 1 FROM bcs_event_scope_epochs e\n\
           WHERE e.env = g.env AND e.scope_type = 'group' AND e.scope_id = g.group_id\n\
         );";
    let pre_shim_checksum = sha256_hex(body.as_bytes());
    let marker = format!(
        "-- INSERT IGNORE INTO `bcs_schema_migrations` (`version`, `name`, `dialect`, `checksum`)\n\
         -- VALUES (56, 'event_scope_epoch_backfill', 'mysql', '{pre_shim_checksum}');\n"
    );
    let sql = format!("{marker}{body}");

    write_migration(temp_dir.path(), "056_event_scope_epoch_backfill.sql", &sql)?;

    let args = migrate_args(temp_dir.path());
    let migrations = load_selected_migrations(&args)?;
    let plan = mysql_migration_plan(&migrations[0]);

    // The post-shim plan records the declared marker; the pre-shim fallback
    // recorded the whole-file sha256 of `body`; both must agree so a database
    // that applied the pre-shim file keeps passing `--check-db` after the shim.
    assert_eq!(plan.checksum, pre_shim_checksum);
    Ok(())
}

#[test]
fn mysql_migration_plan_picks_up_unquoted_column_list_declared_record_checksum()
-> Result<(), Box<dyn std::error::Error>> {
    // The declared-checksum marker is an
    // `INSERT ... INTO bcs_schema_migrations (<cols>) VALUES (N, ...)` clause.
    // The two real migrations (001/056) backtick-quote the column identifiers,
    // but unquoted ASCII identifiers are also legal MySQL; a future declared
    // marker that drops the backticks must still be recognized as the real
    // VALUES clause, not silently fall back to the whole-file sha256, which
    // would record the wrong `checksum` and break `--check-db` continuity for
    // that migration. The parser also keeps rejecting prose restatements of
    // the tuple shape, so this test embeds an adversarial prose line that
    // restates `VALUES (57, ...)` (with its own `(name, 'mysql', <ck>)` triple
    // and an earlier prose `bcs_schema_migrations` mention) before the real
    // unquoted marker; the real marker still wins. This test is red on the old
    // parser, which only accepted backticked identifiers and would have
    // silently fallen back to the whole-file sha256 for the unquoted form.
    let temp_dir = tempfile::tempdir()?;
    write_migration(
        temp_dir.path(),
        "057_unquoted_marker.sql",
        "-- 057 header prose; the applier writes the bcs_schema_migrations row.\n\
         -- Prose restating the tuple shape: see (name, 'mysql', 'wrong') VALUES (57, 'x', 'mysql', 'wrong') above.\n\
         INSERT IGNORE INTO bcs_schema_migrations (version, name, dialect, checksum)\n\
         VALUES (57, 'unquoted_marker', 'mysql', 'a-unquoted-form-declared-checksum');\n\
         SELECT 1;",
    )?;

    let args = migrate_args(temp_dir.path());
    let migrations = load_selected_migrations(&args)?;
    let plan = mysql_migration_plan(&migrations[0]);

    assert_eq!(plan.version, 57);
    assert_eq!(plan.name, "unquoted_marker");
    assert_eq!(plan.checksum, "a-unquoted-form-declared-checksum");
    // The declared marker must win over the whole-file sha256 fallback; a
    // parser that silently fell back for the unquoted column-list form would
    // record the wrong checksum and break `--check-db` continuity.
    assert_ne!(
        plan.checksum,
        sha256_hex(migrations[0].sql.as_bytes()),
        "unquoted column-list declared marker must win over the sha256 fallback"
    );
    Ok(())
}

#[test]
fn mysql_declared_record_checksum_parses_real_056_marker() {
    // Guard the real 056 migration file's recorded-checksum continuity: the
    // header prose (and this PR's whole purpose) requires that the parser
    // recognize 056's comment marker and yield a 64-hex sha256 that is NOT the
    // whole-file sha256 (i.e. the marker is recognized, not the fallback), and
    // that it stays pinned to the exact value a database that already applied
    // 056 recorded. If a future header reword accidentally shadows the marker
    // or regenerates the value, this test fails before `--check-db` breakage
    // reaches production. The marker is anchored on the `bcs_schema_migrations`
    // INSERT statement whose VALUES clause it is (a column list sits between the
    // `bcs_schema_migrations` reference and the tuple), so prose restating
    // `VALUES (56, ...)` -- even with an earlier `bcs_schema_migrations` mention
    // and its own quoted triple -- has prose in that window and cannot shadow it.
    let real_sql =
        include_str!("../../../../../migrations/mysql/056_event_scope_epoch_backfill.sql");
    let migration = Migration {
        number: 56,
        name: "event_scope_epoch_backfill".to_string(),
        path: PathBuf::from("056_event_scope_epoch_backfill.sql"),
        sql: real_sql.to_string(),
    };
    let plan = mysql_migration_plan(&migration);

    // The marker must be recognized, not the whole-file sha256 fallback.
    assert_ne!(
        plan.checksum,
        sha256_hex(real_sql.as_bytes()),
        "056 must declare its recorded checksum via the comment marker, \
         not fall back to the whole-file sha256"
    );
    // The recognized marker must be a real 64-char lowercase sha256 hex.
    assert_eq!(plan.checksum.len(), 64);
    assert!(plan.checksum.chars().all(|c| c.is_ascii_hexdigit()));
    // And it must stay pinned to the exact value the header declares, so a
    // database that already applied 056 keeps `--check-db` continuous.
    assert_eq!(
        plan.checksum,
        "3757379528a2286ca69e9797a6e0e97a41b7cc8be337107226887302f9674aee"
    );
}

#[test]
fn mysql_check_report_lists_pending_when_no_rows() -> Result<(), Box<dyn std::error::Error>> {
    let plans = vec![MysqlMigrationPlan {
        version: 1,
        name: "init_schema".to_string(),
        checksum: "abc".to_string(),
    }];

    let report = build_mysql_migration_report("bcs".to_string(), plans, Vec::new(), true)?;
    let summary = format_mysql_check_report(&report);

    assert!(summary.contains("current_version=<none>"));
    assert!(summary.contains("target_version=1"));
    assert!(summary.contains("pending_versions=1"));
    assert!(summary.contains("- 001 init_schema checksum=abc"));
    Ok(())
}

#[test]
fn mysql_check_report_rejects_checksum_mismatch() {
    let plans = vec![MysqlMigrationPlan {
        version: 1,
        name: "init_schema".to_string(),
        checksum: "abc".to_string(),
    }];
    let applied = vec![AppliedMysqlMigration {
        version: 1,
        name: "init_schema".to_string(),
        dialect: "mysql".to_string(),
        checksum: "bad".to_string(),
    }];

    let error = build_mysql_migration_report("bcs".to_string(), plans, applied, true)
        .expect_err("checksum mismatch should fail");

    assert!(error.to_string().contains("checksum mismatch"));
}

#[test]
fn mysql_apply_yes_confirmation_accepts_only_explicit_yes() {
    assert!(is_yes_confirmation("y"));
    assert!(is_yes_confirmation("Y\n"));
    assert!(is_yes_confirmation("yes"));
    assert!(is_yes_confirmation("YES"));
    assert!(!is_yes_confirmation(""));
    assert!(!is_yes_confirmation("n"));
    assert!(!is_yes_confirmation("sure"));
}

#[test]
fn mysql_sql_splitter_ignores_semicolons_inside_literals_and_comments() {
    let statements = split_sql_statements(
        "-- comment ;\nCREATE TABLE `a;b` (`c` varchar(10) DEFAULT ';');\n\
         INSERT INTO t VALUES ('x; y'); /* block ; */\n\
         # comment ;\n",
    );

    assert_eq!(statements.len(), 2);
    assert!(statements[0].contains("CREATE TABLE"));
    assert!(statements[0].contains("DEFAULT ';'"));
    assert!(statements[1].contains("INSERT INTO t"));
    assert!(statements[1].contains("'x; y'"));
}

#[test]
fn mysql_apply_report_lists_applied_versions() -> Result<(), Box<dyn std::error::Error>> {
    let plan = MysqlMigrationPlan {
        version: 1,
        name: "init_schema".to_string(),
        checksum: "abc".to_string(),
    };
    let report = build_mysql_migration_report(
        "bcs".to_string(),
        vec![plan.clone()],
        vec![AppliedMysqlMigration {
            version: 1,
            name: "init_schema".to_string(),
            dialect: "mysql".to_string(),
            checksum: "abc".to_string(),
        }],
        true,
    )?;

    let summary = format_mysql_apply_report(&report, &[plan]);

    assert!(summary.contains("MySQL/OceanBase migrations applied"));
    assert!(summary.contains("current_version=1"));
    assert!(summary.contains("applied_versions=1"));
    assert!(summary.contains("pending_versions=0"));
    assert!(summary.contains("- 001 init_schema checksum=abc"));
    Ok(())
}

#[tokio::test]
async fn sqlite_check_missing_file_does_not_create_file() -> Result<(), Box<dyn std::error::Error>> {
    let temp_dir = tempfile::tempdir()?;
    let sqlite_path = temp_dir.path().join("missing.db");

    let summary = check_sqlite_migration_state(&sqlite_path).await?;

    assert!(summary.contains(&format!(
        "pending_versions={}",
        bcs::migrations::sqlite_migration_count()
    )));
    assert!(!sqlite_path.exists());
    Ok(())
}

#[test]
fn sqlite_check_files_reports_code_defined_migrations() {
    let summary = check_sqlite_migration_definitions();

    assert!(summary.contains("SQLite migration definitions check ok"));
    assert!(summary.contains(&format!(
        "target_version={}",
        bcs::migrations::sqlite_target_version()
    )));
}

#[tokio::test]
async fn sqlite_apply_records_code_defined_migrations() -> Result<(), Box<dyn std::error::Error>> {
    let temp_dir = tempfile::tempdir()?;
    let sqlite_path = temp_dir.path().join("bcs.db");
    let mut args = migrate_args(Path::new("."));
    args.dialect = Some(MigrationDialect::Sqlite);
    args.sqlite_path = Some(sqlite_path.clone());
    args.emit_sql = false;
    args.apply = true;
    let global = MigrateGlobalArgs {
        config_dir: None,
        config_file: None,
    };

    run_migrate(&args, &global).await?;

    let db = LocalSqliteDbPlugin::new_file(&sqlite_path)?;
    let rows = db
        .query(DbStatement::new(
            "SELECT version, name, dialect FROM bcs_schema_migrations ORDER BY version",
        ))
        .await?;
    assert_eq!(rows.len(), bcs::migrations::sqlite_migration_count());
    assert_eq!(db_get_column::<i64>(&rows[0], "version")?, 1);
    assert_eq!(db_get_column::<String>(&rows[0], "name")?, "init_schema");
    assert_eq!(db_get_column::<String>(&rows[0], "dialect")?, "sqlite");
    assert_eq!(db_get_column::<i64>(&rows[1], "version")?, 2);
    assert_eq!(
        db_get_column::<String>(&rows[1], "name")?,
        "channel_binding_audit_timestamps"
    );
    assert_eq!(db_get_column::<String>(&rows[1], "dialect")?, "sqlite");
    Ok(())
}

#[test]
fn retired_task_lookup_accepts_its_original_record() {
    let sql = include_str!("../../../../../migrations/mysql/038_task_handle_lookup.sql");
    let plan = MysqlMigrationPlan {
        version: 38, name: "task_handle_lookup".into(), checksum: sha256_hex(sql.as_bytes()),
    };
    let mut applied = AppliedMysqlMigration {
        version: 38, name: plan.name.clone(), dialect: "mysql".into(),
        checksum: "692edab68bcc9c299a79c8878ae15c3b7f40785b64cd466f233d2660742065e3".into(),
    };
    assert!(validate_mysql_migration_record(&plan, &applied).is_ok());
    applied.checksum = "corrupt".into();
    assert!(validate_mysql_migration_record(&plan, &applied).is_err());
}

/// The 052 (SQLite) event-scope epoch backfill cut-over gate: the shared
/// straggler query reads zero on a fully migrated database, surfaces a group
/// row without its scope epoch row with its exact env/group_id, drives the
/// operator-facing `--verify-epoch-backfill` path to fail the release gate on
/// that straggler, and passes again once the missing epoch row is backfilled.
#[tokio::test]
async fn epoch_backfill_verify_reports_zero_on_a_migrated_sqlite_db_and_detects_stragglers(
) -> Result<()> {
    use bcs_db_api::DbStatement;

    let temp = tempfile::tempdir()?;
    let path = temp.path().join("epoch-backfill-verify.sqlite");
    let db = open_sqlite_db(&path)?;

    // The fully-applied SQLite migration chain (which includes 052) leaves
    // every bcs_groups row with its scope epoch row. There are no groups yet,
    // so the cut-over invariant trivially holds and the verify reports zero.
    bcs_db_migrations::run_sqlite_migrations(&db).await?;
    assert!(epoch_backfill_verify::query_epoch_backfill_stragglers(&db).await?.is_empty());

    // A group row inserted without its epoch row is exactly the gap the
    // backfill closes; the verify must surface it as a straggler, named by
    // its env and group_id so an operator can find it.
    db.execute(DbStatement::new(
        "INSERT INTO bcs_groups (group_id, status, driver_bot, env) \
         VALUES ('stray-group', 'active', 'driver', 'verify-lane')",
    ))
    .await?;
    let stragglers = epoch_backfill_verify::query_epoch_backfill_stragglers(&db).await?;
    assert_eq!(stragglers.len(), 1, "a group without an epoch row is a straggler");
    assert_eq!(stragglers[0].env, "verify-lane");
    assert_eq!(stragglers[0].group_id, "stray-group");

    // The operator-facing `--verify-epoch-backfill` path opens its own
    // connection and must fail the release gate (non-zero exit) when a
    // straggler exists, naming the offending group in the error.
    let err = epoch_backfill_verify::verify_sqlite_epoch_backfill(&path)
        .await
        .expect_err("verify must fail when a straggler exists");
    let msg = err.to_string();
    assert!(msg.contains("INCOMPLETE"), "{msg}");
    assert!(msg.contains("stray-group"), "{msg}");
    assert!(msg.contains("verify-lane"), "{msg}");

    // Backfilling the missing epoch row clears the straggler and the gate
    // passes again — the same recovery the migration itself performs.
    db.execute(DbStatement::new(
        "INSERT INTO bcs_event_scope_epochs (env, scope_type, scope_id, epoch) \
         VALUES ('verify-lane', 'group', 'stray-group', 0)",
    ))
    .await?;
    assert!(epoch_backfill_verify::query_epoch_backfill_stragglers(&db).await?.is_empty());
    let report = epoch_backfill_verify::verify_sqlite_epoch_backfill(&path).await?;
    assert!(report.contains("stragglers=0"), "{report}");
    Ok(())
}

/// The operator-facing `bcs-admin db verify-epoch-backfill` CLI entry routes by
/// dialect: with an explicit SQLite dialect and file path it short-circuits
/// `resolve_dialect` and `resolve_sqlite_path` before reading the BCS config, so
/// the gate runs against a throwaway SQLite file exactly the way an operator
/// pins it on the command line. Both `--dialect sqlite --sqlite-path` and
/// `--sqlite-path` alone must resolve to the SQLite verifier, source the shared
/// straggler query, and fail the release gate on a straggler the same way the
/// direct verifier path does.
#[tokio::test]
async fn verify_epoch_backfill_run_routes_explicit_sqlite_path_with_and_without_dialect(
) -> Result<()> {
    use bcs_db_api::DbStatement;

    async fn run_gate(
        dialect: Option<MigrationDialect>,
        sqlite_path: PathBuf,
    ) -> Result<()> {
        let args = epoch_backfill_verify::EpochBackfillVerifyArgs {
            dialect,
            sqlite_path: Some(sqlite_path),
        };
        let global = MigrateGlobalArgs {
            config_dir: None,
            config_file: None,
        };
        epoch_backfill_verify::run(&args, &global).await
    }

    let temp = tempfile::tempdir()?;
    let path = temp.path().join("run-gate.sqlite");
    let db = open_sqlite_db(&path)?;
    bcs_db_migrations::run_sqlite_migrations(&db).await?;

    // No groups yet, so the cut-over invariant holds and the CLI entry returns
    // Ok. `--dialect sqlite --sqlite-path` exercises the explicit-dialect early
    // return in `resolve_dialect` and the explicit-path early return in
    // `resolve_sqlite_path`, neither of which reads the BCS config.
    run_gate(Some(MigrationDialect::Sqlite), path.clone()).await?;

    // `--sqlite-path` alone (no `--dialect`) must still pick SQLite from the
    // path alone, exercising the `sqlite_path.is_some()` branch of
    // `resolve_dialect` that the explicit-dialect call above skipped.
    run_gate(None, path.clone()).await?;

    // A group row without its scope epoch row must surface from `run` as an Err
    // naming the offending group, so the operator-facing CLI exits non-zero on
    // the gate the same way the direct verifier path does.
    db.execute(DbStatement::new(
        "INSERT INTO bcs_groups (group_id, status, driver_bot, env) \
         VALUES ('stray-run-group', 'active', 'driver', 'run-lane')",
    ))
    .await?;
    let err = run_gate(None, path.clone())
        .await
        .expect_err("run must surface a straggler as a non-zero gate failure");
    let msg = err.to_string();
    assert!(msg.contains("INCOMPLETE"), "{msg}");
    assert!(msg.contains("stray-run-group"), "{msg}");
    assert!(msg.contains("run-lane"), "{msg}");
    assert!(msg.contains("stragglers=1"), "{msg}");

    // Backfilling the missing epoch row clears the straggler, so `run` returns
    // Ok again — the same recovery a re-run of the cut-over gate expects to find.
    db.execute(DbStatement::new(
        "INSERT INTO bcs_event_scope_epochs (env, scope_type, scope_id, epoch) \
         VALUES ('run-lane', 'group', 'stray-run-group', 0)",
    ))
    .await?;
    assert!(epoch_backfill_verify::query_epoch_backfill_stragglers(&db)
        .await?
        .is_empty());
    run_gate(Some(MigrationDialect::Sqlite), path.clone()).await?;
    Ok(())
}

