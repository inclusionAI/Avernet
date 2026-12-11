//! Synthetic deployment plugin linked only into the test-utils server.
//! The peer is a real local HTTP server; all BCS work enters through HTTP/WS.
use std::{sync::Arc, time::Duration};
use a2a_e2e_sdk as a2a;
use bcs_a2a_binding_api::{Binding, Client, Events, Registry};
use futures::{StreamExt, stream};
use serde::{Serialize, de::DeserializeOwned};
use serde_json::Value;

pub fn install(url: String) -> anyhow::Result<()> {
    let parsed = reqwest_e2e::Url::parse(&url)?;
    anyhow::ensure!(parsed.scheme()=="http" && parsed.host_str()==Some("127.0.0.1")
        && parsed.port().is_some() && parsed.path()=="/a2a" && parsed.username().is_empty()
        && parsed.password().is_none() && parsed.query().is_none() && parsed.fragment().is_none(), "local fixture endpoint required");
    let registry=Registry::new(vec![Arc::new(LocalBinding(url))]).map_err(anyhow::Error::msg)?;
    bcs_a2a_binding_api::install(registry).map_err(anyhow::Error::msg)
}

struct LocalBinding(String);
impl Binding for LocalBinding {
    fn name(&self)->&str { "LOCAL_EXAMPLE" }
    fn resolve(&self, declaration:&Value, _:bool)->Result<String,String> {
        if declaration.get("target").and_then(Value::as_str)!=Some("echo") || declaration.get("url").is_some() {
            return Err("UNKNOWN_TARGET".into());
        }
        Ok("echo".into())
    }
    fn fingerprint(&self,key:&str)->Result<String,String> {
        if key!="echo" {return Err("UNKNOWN_TARGET".into());}
        Ok(self.0.clone())
    }
    fn client(&self,key:&str,tenant:Option<&str>,bearer:Option<&str>,extensions:&str,timeout:Duration)->Result<Arc<dyn Client>,String> {
        self.fingerprint(key)?;
        let mut headers=reqwest_e2e::header::HeaderMap::new();
        if let Some(bearer)=bearer {
            let mut value=reqwest_e2e::header::HeaderValue::from_str(&format!("Bearer {bearer}")).map_err(|_|"INVALID_CREDENTIAL")?;
            value.set_sensitive(true);headers.insert("authorization",value);
        }
        if !extensions.is_empty() {headers.insert("a2a-extensions",extensions.parse().map_err(|_|"INVALID_EXTENSION")?);}
        let http=reqwest_e2e::Client::builder().no_proxy().redirect(reqwest_e2e::redirect::Policy::none())
            .default_headers(headers).timeout(timeout).build().map_err(|_|"CLIENT_UNAVAILABLE")?;
        Ok(Arc::new(LocalClient { http, base_url: self.0.trim_end_matches('/').to_owned(), tenant: tenant.map(str::to_owned) }))
    }
}

struct LocalClient {
    http: reqwest_e2e::Client,
    base_url: String,
    tenant: Option<String>,
}

impl LocalClient {
    async fn post_json<T: Serialize, R: DeserializeOwned>(&self, path: &str, body: &T) -> Result<R, a2a::A2AError> {
        let resp = self.http.post(format!("{}{path}", self.base_url)).header("A2A-Version", "1.0").json(body).send().await
            .map_err(|_| a2a::A2AError::internal("local A2A HTTP request failed"))?;
        if !resp.status().is_success() {
            return Err(a2a::A2AError::internal(format!("A2A HTTP {}", resp.status().as_u16())));
        }
        resp.json().await.map_err(|_| a2a::A2AError::invalid_agent_response())
    }

    async fn post_stream<T: Serialize>(&self, path: &str, body: &T) -> Result<Events, a2a::A2AError> {
        let resp = self.http.post(format!("{}{path}", self.base_url)).header("A2A-Version", "1.0").json(body).send().await
            .map_err(|_| a2a::A2AError::internal("local A2A HTTP stream failed"))?;
        if !resp.status().is_success() {
            return Err(a2a::A2AError::internal(format!("A2A HTTP {}", resp.status().as_u16())));
        }
        let body_text = resp.text().await.map_err(|_| a2a::A2AError::internal("local A2A stream body failed"))?;
        let mut items = Vec::new();
        for block in body_text.replace("\r\n", "\n").split("\n\n") {
            let data: Vec<&str> = block.lines().filter_map(|l| l.strip_prefix("data:")).map(|l| l.strip_prefix(' ').unwrap_or(l)).collect();
            if !data.is_empty() {
                let parsed = serde_json::from_str::<a2a::StreamResponse>(&data.join("\n"))
                    .map_err(|_| a2a::A2AError::invalid_agent_response());
                items.push(parsed);
            }
        }
        Ok(stream::iter(items).boxed())
    }
}

#[async_trait::async_trait]
impl Client for LocalClient {
    async fn send_message(&self, r: &a2a::SendMessageRequest) -> Result<a2a::SendMessageResponse, a2a::A2AError> {
        self.post_json("/message:send", r).await
    }
    async fn send_streaming_message(&self, r: &a2a::SendMessageRequest) -> Result<Events, a2a::A2AError> {
        self.post_stream("/message:stream", r).await
    }
    async fn get_task(&self, r: &a2a::GetTaskRequest) -> Result<a2a::Task, a2a::A2AError> {
        let mut req = self.http.get(format!("{}/tasks/{}", self.base_url, r.id)).header("A2A-Version", "1.0");
        if let Some(tenant) = &self.tenant { req = req.query(&[("tenant", tenant)]); }
        let resp = req.send().await.map_err(|_| a2a::A2AError::internal("local A2A get_task failed"))?;
        if !resp.status().is_success() { return Err(a2a::A2AError::internal(format!("A2A HTTP {}", resp.status().as_u16()))); }
        resp.json().await.map_err(|_| a2a::A2AError::invalid_agent_response())
    }
    async fn cancel_task(&self, r: &a2a::CancelTaskRequest) -> Result<a2a::Task, a2a::A2AError> {
        self.post_json(&format!("/tasks/{}:cancel", r.id), r).await
    }
    async fn subscribe_to_task(&self, r: &a2a::SubscribeToTaskRequest) -> Result<Events, a2a::A2AError> {
        self.post_stream(&format!("/tasks/{}:subscribe", r.id), r).await
    }
}
