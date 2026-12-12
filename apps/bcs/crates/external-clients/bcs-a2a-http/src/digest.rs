//! Digest helpers for the built-in wire clients.
pub use bcs_a2a_client_support::digest::*;

pub(crate) fn classify_reqwest_error(error: &reqwest::Error) -> (&'static str, &'static str) {
    if error.is_timeout() {
        (RESULT_TIMEOUT, "TIMEOUT")
    } else if error.is_connect() {
        (RESULT_TRANSPORT_ERROR, "CONNECT_ERROR")
    } else {
        (RESULT_TRANSPORT_ERROR, "TRANSPORT_ERROR")
    }
}
