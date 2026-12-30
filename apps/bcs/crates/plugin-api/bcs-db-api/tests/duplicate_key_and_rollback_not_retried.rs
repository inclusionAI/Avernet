//! A duplicate-key violation and a failure surfaced by an explicit
//! `rollback` describe states that must never be auto-replayed, so they are
//! excluded from the lock-wait retry set even when a foreign access layer
//! embeds the 1205/1213 code inside the message text.
use bcs_db_api::DbError;

#[test]
fn duplicate_key_with_embedded_lock_conflict_in_key_value_is_not_retryable() {
    // A foreign access layer may pass the 1205/1213 code embedded inside the
    // *key value* of a 1062 duplicate-key message (a caller-chosen idempotency
    // or unique key value such as `foo-deadlock-1213`). Such a message would
    // satisfy the 1213 branch's `1213` + `deadlock` substrings, which would
    // let the replay helper re-issue the INSERT and double-write. The
    // duplicate-key shape must take precedence and never be retried.
    let cases = [
        "ERROR 1062 (23000): Duplicate entry 'foo-deadlock-1213-bar' for key 'PRIMARY'",
        "ERROR 1062 (23000): Duplicate entry 'foo-1205-Lock wait timeout' for key 'group_send'",
    ];
    for msg in cases {
        let err = DbError::Backend(msg.to_string());
        assert!(err.is_duplicate_key(), "should still be a duplicate key: {msg}");
        assert!(
            !err.is_lock_wait_timeout(),
            "duplicate-key must never be classified as a retryable lock wait: {msg}"
        );
    }
}

#[test]
fn rollback_failure_text_is_never_retried() {
    // A failure surfaced by an explicit `rollback` (the rollback statement
    // itself hit a lock conflict, or the manager reported an end-state-unknown
    // `rollback also failed`) describes an outcome that is unknown, so it must
    // never be auto-replayed even when it embeds the 1205/1213 + `Lock wait
    // timeout` / `deadlock` wording.
    let cases = [
        "rollback mysql transaction: ERROR 1213 (40001): Deadlock found when trying to get lock; try restarting transaction",
        "rollback mysql transaction: ERROR HY000 (1205): Lock wait timeout exceeded; try restarting transaction",
        "mysql transaction end state unknown; rollback also failed: ERROR 1213 (40001): Deadlock found when trying to get lock",
    ];
    for msg in cases {
        assert!(
            !DbError::Backend(msg.to_string()).is_lock_wait_timeout(),
            "rollback-context failure must never be replayed: {msg}"
        );
    }
}

#[test]
fn foreign_access_layer_commit_failure_text_is_never_retried() {
    // A foreign access layer surfaces an unknown-outcome commit-phase 1205/1213
    // as `Failed to commit transaction` (distinct from the bundled plugin's
    // `commit mysql transaction`/`commit transaction failed`). A commit failure
    // leaves the outcome unknown, so it must never be auto-replayed even when
    // the message embeds the lock-wait or deadlock wording.
    let cases = [
        "Failed to commit transaction: ERROR HY000 (1205): Lock wait timeout exceeded; try restarting transaction",
        "Failed to commit transaction: ERROR 1213 (40001): Deadlock found when trying to get lock",
        "nested: Failed to commit transaction: ERROR 1205 (HY000): Lock wait timeout exceeded",
    ];
    for msg in cases {
        assert!(
            !DbError::Backend(msg.to_string()).is_lock_wait_timeout(),
            "foreign commit-failure text must never be replayed: {msg}"
        );
    }
}
