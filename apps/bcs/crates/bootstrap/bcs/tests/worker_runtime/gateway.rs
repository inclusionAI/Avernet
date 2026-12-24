//! Explicit memory-only Gateway/Worker assembly for the external process story.
use super::{assembly::Host, workload};
use async_trait::async_trait;
use bcs_dist_model::*;
use bcs_service_api::{
    application::{
        dist_gateway::GatewayCaller,
        principal::{BotActor, CallerContext},
    },
    port::dist_agent::*,
};
use std::sync::Arc;
struct Groups;
#[async_trait]
impl DistSessionDirectoryPort for Groups {
    async fn authorize(&self, _: &TaskScope, _: &SessionTarget) -> Result<(), DirectoryError> {
        Ok(())
    }
    async fn resolve(
        &self,
        _: &TaskScope,
        target: &SessionTarget,
    ) -> Result<FrozenSessionProposal, DirectoryError> {
        let s = workload::specification(Sid("s0001.template".into()));
        Ok(FrozenSessionProposal {
            external_session: None,
            target: target.clone(),
            mode_envelope: s.mode_envelope,
            authorized_agents: s.authorized_agents,
            limits: s.limits,
        })
    }

}
impl Host {
    pub fn gateway_core(&self) -> anyhow::Result<bcs_dist_gateway::DistGatewayCore> {
        use bcs_dist_store::inbox::{Clock, SystemClock};
        let admission = bcs_dist_worker::WorkerTaskAdmission::new(
            self.inbox.clone(),
            Arc::new(|| SystemClock.now()),
        );
        let feed = self.feed.as_ref().clone().with_follow_budget(self.gateway_followers.clone())?;
        let output = bcs_dist_worker::WorkerOutputReader::new(
            Arc::new(feed),
            self.archive.clone(),
            Arc::new(bcs_dist_a2a_output::A2aOutputAdapter),
        );
        Ok(bcs_dist_gateway::DistGatewayCore::new(
            Arc::new(admission),
            Arc::new(output),
            self.coordination.clone(),
        ).with_admission_observer(|receipt| {
            tracing::debug!(target: "bcs_gateway", tid = %receipt.tid.0, "task admitted");
        }))
    }

    pub async fn gateway_listen(&self) -> anyhow::Result<String> {
        let gateway = bcs_app_dist_gateway::DistGateway::new(
            Arc::new(self.gateway_core()?),
            Arc::new(Groups),
            bcs_app_dist_gateway::DistGatewayConfig::new(2),
        )?;
        let caller = GatewayCaller {
            tenant: workload::scope().tenant,
            caller: CallerContext::Bot(BotActor {
                bot_uuid: "gateway-story".into(),
            }),
        };
        let router = bcs_dist_gateway_http::router(
            Arc::new(gateway),
            bcs_dist_gateway_http::GatewayHttpConfig::new("http://127.0.0.1"),
        )
        .layer(axum::extract::Extension(caller));
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await?;
        let address = listener.local_addr()?;
        tokio::spawn(async move {
            if let Err(error) = axum::serve(listener, router).await {
                tracing::error!(%error,"test Gateway listener failed");
            }
        });
        Ok(format!("http://{address}/a2a/gateway-story"))
    }
}
