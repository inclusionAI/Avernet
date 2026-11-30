//! A lost CAS response or old holder must not grant a second Start.
#![allow(
    clippy::unwrap_used,
    clippy::expect_used,
    reason = "dispatch contract assertions"
)]
mod common;
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::dispatch::*;
use common::*;
use std::sync::Arc;

#[tokio::test]
async fn uncertain_group_start_is_observe_only_even_after_takeover() {
    let store = Arc::new(Recorder::default());
    let owners = Arc::new(MemoryOwners::default());
    let queue = queue_owned(
        &store,
        Arc::new(FixedLiveness(
            bcs_service_api::port::repo::distributed::ownership::Liveness::Unknown,
        )),
        owners.clone(),
        config(1),
    );
    let worker = WorkerFixture::new(&store);
    let sid = Sid("s0042.g0123456789abcdef".into());
    let tid = Tid(format!("{}.g0123456789abcdef", sid.0));
    let did = Did(format!("{}.fsm:1:n2:1", tid.0));
    let mut spec = dispatch_spec(&did);
    spec.deadline = TimestampMillis(NOW - 1);
    spec.sid = sid.clone();
    spec.tid = tid.clone();
    spec.node_history = Some(DispatchHistory {
        agent: spec.agent.clone(),
        source: spec.source.clone(),
        round: RoundKey {
            scope: TaskScope {
                tenant: TenantId("test".into()),
                principal: PrincipalId("bot:caller".into()),
            },
            group: GroupId("editors".into()),
            sid,
            tid,
            generation: std::num::NonZeroU64::MIN,
        },
        workflow: WorkflowRef {
            definition_id: "flow".into(),
            revision: "1".into(),
            digest: Digest("digest".into()),
        },
        binding_version: BindingVersion("1".into()),
        isolated_memory: true,
        query_by_task: true,
        query_by_request: false,
        cut_manifest: BlobRef {
            key: "manifest".into(),
            digest: Digest("cut-digest".into()),
        },
    });
    assert!(worker.create_spec(spec).await);
    let mut claim = claim_request(&instance("conn"));
    claim.did = did.clone();
    let ClaimOutcome::Acquired(mut held) = queue.claim(claim).await.unwrap() else {
        panic!("initial claim")
    };
    let request_id = bcs_dist_encoding::connector::start_request_id(&did);
    let op = SendOperation::Start {
        request_id: request_id.clone(),
    };
    let proof = SendProof {
        operation: ProofOperation::Start { request_id },
        dedupe_domain: String::new(),
        guarantee_deadline: TimestampMillis(0),
        body_digest: Digest("body".into()),
        config_digest: Digest("config".into()),
    };
    assert!(
        held.begin_send(op).await.is_err(),
        "the old API must not bypass group proof"
    );
    store.lose_write(1);
    assert!(held.begin_group_start(proof.clone()).await.is_err());
    let view = held.refresh().await.unwrap();
    assert_eq!(view.execution.phase, DispatchPhase::Sending);
    assert_eq!(
        view.execution.node_input_delivery,
        Some(DeliveryState::Unknown)
    );
    assert_eq!(view.execution.send_proof.as_ref(), Some(&proof));
    let ClaimOutcome::Acquired(mut next) = queue
        .resume_owned(ResumeOwnedDispatch {
            did: did.clone(),
            previous: held.holder().clone(),
            request_id: RequestId("takeover".into()),
        })
        .await
        .unwrap()
    else {
        panic!("resume claim")
    };
    assert_eq!(
        held.record_node_start(DeliveryState::Undelivered, true)
            .await,
        Err(HolderError::Lost)
    );
    assert!(next.begin_group_start(proof.clone()).await.is_err());
    assert_eq!(next.view().execution.phase, DispatchPhase::Sending);
    // No normal hint or resume can take a call out of verification mode.
    let delay = std::time::Duration::from_secs(1);
    next.hand_off_verification(delay).await.unwrap();
    assert_eq!(next.refresh().await, Err(HolderError::Lost));
    let mut claim = claim_request(&instance("conn"));
    claim.did = did.clone();
    assert!(matches!(
        queue.claim(claim).await.unwrap(),
        ClaimOutcome::Verification
    ));
    assert_eq!(
        queue
            .due_verifications(&pool(), 0, std::num::NonZeroU32::MIN)
            .await
            .unwrap(),
        [did.clone()]
    );
    let stale = owners.set(0, &instance("old"), 1);
    let current = owners.set(0, &instance("owner"), 2);
    assert!(
        queue
            .claim_verification(&pool(), &did, &stale, delay)
            .await
            .unwrap()
            .is_none()
    );
    assert!(
        queue
            .claim_verification(&PoolId("other".into()), &did, &current, delay)
            .await
            .unwrap()
            .is_none()
    );
    let mut verifier = queue
        .claim_verification(&pool(), &did, &current, delay)
        .await
        .unwrap()
        .unwrap();
    let v = verifier.refresh().await.unwrap();
    assert!(v.execution.quarantined.is_some());
    assert_eq!(v.execution.phase, DispatchPhase::Sending);
    assert!(v.execution.outcome.is_none());
    assert_eq!(
        v.execution.verification.unwrap().method,
        VerificationMethod::Retain
    );
    assert!(verifier.begin_group_start(proof).await.is_err());
    assert!(
        verifier
            .finish(FinalDispatchOutcome::Completed, "no proof".into())
            .await
            .is_err()
    );
    assert!(
        queue
            .due_verifications(&pool(), 0, std::num::NonZeroU32::MIN)
            .await
            .unwrap()
            .is_empty()
    );
    owners.set(0, &instance("next-owner"), 3);
    assert_eq!(verifier.refresh().await, Err(HolderError::Lost));
}
