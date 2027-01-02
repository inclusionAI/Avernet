//! Adversarial `ERROR <plain word> (<code>): <lock-wait/deadlock wording>`
//! messages must not surface the bare parenthesised code into the bounded
//! lock-wait replay budget. The structured MySQL server-error-code parser
//! only accepts an SQLSTATE shape (exactly 5 characters with at least one
//! digit) opposite the 4-digit code, so a plain word without a SQLSTATE
//! class digit on the other side is rejected and the canonical lock-wait
//! wording alone cannot force a non-coded error into the retry set.
use bcs_db_api::DbError;

#[test]
fn non_sqlstate_token_adjoining_paren_code_is_not_retried() {
    // A plain prefix word (`retry` / `Quand`) has no SQLSTATE class digit, so
    // the parser declines to surface the bare parenthesised 4-digit code,
    // and the lock-wait predicate stays false even with the canonical
    // `Lock wait timeout` / `Deadlock` wording present.
    let cases = [
        "tx.error: ERROR retry (1205): Lock wait timeout exceeded",
        "ERROR Quand (1205): Deadlock found when trying to get lock",
        "ERROR retry (1205): Lock wait timeout exceeded; try restarting transaction",
    ];
    for msg in cases {
        assert!(
            !DbError::Backend(msg.to_string()).is_lock_wait_timeout(),
            "a non-SQLSTATE token must not yield a retryable lock wait: {msg}"
        );
    }
}
