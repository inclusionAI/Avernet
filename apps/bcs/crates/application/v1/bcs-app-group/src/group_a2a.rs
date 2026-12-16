//! Group A2A call use case (group A2A publication spec §5).
//!
//! The call use case judges effective publication on the SAME T3 read
//! plane the public Card serves from, and only then hands the declared
//! caller and the (identity-free) operation to the execution seam. The
//! mounted seam for phase 1 is `UnconfiguredGroupExecution`: it holds no
//! identity store, performs no Store writes, owns no queue and no
//! downstream client, and refuses every legal call with the typed
//! `GROUP_EXECUTION_NOT_CONFIGURED` condition. Phase 2 replaces the seam
//! implementation, never this ordering or the wire contracts.

use bcs_service_api::application::group_a2a::{
    DeclaredCaller, GroupCallError, GroupCallService, GroupExecutionService, GroupOperation,
    GroupReply,
};
use bcs_service_api::application::group_publication::{GroupPublicationService, PublicationError};
use bcs_service_api::application::dist_gateway::GatewayError;

/// The typed BCS ErrorInfo reason for the unconfigured execution seam
/// (spec §5 matrix: 503 / UNAVAILABLE / GROUP_EXECUTION_NOT_CONFIGURED).
pub const GROUP_EXECUTION_NOT_CONFIGURED: &str = "GROUP_EXECUTION_NOT_CONFIGURED";

/// The phase-1 execution seam: nothing is configured, so a legal call on a
/// published group is refused with the typed unconfigured condition before
/// any Task, Session, Inbox or dedup record could be created.
pub struct UnconfiguredGroupExecution;

#[async_trait::async_trait]
impl GroupExecutionService for UnconfiguredGroupExecution {
    async fn execute(
        &self,
        _group: &str,
        _who: &DeclaredCaller,
        _operation: GroupOperation,
    ) -> Result<GroupReply, GatewayError> {
        Err(GatewayError::Unavailable {
            code: GROUP_EXECUTION_NOT_CONFIGURED.to_string(),
        })
    }
}

/// Composition of the publication read plane and the execution seam. The
/// caller declaration is transported verbatim to the seam and never
/// converted into an authenticated principal.
pub struct GroupCallServiceImpl {
    publication: std::sync::Arc<dyn GroupPublicationService>,
    execution: std::sync::Arc<dyn GroupExecutionService>,
}

impl GroupCallServiceImpl {
    pub fn new(
        publication: std::sync::Arc<dyn GroupPublicationService>,
        execution: std::sync::Arc<dyn GroupExecutionService>,
    ) -> Self {
        Self { publication, execution }
    }
}

#[async_trait::async_trait]
impl GroupCallService for GroupCallServiceImpl {
    async fn call(
        &self,
        group: &str,
        who: &DeclaredCaller,
        operation: GroupOperation,
    ) -> Result<GroupReply, GroupCallError> {
        // The publication judgement precedes every seam call (spec §5):
        // a withdrawn card answers 404 with no executor involvement, and a
        // snapshot fault answers 503 without faking a 404.
        match self.publication.published(group).await {
            Ok(_published) => {}
            Err(PublicationError::NotPublished) => {
                return Err(GroupCallError::NotPublished);
            }
            Err(PublicationError::DependencyUnavailable(detail)) => {
                return Err(GroupCallError::PublicationUnavailable(detail));
            }
        }
        self.execution
            .execute(group, who, operation)
            .await
            .map_err(GroupCallError::Seam)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Arc;
    use bcs_service_api::application::group_publication::{
        GroupPublicationService, PublishedGroup, PublicationError,
    };

    struct FixedPublication {
        published: Result<PublishedGroup, PublicationError>,
    }

    #[async_trait::async_trait]
    impl GroupPublicationService for FixedPublication {
        async fn published(
            &self,
            _group: &str,
        ) -> Result<PublishedGroup, PublicationError> {
            match &self.published {
                Ok(published) => Ok(published.clone()),
                Err(PublicationError::NotPublished) => Err(PublicationError::NotPublished),
                Err(PublicationError::DependencyUnavailable(detail)) => {
                    Err(PublicationError::DependencyUnavailable(detail.clone()))
                }
            }
        }
    }

    #[derive(Default)]
    struct RecordingExecution {
        calls: std::sync::Mutex<Vec<(String, String, GroupOperation)>>,
    }

    #[async_trait::async_trait]
    impl GroupExecutionService for RecordingExecution {
        async fn execute(
            &self,
            group: &str,
            who: &DeclaredCaller,
            operation: GroupOperation,
        ) -> Result<GroupReply, GatewayError> {
            self.calls
                .lock()
                .unwrap()
                .push((group.to_string(), who.id.clone(), operation));
            Err(GatewayError::Unavailable {
                code: GROUP_EXECUTION_NOT_CONFIGURED.to_string(),
            })
        }
    }

    #[tokio::test]
    async fn publication_refusal_precedes_every_seam_call() {
        let execution = Arc::new(RecordingExecution::default());
        let service = GroupCallServiceImpl::new(
            Arc::new(FixedPublication {
                published: Err(PublicationError::NotPublished),
            }),
            execution.clone(),
        );
        let outcome = service
            .call(
                "orders",
                &DeclaredCaller { id: "app-1".into(), name: None },
                GroupOperation::List(Box::new(bcs_service_api::application::group_a2a::GroupListOperation {
                    parameters: serde_json::json!({}),
                })),
            )
            .await;
        assert!(matches!(outcome, Err(GroupCallError::NotPublished)));
        assert!(execution.calls.lock().unwrap().is_empty(), "no executor call on refusal");
    }

    #[tokio::test]
    async fn snapshot_faults_become_dependency_unavailability() {
        let service = GroupCallServiceImpl::new(
            Arc::new(FixedPublication {
                published: Err(PublicationError::DependencyUnavailable(
                    "store unreadable".into(),
                )),
            }),
            Arc::new(RecordingExecution::default()),
        );
        let outcome = service
            .call(
                "orders",
                &DeclaredCaller { id: "app-1".into(), name: None },
                GroupOperation::List(Box::new(bcs_service_api::application::group_a2a::GroupListOperation {
                    parameters: serde_json::json!({}),
                })),
            )
            .await;
        match outcome.unwrap_err() {
            GroupCallError::PublicationUnavailable(detail) => {
                assert_eq!(detail, "store unreadable")
            }
            other => panic!("unexpected outcome: {other:?}"),
        }
    }

    #[tokio::test]
    async fn published_groups_reach_the_seam_with_the_declared_caller() {
        let execution = Arc::new(RecordingExecution::default());
        let service = GroupCallServiceImpl::new(
            Arc::new(FixedPublication {
                published: Ok(PublishedGroup {
                    group_id: "orders".into(),
                    display_name: String::new(),
                    labels: Default::default(),

                }),
            }),
            execution.clone(),
        );
        let outcome = service
            .call(
                "orders",
                &DeclaredCaller { id: "app-1".into(), name: Some("订单服务".into()) },
                GroupOperation::Send(Box::new(bcs_service_api::application::group_a2a::GroupSendOperation {
                    request: serde_json::json!({"message": {}}),
                    message_id: "m-1".into(),
                    context_id: Some("ctx-1".into()),
                    include_progress: true,
                })),
            )
            .await;
        assert!(matches!(outcome, Err(GroupCallError::Seam(_))));
        let calls = execution.calls.lock().unwrap();
        assert_eq!(calls.len(), 1);
        assert_eq!(calls[0].0, "orders");
        assert_eq!(calls[0].1, "app-1");
    }
}
