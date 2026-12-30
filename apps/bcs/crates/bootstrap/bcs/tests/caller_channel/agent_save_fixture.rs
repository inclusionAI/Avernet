//! A fixed verdict for one companion process. HTTP inputs cannot select the verdict.
use std::sync::Arc;

use bcs::server::{AgentBeforeSaveFactory, AgentBeforeSaveRegistration};
use bcs_service_api::port::agent_before_save_hook::{
    AGENT_REGISTRATION_RISK, AgentBeforeSaveHook, AgentSaveContext, HookDecision,
};

#[derive(Clone, Copy, clap::ValueEnum)]
pub(super) enum MockAgentBeforeSaveHook {
    Allow,
    Reject,
    Timeout,
    Panic,
    InvalidResponse,
}

impl MockAgentBeforeSaveHook {
    pub(super) fn factory(self) -> AgentBeforeSaveFactory {
        Arc::new(move |_, _| {
            Box::pin(async move {
                Some(AgentBeforeSaveRegistration {
                    hook: Arc::new(self),
                    lifecycle: None,
                })
            })
        })
    }
}

#[async_trait::async_trait]
impl AgentBeforeSaveHook for MockAgentBeforeSaveHook {
    async fn before_save(&self, ctx: &AgentSaveContext<'_>) -> HookDecision {
        // Let the story distinguish a real fail-open from a skipped hook.
        eprintln!(
            "agent-save-e2e {} {} {} {}",
            ctx.trigger_type.as_str(),
            ctx.base_revision,
            ctx.candidate.revision,
            ctx.request_id,
        );
        match self {
            Self::Allow => HookDecision::Allow,
            Self::Reject => HookDecision::Reject {
                public_code: AGENT_REGISTRATION_RISK.into(),
                request_id: ctx.request_id.into(),
            },
            Self::Timeout => std::future::pending().await,
            Self::Panic => panic!("synthetic agent admission failure"),
            Self::InvalidResponse => HookDecision::Reject {
                public_code: AGENT_REGISTRATION_RISK.into(),
                request_id: "different-submission".into(),
            },
        }
    }
}
