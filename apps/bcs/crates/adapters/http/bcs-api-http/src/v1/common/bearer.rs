//! Strict Bearer header parsing shared by self-authenticating V1 adapters.
use axum::http::HeaderMap;
use bcs_service_api::application::v1::ApplicationError;

pub(crate) fn bearer_token(headers: &HeaderMap) -> Result<&str, ApplicationError> {
    let mut values = headers.get_all(axum::http::header::AUTHORIZATION).iter();
    let value = values.next().and_then(|v| v.to_str().ok())
        .ok_or(ApplicationError::Unauthenticated)?;
    if values.next().is_some() {
        return Err(ApplicationError::Unauthenticated);
    }
    let (scheme, token) = value.split_once(' ').ok_or(ApplicationError::Unauthenticated)?;
    if !scheme.eq_ignore_ascii_case("Bearer") || token.is_empty()
        || token.bytes().any(|b| b.is_ascii_whitespace() || b == b',')
    {
        return Err(ApplicationError::Unauthenticated);
    }
    Ok(token)
}

