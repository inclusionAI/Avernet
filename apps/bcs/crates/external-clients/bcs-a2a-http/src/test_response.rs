pub use bcs_a2a_client_support::test_response::{Diagnostic, SensitiveRequestValues};

pub(crate) fn from_response(response: &mut reqwest::Response, content_type: &'static str) -> Option<Diagnostic> {
    let sensitive = response.extensions_mut().remove::<SensitiveRequestValues>()?;
    Some(Diagnostic::new(sensitive, response.status().as_u16(), content_type, response.content_length()))
}
