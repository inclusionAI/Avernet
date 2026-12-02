//! Test/companion host for the group transport contract. Never linked by the production host.
use super::group_test_sdk as a2a;
use async_trait::async_trait;
use bcs_a2a_binding_api::{
    Events,
    group_http::{GroupHttpPeer, GroupHttpRequest},
};
use serde_json::Value;

pub struct GroupTestPeer(pub reqwest_e2e::Client);

impl GroupTestPeer {
    async fn response(&self, request: GroupHttpRequest) -> Result<Vec<u8>, a2a::A2AError> {
        let req = reqwest_e2e::Request::try_from(request)
            .map_err(|_| a2a::A2AError::invalid_request("invalid test request"))?;
        let mut res = self
            .0
            .execute(req)
            .await
            .map_err(|_| a2a::A2AError::internal("group test transport failed"))?;
        let status = res.status();
        let mut body = Vec::new();
        while let Some(chunk) = res
            .chunk()
            .await
            .map_err(|_| a2a::A2AError::internal("group test response incomplete"))?
        {
            if body.len() + chunk.len() > 8 * 1024 * 1024 {
                return Err(a2a::A2AError::invalid_request(
                    "group test response too large",
                ));
            }
            body.extend_from_slice(&chunk);
        }
        if !status.is_success() {
            let value = serde_json::from_slice::<Value>(&body).unwrap_or(Value::Null);
            let details: Vec<a2a::TypedDetail> = value
                .pointer("/error/details")
                .and_then(Value::as_array)
                .into_iter()
                .flatten()
                .filter_map(|d| serde_json::from_value(d.clone()).ok())
                .collect();
            let code = details
                .iter()
                .filter(|d| d.type_url == "type.googleapis.com/google.rpc.ErrorInfo")
                .filter_map(|d| d.value.get("reason")?.as_str())
                .find_map(a2a::reason_to_error_code)
                .unwrap_or(a2a::error_code::INTERNAL_ERROR);
            return Err(
                a2a::A2AError::new(code, format!("A2A HTTP {status}")).with_details(details)
            );
        }
        Ok(body)
    }
}

#[async_trait]
impl GroupHttpPeer for GroupTestPeer {
    async fn unary(&self, request: GroupHttpRequest) -> Result<Value, a2a::A2AError> {
        serde_json::from_slice(&self.response(request).await?)
            .map_err(|_| a2a::A2AError::parse_error("invalid test response"))
    }
    async fn stream(&self, request: GroupHttpRequest) -> Result<Events, a2a::A2AError> {
        // The fixture serves finite responses. Live/long-lived SSE is the injected host's responsibility.
        let body = String::from_utf8(self.response(request).await?)
            .map_err(|_| a2a::A2AError::parse_error("invalid test stream"))?;
        let frames: Vec<_> = body
            .replace("\r\n", "\n")
            .split("\n\n")
            .filter_map(|frame| {
                let data = frame
                    .lines()
                    .filter_map(|line| line.strip_prefix("data:").map(str::trim_start))
                    .collect::<Vec<_>>()
                    .join("\n");
                (!data.is_empty()).then(|| {
                    serde_json::from_str(&data)
                        .map_err(|_| a2a::A2AError::parse_error("invalid test event"))
                })
            })
            .collect();
        Ok(Box::pin(futures::stream::iter(frames)))
    }
}
