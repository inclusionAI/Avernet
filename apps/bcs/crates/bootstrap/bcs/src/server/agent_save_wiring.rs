//! Defer extension construction until the host's storage and leadership are available.
use super::{LeaderElectionPort, LifecycleOrchestrator, ServiceLifecycle};
use bcs_db_api::DbPlugin;
use bcs_service_api::port::agent_before_save_hook::AgentBeforeSaveHook;
use futures::{FutureExt, future::BoxFuture};
use std::{panic::AssertUnwindSafe, sync::Arc};
use tokio::sync::Mutex;

pub struct AgentBeforeSaveRegistration {
    pub hook: Arc<dyn AgentBeforeSaveHook>,
    pub lifecycle: Option<Arc<dyn ServiceLifecycle>>,
}

/// A host may decline installation (for example, on an incompatible schema).
/// No SQL, credentials or private service types cross the admission interface.
pub type AgentBeforeSaveFactory = Arc<
    dyn Fn(
            Arc<dyn DbPlugin>,
            Arc<dyn LeaderElectionPort>,
        ) -> BoxFuture<'static, Option<AgentBeforeSaveRegistration>>
        + Send
        + Sync,
>;

pub(super) async fn install(
    factory: Option<&AgentBeforeSaveFactory>,
    db: &Arc<dyn DbPlugin>,
    leader: &Arc<dyn LeaderElectionPort>,
    lifecycle: &Mutex<LifecycleOrchestrator>,
) -> Option<Arc<dyn AgentBeforeSaveHook>> {
    let factory = factory?;
    let init = async { factory(db.clone(), leader.clone()).await };
    match AssertUnwindSafe(init).catch_unwind().await {
        Ok(Some(registration)) => {
            if let Some(service) = registration.lifecycle {
                lifecycle
                    .lock()
                    .await
                    .register("agent_before_save", service);
            }
            Some(registration.hook)
        }
        Ok(None) => None,
        Err(_) => {
            tracing::error!(
                "Agent admission extension initialization failed, continuing without it"
            );
            None
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use async_trait::async_trait;
    use bcs_service_api::{
        lifecycle::LifecycleError,
        port::agent_before_save_hook::{AgentSaveContext, HookDecision},
    };
    use std::sync::atomic::{AtomicBool, Ordering};

    #[derive(Default)]
    struct Probe(AtomicBool);

    #[async_trait]
    impl AgentBeforeSaveHook for Probe {
        async fn before_save(&self, _: &AgentSaveContext<'_>) -> HookDecision {
            HookDecision::Allow
        }
    }

    #[async_trait]
    impl ServiceLifecycle for Probe {
        async fn initialize(&self) -> Result<(), LifecycleError> {
            self.0.store(true, Ordering::SeqCst);
            Ok(())
        }
        async fn shutdown(&self) -> Result<(), LifecycleError> {
            self.0.store(false, Ordering::SeqCst);
            Ok(())
        }
    }

    #[tokio::test]
    async fn extension_is_optional_and_shares_the_server_lifecycle()
    -> Result<(), Box<dyn std::error::Error>> {
        let db = crate::InfrastructurePlugins::local_for_tests()
            .db()
            .ok_or("missing local DB")?;
        let (leader, lifecycle) =
            super::super::lifecycle_wiring::create_standalone_leader_lifecycle();
        let empty = crate::BcsServerExtensions::default();
        assert!(
            install(
                empty.agent_before_save_hook.as_ref(),
                &db,
                &leader,
                &lifecycle
            )
            .await
            .is_none()
        );
        let broken: AgentBeforeSaveFactory = Arc::new(|_, _| panic!("test initialization error"));
        assert!(
            install(Some(&broken), &db, &leader, &lifecycle)
                .await
                .is_none()
        );
        let probe = Arc::new(Probe::default());
        let extension = probe.clone();
        let factory: AgentBeforeSaveFactory = Arc::new(move |_, _| {
            let module = extension.clone();
            Box::pin(async move {
                Some(AgentBeforeSaveRegistration {
                    hook: module.clone(),
                    lifecycle: Some(module),
                })
            })
        });
        assert!(
            install(Some(&factory), &db, &leader, &lifecycle)
                .await
                .is_some()
        );
        let mut host = lifecycle.lock().await;
        host.initialize_all().await?;
        assert!(probe.0.load(Ordering::SeqCst));
        host.shutdown_all().await?;
        assert!(!probe.0.load(Ordering::SeqCst));
        Ok(())
    }
}
