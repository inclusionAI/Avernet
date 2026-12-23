//! Reusable phase-one resource and evidence assertions against actual providers.
use super::ContractResult;
use bcs_dist_model::*;
use std::num::NonZeroU32;
use bcs_service_api::{
    core::dist_projection::OutputProjectionCoreService,
    port::repo::distributed::{admission::*, budget::*},
};

/// Fresh budget: every declared permit is available, and releases restore it.
pub fn scan_budget_port_contract_tests(port: &dyn ScanBudgetPort) {
    let profile = port.profile();
    assert!(
        profile.io_slots > 0 && profile.io_slots <= 8 && profile.io_slots <= profile.pool_size / 4
    );
    let permits = (0..profile.io_slots)
        .map(|_| port.try_io().expect("declared permit"))
        .collect::<Vec<_>>();
    assert!(port.try_io().is_none());
    drop(permits);
    assert!(port.try_io().is_some());

    let burst = NonZeroU32::new(profile.burst).expect("positive burst");
    let available = NonZeroU32::new(profile.burst / 2).expect("positive per-class capacity");
    assert_eq!(port.claim_log_page(ScanClass::Discovery, burst).expect("log reservation"), Some(available));
    assert!(port.claim(ScanClass::Discovery, 0, available.get()).expect("session reservation"));
    assert!(port.claim(ScanClass::Dispatch, profile.burst / 4, 0).expect("separate class reservation"));
}
pub async fn terminal_task_evidence_port_contract_tests(
    port: &dyn TerminalTaskEvidencePort,
    scope: &TaskScope,
    tid: &Tid,
    expected: Option<TerminalTaskEvidence>,
) -> ContractResult {
    assert_eq!(port.terminal_evidence(scope, tid).await?, expected);
    assert_eq!(port.terminal_evidence(scope, tid).await?, expected);
    Ok(())
}
pub fn output_projection_core_service_contract_tests(port: &dyn OutputProjectionCoreService) {
    let empty = DisplaySnapshot {
        format_version: 1,
        units: vec![],
    };
    let change = ArtifactChange {
        source: CorrelationKey("source".into()),
        artifact_id: ArtifactId("answer".into()),
        class: OutputClass::Output,
        completion: ArtifactCompletion::InProgress,
        update: ArtifactUpdate::Upsert {
            content: Payload::Inline(serde_json::json!("hello")),
        },
    };
    let changes = [change];
    let a = port
        .project_candidate(
            &empty,
            OutputUsage::default(),
            &changes,
            &PHASE_ONE_OUTPUT_LIMITS,
        )
        .expect("valid projection");
    assert_eq!(
        port.fold_committed(&empty, &changes, &PHASE_ONE_OUTPUT_LIMITS)
            .expect("fold"),
        a.snapshot
    );
    assert_eq!(
        port.project_candidate(
            &empty,
            OutputUsage::default(),
            &changes,
            &PHASE_ONE_OUTPUT_LIMITS
        )
        .expect("repeat"),
        a
    );
}
