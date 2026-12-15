//! Downstream plugins may exhaustively match both public parameter variants.
use bcs_db_api::DbTransactionParam;

#[test]
fn existing_plugin_matches_remain_exhaustive() {
    let references_step = |param| match param {
        DbTransactionParam::Value(_) => None,
        DbTransactionParam::QueryResult { step_index, .. } => Some(step_index),
    };
    assert_eq!(references_step(DbTransactionParam::value(42_i64)), None);
    assert_eq!(references_step(DbTransactionParam::query_result(3, 0, "id")), Some(3));
}
