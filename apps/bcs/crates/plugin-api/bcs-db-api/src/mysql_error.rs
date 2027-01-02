//! Structured extraction of the MySQL server error code from raw backend
//! text. Kept in its own module so `lib.rs` does not regress the repo's
//! 1000-line single-file ceiling.

/// Extract the 4-digit MySQL server error code from a raw backend message
/// in its canonical driver header shapes:
///   * `ERROR 1205 (HY000): ...`  (code first, SQLSTATE in parens)
///   * `ERROR HY000 (1205): ...`  (SQLSTATE first, code in parens)
///
/// Returns the code only when it sits inside this header, so a stray
/// numeral (a row count, a duration, an identifier) cannot be mistaken for
/// a server error code and cannot push a non-retryable failure into the
/// bounded lock-wait replay budget. Foreign access layers that report
/// structurally as [`crate::DbError::LockWaitTimeout`] bypass this fallback
/// entirely.
pub(crate) fn mysql_server_error_code(msg: &str) -> Option<u32> {
    let lower = msg.to_ascii_lowercase();
    let mut from = 0;
    loop {
        let rel = lower[from..].find("error")?;
        let body = msg[from + rel + 5..]
            .trim_start_matches(|c: char| !(c.is_ascii_alphanumeric() || c == '('));
        if let Some(code) = header_code(body) {
            return Some(code);
        }
        from += rel + 5;
    }
}

/// Parse one `ERROR <token> (<paren>):` header body. The first alphanumeric
/// token and the next parenthesised group are a 4-digit server error code
/// and an alphanumeric SQLSTATE in either order. Returns the 4-digit side
/// when the other side is a non-empty alphanumeric SQLSTATE.
fn header_code(body: &str) -> Option<u32> {
    let tok_end = body.find(|c: char| !(c.is_ascii_alphanumeric()))?;
    let inner = body[tok_end..].trim_start().strip_prefix('(')?;
    let (tok, paren) = (&body[..tok_end].trim(), inner[..inner.find(')')?].trim());
    let (four, id) = (
        |s: &str| s.len() == 4 && s.bytes().all(|b| b.is_ascii_digit()),
        |s: &str| !s.is_empty() && s.bytes().all(|b| b.is_ascii_alphanumeric()),
    );
    match (four(tok), four(paren)) {
        (true, _) if id(paren) => tok.parse().ok(),
        (_, true) if id(tok) => paren.parse().ok(),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::mysql_server_error_code;

    #[test]
    fn both_driver_header_forms_extract_the_code() {
        assert_eq!(
            mysql_server_error_code("ERROR 1205 (HY000): Lock wait timeout exceeded"),
            Some(1205)
        );
        assert_eq!(
            mysql_server_error_code("ERROR HY000 (1205): Lock wait timeout exceeded"),
            Some(1205)
        );
        assert_eq!(
            mysql_server_error_code("ERROR 1213 (40001): Deadlock found when trying to get lock"),
            Some(1213)
        );
    }

    #[test]
    fn wrapper_prefixes_scan_past_the_first_error_marker() {
        assert_eq!(
            mysql_server_error_code("db access layer: tx.error: ERROR HY000 (1205): ..."),
            Some(1205)
        );
    }

    #[test]
    fn stray_numerals_outside_a_header_yield_none() {
        assert_eq!(
            mysql_server_error_code("Query OK, 1205 rows affected"),
            None
        );
        assert_eq!(
            mysql_server_error_code("db access layer: bad handshake, code 1205 not relevant"),
            None,
        );
        assert_eq!(mysql_server_error_code("no driver header at all"), None);
        assert_eq!(mysql_server_error_code(""), None);
    }
}
