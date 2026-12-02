//! Group A2A publication + call wiring (group A2A publication spec §3–§5).
//!
//! ONE entry attaches the whole anonymous public group A2A plane to the
//! OpenAPI state: the T3 publication read plane (the Card projection and
//! the eligibility judge) and the T4 call use case composed over the
//! phase-1 unconfigured execution seam. Mounting stays driven by the
//! `group_publication` presence gate alone — the management envelope,
//! the invite gate and any execution configuration are never involved —
//! and `UnconfiguredGroupExecution` holds no identity store, performs no
//! Store writes and never turns the declared caller into a principal.

use std::sync::Arc;

use super::*;

/// Attach the anonymous public group A2A entry when the deployment enabled
/// it with a trusted public base. The application service then checks each group.
pub(super) fn attach_group_publication(
    config: &BcsConfig,
    openapi_v1: ApiState,
    groups: Arc<dyn bcs_service_api::GroupCoreService>,
) -> ApiState {
    let publication = &config.group_publication;
    if !publication.enabled {
        return openapi_v1;
    }
    let Some(public_base) = publication
        .public_base_url
        .as_deref()
        .map(str::trim)
        .filter(|base| !base.is_empty())
    else {
        tracing::warn!(
            "group_publication.enabled without a public_base_url: the public Card route stays unmounted"
        );
        return openapi_v1;
    };
    // One publication read plane serves the Card and the call use case:
    // the operations judge effective publication through the SAME
    // authoritative snapshot before the execution seam, which the
    // composition root may substitute only through the test seam below.
    let publication_service: Arc<
        dyn bcs_service_api::application::group_publication::GroupPublicationService,
    > = Arc::new(bcs_app_group::GroupPublicationServiceImpl::new(groups));
    openapi_v1
        .with_group_publication(
            publication_service.clone(),
            public_base.to_string(),
            publication
                .documentation_url
                .clone()
                .filter(|url| !url.trim().is_empty()),
        )
        // The phase-1 seam: every legal call on a published group is
        // refused with the typed GROUP_EXECUTION_NOT_CONFIGURED 503; no
        // Task, Session, Inbox or dedup record is created.
        .with_group_call(Arc::new(bcs_app_group::GroupCallServiceImpl::new(
            publication_service,
            Arc::new(bcs_app_group::UnconfiguredGroupExecution),
        )))
}
