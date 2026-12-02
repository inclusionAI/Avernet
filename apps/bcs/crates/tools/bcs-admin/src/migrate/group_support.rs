use super::*;

// MySQL commits ALTER separately. With group writers quiesced during upgrade,
// a retry after ALTER verifies the column and resumes the data transaction.
pub(super) async fn apply_group_support(
    db: &dyn DbPlugin,
    plan: &MysqlMigrationPlan,
    sql: &[String],
) -> Result<()> {
    use bcs_db_api::DbTransactionStep::Execute;
    let [add_column, backfill] = sql else {
        bail!("unexpected group_support_a2a migration")
    };
    let previous = load_applied_mysql_migrations(db)
        .await?
        .into_iter()
        .find(|row| row.version == 55);
    if let Some(old) = &previous {
        anyhow::ensure!(
            is_retained_preview(old),
            "unknown MySQL 055 migration identity"
        );
    }
    let rows = db.query(DbStatement::new("SELECT LOWER(COLUMN_TYPE) AS kind, IS_NULLABLE AS nullable, COLUMN_DEFAULT AS default_value FROM information_schema.columns WHERE table_schema=DATABASE() AND table_name='bcs_groups' AND column_name='support_a2a'")).await?;
    if let Some(row) = rows.first() {
        anyhow::ensure!(
            db_get_column::<String>(row, "kind")? == "tinyint(1)"
                && db_get_column::<String>(row, "nullable")? == "NO"
                && db_get_column::<String>(row, "default_value")? == "0",
            "incompatible bcs_groups.support_a2a"
        );
    } else {
        anyhow::ensure!(previous.is_none(), "missing column from recorded MySQL 055");
        db.execute(DbStatement::new(add_column)).await?;
    }
    let mut steps = vec![];
    if previous.is_none() {
        steps.push(Execute(DbStatement::new(backfill)));
    }
    steps.push(Execute(DbStatement::with_params(
        "INSERT INTO bcs_schema_migrations (version, name, dialect, checksum) VALUES (?, ?, 'mysql', ?)",
        vec![DbValue::from(i64::from(plan.version)), DbValue::from(plan.name.as_str()), DbValue::from(plan.checksum.as_str())],
    )));
    db.transaction(steps).await?;
    Ok(())
}
