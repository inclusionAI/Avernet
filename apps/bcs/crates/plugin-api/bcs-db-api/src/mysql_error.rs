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
    let mut from = 0usize;
    while let Some(rel) = lower[from..].find("error") {
        let start = from + rel + "error".len();
        let tail = msg[start..]
            .trim_start_matches(|c: char| !c.is_ascii_alphanumeric());
        if let Some(code) = code_then_sqlstate(tail).or_else(|| sqlstate_then_code(tail)) {
            return Some(code);
        }
        from = from + rel + "error".len();
    }
    None
}

/// Form A: `<code> (<sqlstate>)` -> code, e.g. `1205 (HY000)`.
fn code_then_sqlstate(tail: &str) -> Option<u32> {
    let digits_end = tail.find(|c: char| !c.is_ascii_digit())?;
    let code = &tail[..digits_end];
    if code.len() != 4 {
        return None;
    }
    let rest = tail[digits_end..].trim_start();
    let inner = rest.strip_prefix('(')?;
    let close = inner.find(')')?;
    let sqlstate = inner[..close].trim();
    if sqlstate.is_empty() || !sqlstate.chars().all(|c| c.is_ascii_alphanumeric()) {
        return None;
    }
    code.parse().ok()
}

/// Form B: `<sqlstate> (<code>)` -> code, e.g. `HY000 (1205)`.
fn sqlstate_then_code(tail: &str) -> Option<u32> {
    let name_end = tail.find(|c: char| !c.is_ascii_alphanumeric())?;
    let sqlstate = &tail[..name_end];
    if sqlstate.is_empty() {
        return None;
    }
    let rest = tail[name_end..].trim_start();
    let inner = rest.strip_prefix('(')?;
    let close = inner.find(')')?;
    let code = inner[..close].trim();
    if code.len() != 4 || !code.chars().all(|c| c.is_ascii_digit()) {
        return None;
    }
    code.parse().ok()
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
        assert_eq!(mysql_server_error_code("Query OK, 1205 rows affected"), None);
        assert_eq!(
            mysql_server_error_code("db access layer: bad handshake, code 1205 not relevant"),
            None,
        );
        assert_eq!(mysql_server_error_code("no driver header at all"), None);
        assert_eq!(mysql_server_error_code(""), None);
    }
}
