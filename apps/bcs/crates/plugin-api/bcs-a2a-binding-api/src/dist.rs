use async_trait::async_trait;
use bcs_dist_model::AgentId;
use bcs_service_api::types::a2a_bot::A2aInterface;

#[derive(Clone)]
pub struct ResolvedAgent {
    pub interface: A2aInterface,
    pub bearer: Option<String>,
    pub extensions: Vec<String>,
    pub required_extensions: Vec<String>,
}

impl std::fmt::Debug for ResolvedAgent {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter.debug_struct("ResolvedAgent")
            .field("interface", &self.interface)
            .field("bearer", &self.bearer.as_ref().map(|_| "<redacted>"))
            .field("extensions", &self.extensions)
            .finish()
    }
}

#[async_trait]
pub trait DistAgentResolver: Send + Sync {
    async fn resolve(&self, target: &AgentId) -> Result<ResolvedAgent, String>;
}
