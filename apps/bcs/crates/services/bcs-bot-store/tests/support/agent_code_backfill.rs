//! Execute the published SQL against both migrated schemas in isolated test databases.
use bcs_db_api::{DbPlugin, DbSqlFlavor, DbStatement, DbValue, db_get_column};

fn statements(step: u8, flavor: DbSqlFlavor) -> Vec<&'static str> {
    let dialect = match flavor {
        DbSqlFlavor::Mysql => "A",
        DbSqlFlavor::Sqlite => "B",
    };
    include_str!("../../../../../docs/agent-code-column-lookup-rollout.md")
        .split_once(&format!("### {step}{dialect}.")).unwrap().1
        .split_once("```sql").unwrap().1.split_once("```").unwrap().0
        .split(';').map(str::trim).filter(|sql| !sql.is_empty()).collect()
}

pub fn update(flavor: DbSqlFlavor) -> &'static str {
    statements(2, flavor)[1]
}

async fn check(db: &dyn DbPlugin, flavor: DbSqlFlavor, expected: [i64; 4]) {
    let sql = statements(1, flavor);
    let columns = ["residual_json_only_rows", "review_json_rows", "col_json_mismatch_rows", "bad_column_rows"];
    for ((query, column), count) in sql.iter().zip(columns).zip(expected) {
        let rows = db.query(DbStatement::new(*query)).await.unwrap();
        assert_eq!(rows[0].get_i64(column).unwrap(), Some(count), "{column}");
    }
    let index = db.query(DbStatement::new(sql[4])).await.unwrap();
    let column = if flavor == DbSqlFlavor::Mysql { "Column_name" } else { "name" };
    assert_eq!(index[0].get_string(column).unwrap().as_deref(), Some("agent_code"));
}

pub async fn verify(db: &dyn DbPlugin, flavor: DbSqlFlavor) {
    for (id, column, info) in [
        ("valid", None, r#"{"agent_code":"Legacy-A"}"#),
        ("empty", None, r#"{"agent_code":""}"#),
        ("missing", None, "{}"),
        ("json-null", None, r#"{"agent_code":null}"#),
        ("explicit-empty", Some(""), r#"{"agent_code":"older"}"#),
        ("review-null", None, r#"{"agent_code":"null"}"#),
        ("review-space", None, r#"{"agent_code":" \t\n　"}"#),
        ("review-type", None, r#"{"agent_code":42}"#),
        ("review-invalid", None, "{"),
        ("review-column-null", Some("null"), "{}"),
        ("review-column-space", Some(" \t　"), "{}"),
    ] {
        db.execute(DbStatement::with_params(
            "INSERT INTO bcs_bots (bot_uuid, name, env, agent_code, bot_info) VALUES (?, ?, 'test', ?, ?)",
            vec![format!("rollout-{id}").into(), id.into(), column.map(DbValue::from).unwrap_or(DbValue::Null), info.into()],
        )).await.unwrap();
    }
    check(db, flavor, [1, 4, 1, 2]).await;
    let preview = db.query(DbStatement::new(statements(2, flavor)[0])).await.unwrap();
    assert_eq!(preview.len(), 1);
    assert_eq!(db_get_column::<String>(&preview[0], "target_agent_code").unwrap(), "Legacy-A");
    for count in [1, 0] {
        let result = db.execute(DbStatement::new(update(flavor))).await.unwrap();
        assert_eq!(result.affected_rows, count);
    }
    check(db, flavor, [0, 4, 1, 2]).await;
    let valid = db.query(DbStatement::new(
        "SELECT agent_code FROM bcs_bots WHERE bot_uuid='rollout-valid'",
    )).await.unwrap();
    assert_eq!(valid[0].get_string("agent_code").unwrap().as_deref(), Some("Legacy-A"));
    let rows = db.query(DbStatement::new(
        "SELECT agent_code FROM bcs_bots WHERE bot_uuid='rollout-explicit-empty'",
    )).await.unwrap();
    assert_eq!(rows[0].get_string("agent_code").unwrap().as_deref(), Some(""));
    // Simulate manual confirmation that these fixtures have no identity.
    db.execute(DbStatement::new(
        "UPDATE bcs_bots SET agent_code=NULL, bot_info='{}' WHERE bot_uuid LIKE 'rollout-review-%'",
    )).await.unwrap();
    check(db, flavor, [0, 0, 1, 0]).await;
    db.execute(DbStatement::new("DELETE FROM bcs_bots WHERE bot_uuid LIKE 'rollout-%'")).await.unwrap();
}
