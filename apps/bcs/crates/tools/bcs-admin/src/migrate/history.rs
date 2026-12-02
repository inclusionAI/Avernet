use super::*;

#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct MysqlMigrationPlan {
    pub(super) version: u16,
    pub(super) name: String,
    pub(super) checksum: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct AppliedMysqlMigration {
    pub(super) version: i64,
    pub(super) name: String,
    pub(super) dialect: String,
    pub(super) checksum: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct MysqlMigrationCheckReport {
    pub(super) datasource: String,
    pub(super) current_version: Option<i64>,
    pub(super) target_version: Option<u16>,
    pub(super) pending_versions: Vec<MysqlMigrationPlan>,
    pub(super) applied_versions: Vec<AppliedMysqlMigration>,
    pub(super) ignored_extra_versions: Vec<i64>,
}

pub(super) fn mysql_migration_plan(migration: &Migration) -> MysqlMigrationPlan {
    MysqlMigrationPlan {
        version: migration.number,
        name: migration.name.clone(),
        checksum: mysql_declared_record_checksum(migration)
            .unwrap_or_else(|| sha256_hex(migration.sql.as_bytes())),
    }
}

pub(super) fn mysql_declared_record_checksum(migration: &Migration) -> Option<String> {
    let compact = migration.sql.split_whitespace().collect::<Vec<_>>().join(" ");
    let lower = compact.to_ascii_lowercase();
    let marker = format!("values ({},", migration.number);
    let start = lower.find(&marker)?;
    let values = parse_single_quoted_values(&compact[start + marker.len()..]);
    if values.len() < 3 || values[1] != "mysql" {
        return None;
    }
    Some(values[2].clone())
}

pub(super) fn parse_single_quoted_values(input: &str) -> Vec<String> {
    let mut values = Vec::new();
    let mut chars = input.chars().peekable();
    while let Some(ch) = chars.next() {
        if ch != '\'' {
            continue;
        }
        let mut value = String::new();
        while let Some(inner) = chars.next() {
            if inner == '\'' {
                if chars.peek() == Some(&'\'') {
                    let _ = chars.next();
                    value.push('\'');
                } else {
                    break;
                }
            } else {
                value.push(inner);
            }
        }
        values.push(value);
    }
    values
}

pub(super) async fn load_applied_mysql_migrations(
    db: &dyn DbPlugin,
) -> Result<Vec<AppliedMysqlMigration>> {
    if !mysql_schema_migrations_exists(db).await? {
        return Ok(Vec::new());
    }
    let rows = db
        .query(DbStatement::new(
            "SELECT version, name, dialect, checksum FROM bcs_schema_migrations ORDER BY version",
        ))
        .await
        .map_err(|err| anyhow!("query mysql bcs_schema_migrations: {}", err))?;
    rows.into_iter()
        .map(|row| {
            Ok(AppliedMysqlMigration {
                version: db_get_column(&row, "version")?,
                name: db_get_column(&row, "name")?,
                dialect: db_get_column(&row, "dialect")?,
                checksum: db_get_column(&row, "checksum")?,
            })
        })
        .collect::<bcs_db_api::DbResult<Vec<_>>>()
        .map_err(|err| anyhow!("read mysql bcs_schema_migrations row: {}", err))
}

pub(super) async fn mysql_schema_migrations_exists(db: &dyn DbPlugin) -> Result<bool> {
    let rows = db
        .query(DbStatement::with_params(
            "SELECT COUNT(*) AS table_count FROM information_schema.tables WHERE table_schema = DATABASE() AND table_name = ?",
            vec![DbValue::from("bcs_schema_migrations")],
        ))
        .await
        .map_err(|err| anyhow!("query mysql information_schema.tables: {}", err))?;
    let count = rows
        .first()
        .map(|row| db_get_column::<i64>(row, "table_count"))
        .transpose()
        .map_err(|err| anyhow!("read mysql information_schema.tables count: {}", err))?
        .unwrap_or(0);
    Ok(count > 0)
}

// Frozen records from #4285 and the superseded #4682 preview. Recognize
// only their exact identities; they are never pending or executed on fresh DBs.
const PREVIEW_HISTORY: &[(i64, &str, &str)] = &[
    (50, "fsm_node_history", "a7d8c980edb43634148f53bded899e191cf1d6c41e7ae9a801c1c98fe3e470a6"),
    (51, "fsm_workflow_revision", "4654ed528679f04551fa76d0d8e72d3dc31fb2d7e584fa8f1eba9d4a82f9fa7b"),
    (52, "fsm_task_artifacts", "3ab591b425038c6179ca46276216fba27e877cf16bec7ec539794f1e6cb78332"),
    (53, "fsm_task_artifact_pins", "63587893cab2b3bb1fd168c7cb15b89a0b82195d098c670b340e8e0abf68a672"),
    (54, "fsm_archive_listing_bootstrap", "2164e8b5dd9e06811fd213c2d068b04596b0aa25b3f37ff2d74b9762154c711c"),
    (55, "group_a2a_publication", "bf5f861b5777741be170533d47a22f7a61f8b96ca785d73b08c2aee765e09924"),
];

pub(super) fn is_retained_preview(row: &AppliedMysqlMigration) -> bool {
    row.dialect == "mysql" && PREVIEW_HISTORY.contains(&(row.version, row.name.as_str(), row.checksum.as_str()))
}

fn preview_uses_dev_slot(plan: &MysqlMigrationPlan, row: &AppliedMysqlMigration) -> bool {
    i64::from(plan.version) == row.version && is_retained_preview(row) && matches!(
        (plan.version, plan.name.as_str(), plan.checksum.as_str()),
        (50, "retire_legacy_friendship", "fd0d33348e9590ed2ffed5c2be2f7e33aebbb6cffa2a4c819571f0b9c589aa85") |
        (51, "retire_legacy_friendship_etl_views", "a42a875622ab5e588e260a52aeebfc381b07a8b36b25161d312599a0893cb4bc") |
        (52, "collaboration_checkpoint_progress_version", "fed93642c6a930a52a36017050426e630a8de9e5e613718bec43943937624ad5"))
}

/// A retained preview row is not evidence that dev's migration ran. On those
/// databases only, check the actual catalog and run outstanding DDL
/// without overwriting the immutable preview ledger entry.
pub(super) async fn live_mysql_report(db: &dyn DbPlugin, datasource: String, plans: Vec<MysqlMigrationPlan>,
    applied: Vec<AppliedMysqlMigration>, all_selected: bool) -> Result<MysqlMigrationCheckReport> {
    let collisions: Vec<_> = plans.iter().filter(|plan| applied.iter().any(|row| preview_uses_dev_slot(plan, row))).cloned().collect();
    let mut report = build_mysql_migration_report(datasource, plans, applied, all_selected)?;
    for plan in collisions {
        if plan.version == 52 {
            let rows = db.query(DbStatement::new("SELECT LOWER(COLUMN_TYPE) AS kind, IS_NULLABLE AS nullable, COLUMN_DEFAULT AS default_value FROM information_schema.columns WHERE table_schema=DATABASE() AND table_name='bcs_collaboration_delivery_checkpoints' AND column_name='progress_version'")).await?;
            if let Some(column) = rows.first() {
                anyhow::ensure!(db_get_column::<String>(column, "kind")? == "bigint" && db_get_column::<String>(column, "nullable")? == "NO"
                    && db_get_column::<String>(column, "default_value")? == "0", "incompatible checkpoint progress_version");
            } else { report.pending_versions.push(plan); }
            continue;
        }
        let query = if plan.version == 50 {
            "SELECT 1 FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name IN ('bcs_friendships','bcs_friend_requests') LIMIT 1"
        } else {
            "SELECT 1 FROM information_schema.views WHERE table_schema=DATABASE() AND table_name IN ('v_ac_bot_map','v_ac_bot_friend_latest','v_bcs_friend_requests_latest') LIMIT 1"
        };
        if !db.query(DbStatement::new(query)).await?.is_empty() { report.pending_versions.push(plan); }
    }
    report.pending_versions.sort_by_key(|plan| plan.version);
    Ok(report)
}

pub(super) fn build_mysql_migration_report(
    datasource: String,
    plans: Vec<MysqlMigrationPlan>,
    applied_versions: Vec<AppliedMysqlMigration>,
    fail_on_extra_versions: bool,
) -> Result<MysqlMigrationCheckReport> {
    let plans_by_version = plans
        .iter()
        .map(|plan| (i64::from(plan.version), plan))
        .collect::<BTreeMap<_, _>>();
    let applied_by_version = applied_versions
        .iter()
        .map(|applied| (applied.version, applied))
        .collect::<BTreeMap<_, _>>();
    let mut extra_versions = Vec::new();

    for applied in &applied_versions {
        let Some(plan) = plans_by_version.get(&applied.version) else {
            if is_retained_preview(applied) {
                continue;
            }
            extra_versions.push(applied.version);
            continue;
        };
        validate_mysql_migration_record(plan, applied)?;
    }

    if fail_on_extra_versions && !extra_versions.is_empty() {
        let versions = extra_versions
            .iter()
            .map(|version| format!("{version:03}"))
            .collect::<Vec<_>>()
            .join(", ");
        bail!("database has migration versions not present locally: {versions}");
    }

    let pending_versions = plans
        .iter()
        .filter(|plan| !applied_by_version.contains_key(&i64::from(plan.version)))
        .cloned()
        .collect::<Vec<_>>();
    Ok(MysqlMigrationCheckReport {
        datasource,
        current_version: applied_versions.iter().map(|applied| applied.version).max(),
        target_version: plans.iter().map(|plan| plan.version).max(),
        pending_versions,
        applied_versions,
        ignored_extra_versions: extra_versions,
    })
}

pub(super) fn validate_mysql_migration_record(
    plan: &MysqlMigrationPlan,
    applied: &AppliedMysqlMigration,
) -> Result<()> {
    if applied.dialect != "mysql" {
        bail!(
            "mysql migration dialect mismatch for version {:03}: applied={}",
            applied.version,
            applied.dialect
        );
    }
    if plan.version == 16 && applied.version == 16
        && plan.name == "session_callback_lease_and_chat_runs"
    {
        let legacy_sql = match applied.name.as_str() {
            "session_callback_lease" => Some(include_str!("../../../../../migrations/legacy/mysql/016_session_callback_lease.sql")),
            "chat_runs" => Some(include_str!("../../../../../migrations/legacy/mysql/016_chat_runs.sql")),
            _ => None,
        };
        if let Some(sql) = legacy_sql {
            let expected = sha256_hex(sql.as_bytes());
            if applied.checksum != expected {
                bail!(
                    "mysql migration checksum mismatch for legacy version 016 ({}): applied={}, archived={}",
                    applied.name, applied.checksum, expected
                );
            }
            bail!(
                "legacy mysql migration 016 ({}) requires explicit reconciliation before the merged migration can be accepted; verify both callback leases and chat runs; see migrations/reconciliation/016-session-callback-and-chat-runs.md. No migration record was changed",
                applied.name
            );
        }
    }
    if preview_uses_dev_slot(plan, applied) { return Ok(()); }
    if applied.name != plan.name {
        bail!(
            "mysql migration name mismatch for version {:03}: applied={}, current={}",
            applied.version,
            applied.name,
            plan.name
        );
    }
    if applied.checksum != plan.checksum
        && !is_legacy_human_input_index_record(plan, applied)
        && !is_legacy_mysql_syntax_record(plan, applied)
        && !is_legacy_actor_identity_record(plan, applied)
        && !is_legacy_bot_authority_record(plan, applied)
        && !is_retired_task_lookup_record(plan, applied)
        && !is_group_support_backfill_revision(plan, applied)
    {
        bail!(
            "mysql migration checksum mismatch for version {:03} ({}): applied={}, current={}",
            applied.version,
            applied.name,
            applied.checksum,
            plan.checksum
        );
    }
    Ok(())
}

// Completed 056 with the original inline UPDATE is schema-equivalent. Only
// this exact pair is compatible; never rewrite the historical record.
fn is_group_support_backfill_revision(plan: &MysqlMigrationPlan, applied: &AppliedMysqlMigration) -> bool {
    plan.version == 56 && applied.version == 56 && plan.name == "group_support_a2a"
        && applied.name == plan.name && applied.dialect == "mysql"
        && plan.checksum == "060923f6ed19bbf5962e99d1fdba539a7bf01f4d214a793406838620f83a7a30"
        && applied.checksum == "1446dd375a1212854cfd97e1788e8af5e4322ca8804c2f13e5d0592696ca72d5"
}

// These exact baseline/index revisions retain their historical records.
// The current checksums are pinned too, so future edits are not accepted
// automatically. Columns removed from 001 belong to 011/020. Existing tables
// and indexes are left unchanged; index-size repairs are deployment-controlled.
pub(super) fn is_legacy_human_input_index_record(
    plan: &MysqlMigrationPlan,
    applied: &AppliedMysqlMigration,
) -> bool {
    if applied.version != i64::from(plan.version) || applied.dialect != "mysql"
        || applied.name != plan.name
    {
        return false;
    }
    matches!(
        (plan.version, plan.name.as_str(), plan.checksum.as_str(), applied.checksum.as_str()),
        (1, "init_schema",
            "a7f351ed88f95eb233e535f5fda9226a161fea5fc2af84d97ff2e2593a57a1d3",
            "b3de64c97b982a735230f6c55e966e4404eb509d70a0b7fd8f11dfa43e3452a7")
        | (8, "human_input_im_requests",
            "efc4dc1b457f7ce1f20c78394d1af4b1ca2af7bee963c8cff4f4587660728c96",
            "0e10c711afc436cf59d2393e3d5c88b9c24e73be72f4e984044840e6f798ebd5")
    )
}

// Explicit syntax-only corrections authorized for the archived historical SQL.
// Pin BOTH checksums: neither unknown history nor future file edits are accepted.
// (version, name, current checksum, archived checksum)
pub(super) const MYSQL_SYNTAX_REVISIONS: &[(u16, &str, &str, &str)] = &[
    (2, "add_owner_bot_id",
        "4190aed200a1cf880321bec17ca50ca2835822a90e03df234d1f98ae2d80d588",
        "b0ee5d777bf79f7c04e676ea61cac4553e0c0be1db3fb3bc2849978104f2ffec"),
    (7, "add_human_input_runtime",
        "2a1685ae578fdfe06401321107dab9007266fb367495cae03fbbc662cdfac69c",
        "4cea1e1ff6db55afa1ac5c7b10823c57f4876c20b033703f98940eb25e4ee19c"),
    (11, "group_participant_tags",
        "41e0f84544b1fdc53f840af30e43dc108dc4408c91ee0ceca1e9011e591ae0b1",
        "3f8148d618395fd2b45312c08287422d4e3b8fdc17587e29f5c80a55a3962053"),
    (13, "add_bot_task_modes",
        "956f7cb936e293feb98281d86d78c978432c6c2ed0a75a4c766dc381dde353b3",
        "fddb6f03977b313c6f5d1bed1ad4a735fb1c439f1b35c0a4436372a90dc1ad3e"),
    (15, "add_bot_internal_attributes",
        "b65ac46e25683050fd34c791f2223f7bbd3de59e359a70907579eabec1e48ec8",
        "247e163a9fd7c4b4c0e023757f72a978857722f9ea6eebee5dc607dbfae44060"),
    (17, "state_machine_rerun_lineage",
        "8128dedd4f597c00e8b290cc2046e8417ce40e41a7e75b993080370b3d1b393c",
        "942f9d52fd2438bfe65badc561c7d0d840d2ce46d164268cb5d60199c258dfd1"),
    (18, "one_shot_opening_message_override",
        "1e0a66ad71d6dd5cf98f0b180401dfdeb6e6e2e5984fc690bd67904922ab533d",
        "57b4534262cd9a30f42e5eeda7cc5953a3c56fc731d3d75c0a540c4d4b98862a"),
    (20, "human_participant_message_visibility",
        "24df88c5a34c7f1c547820b8b4483f1dabedd1373a158dc1bbf2e262ee0c60d1",
        "9423d10481b072df738befc9e8987a70808beba3f199921ee60c8b7463448e8c"),
];

pub(super) fn is_legacy_mysql_syntax_record(plan: &MysqlMigrationPlan, applied: &AppliedMysqlMigration) -> bool {
    applied.version == i64::from(plan.version)
        && applied.dialect == "mysql"
        && applied.name == plan.name
        && MYSQL_SYNTAX_REVISIONS.iter().any(|&(version, name, current, archived)| {
            plan.version == version && plan.name == name
                && plan.checksum == current && applied.checksum == archived
        })
}

pub(super) fn format_mysql_check_report(report: &MysqlMigrationCheckReport) -> String {
    let mut output = format!(
        "MySQL/OceanBase migration check ok\ndatasource={}\ncurrent_version={}\ntarget_version={}\napplied_versions={}\npending_versions={}",
        report.datasource,
        format_version(report.current_version),
        report
            .target_version
            .map(|version| version.to_string())
            .unwrap_or_else(|| "<none>".to_string()),
        report.applied_versions.len(),
        report.pending_versions.len()
    );
    if !report.ignored_extra_versions.is_empty() {
        output.push_str("\nignored_extra_versions=");
        output.push_str(
            &report
                .ignored_extra_versions
                .iter()
                .map(|version| format!("{version:03}"))
                .collect::<Vec<_>>()
                .join(","),
        );
    }
    for plan in &report.pending_versions {
        output.push_str(&format!(
            "\n- {:03} {} checksum={}",
            plan.version, plan.name, plan.checksum
        ));
    }
    output
}

// PR #3708 F2 explicitly corrects 043's PAD SPACE regression. Preserve the
// exact historical record; migration 044 repairs its schema. Pin both bodies,
// never accept arbitrary historical checksums or silently rewrite history.
pub(super) fn is_legacy_actor_identity_record(
    plan: &MysqlMigrationPlan, applied: &AppliedMysqlMigration,
) -> bool {
    plan.version == 43 && applied.version == 43 && applied.dialect == "mysql"
        && plan.name == "actor_identity_collation" && applied.name == plan.name
        && plan.checksum == "6552917207bee98cdac987e518b506aa568eef08566320db4caedb3d7cffcc79"
        && applied.checksum == "6ee7a645bbf340b5ca71fa3a3ae21e64961f0925766f4c14edd0fb6f50204c24"
}

// Explicit OceanBase generated-column correction for 036. Accept only the
// archived/current pair; skip recorded DDL without changing its history or
// assuming that existing OceanBase schema has been repaired. See
// migrations/reconciliation/bot-authority-generated-columns.md.
pub(super) fn is_legacy_bot_authority_record(
    plan: &MysqlMigrationPlan, applied: &AppliedMysqlMigration,
) -> bool {
    plan.version == 36 && applied.version == 36 && applied.dialect == "mysql"
        && plan.name == "bot_authority" && applied.name == plan.name
        && plan.checksum == "70eb337d39d104395792534dfc91f6bfca9a1b23cf98ce7e90e41788a3d83571"
        && applied.checksum == "d8f1487e6d0e2d9e28f12e354637dff6a36d7b05e23f8a6e2641162d8c4227ec"
}

// A deployed 038 keeps its history. Fresh databases record the no-op file's own checksum.
fn is_retired_task_lookup_record(plan: &MysqlMigrationPlan, applied: &AppliedMysqlMigration) -> bool {
    plan.version == 38 && applied.version == 38 && applied.dialect == "mysql"
        && plan.name == "task_handle_lookup" && applied.name == plan.name
        && plan.checksum == "cd6fdc6660298243ebe099ef50a760d1a73ae3eed180d80b03fbee29d0defb25"
        && applied.checksum == "692edab68bcc9c299a79c8878ae15c3b7f40785b64cd466f233d2660742065e3"
}
