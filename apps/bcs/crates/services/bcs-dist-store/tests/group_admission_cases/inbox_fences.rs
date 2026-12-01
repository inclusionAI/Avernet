//! The inbox-side strict fences: legacy generic records stranded by strict
//! adoption, duel losers forfeiting staged claims, and acceptance-reply
//! loss recovery.
use super::*;

/// Durable strict slot census of the session schedule (physical state).
async fn strict_slots(rig: &Rig) -> (usize, usize) {
    let key = rig.layout.schedule(&Sid(SID.into())).unwrap();
    let Some(raw) = rig.store.read_document(&key).await.unwrap() else {
        return (0, 0);
    };
    let slots = raw.value["slots"].as_object().cloned().unwrap_or_default();
    let strict = slots
        .values()
        .filter(|slot| (*slot)["strict"] == serde_json::json!(true))
        .count();
    (slots.len(), strict)
}

/// A legacy generic Start envelope (old JSON-RPC wire shape) with a stable
/// input id: repeated retries locate the same admission record.
fn legacy_start(input_id: &str) -> AdmitRequest {
    let mut input = user_input(input_id, "old json-rpc start");
    input.tid = Tid(TID.into());
    generic_start(input)
}

#[tokio::test]
async fn stranded_generic_record_is_fenced_by_strict_adoption() {
    let rig = Rig::new().await;
    let one = rig.gateway();
    // (i) A legacy generic Start strands: its admission record is durable,
    // undecided (no decision), and has not yet registered a schedule slot.
    let pause = rig.store.pause_after("document.create", "admission", 1);
    let stranded = tokio::spawn({
        let producer = one.producer.clone();
        let request = legacy_start("rpc-stranded");
        async move { producer.admit(request).await }
    });
    pause.reached().await;
    stranded.abort();
    drop(pause);
    assert!(
        one.producer
            .lookup(&scope(), &InputId("rpc-stranded".into()))
            .await
            .unwrap()
            .is_some(),
        "the legacy record is durable and undecided"
    );

    // (ii) Strict adoption reaches the session: the busy predicate consults
    // the checkpoint queue, which a stranded generic record never touched
    // (inbox admission never writes checkpoint tasks).
    let winner = round("msg-a", 1);
    assert_eq!(
        one.rounds.admit(&winner).await.unwrap(),
        Admission::New { accepted: winner.clone() }
    );

    // (iii) The old-RPC client retries its InputId: the stranded record is
    // fenced with ZERO physical writes and no executable Start is produced.
    let before = physical_writes(&rig.store);
    assert!(matches!(
        one.producer.admit(legacy_start("rpc-stranded")).await,
        Err(StoreError::NotApplied { ref code }) if code == "strict_claim_source"
    ));
    assert_eq!(
        physical_writes(&rig.store),
        before,
        "a fenced old-RPC retry leaves no physical write"
    );
    // Physical absence: exactly the strict round's single Start is in the
    // session stream, and no undecided generic slot sits in the schedule.
    assert_eq!(rig.inbox_entries(&one).await, 1);
    let (total, strict) = strict_slots(&rig).await;
    assert_eq!((total, strict), (0, 0));
    // The strict round keeps working after the fence.
    assert!(matches!(
        one.rounds.admit(&winner).await.unwrap(),
        Admission::Replay { .. }
    ));
}

#[tokio::test]
async fn duel_loser_forfeits_its_staged_claim() {
    let rig = Rig::new().await;
    let one = rig.gateway();
    let two = rig.gateway();
    let winner = round("msg-a", 1);
    let loser = round("msg-b", 1);

    // Duel 1: hold the loser between its staged writes and its acceptance
    // CAS; the winner commits first; the loser resumes into the conflict.
    let pause = rig
        .store
        .pause_after("before.document.replace", &rig.ckpt_key(), 1);
    let loser_task = tokio::spawn({
        let rounds = two.rounds.clone();
        let loser = loser.clone();
        async move { rounds.admit(&loser).await }
    });
    pause.reached().await;
    assert_eq!(
        one.rounds.admit(&winner).await.unwrap(),
        Admission::New { accepted: winner.clone() }
    );
    pause.resume();
    assert_eq!(loser_task.await.unwrap(), Ok(Admission::Busy));

    // The loser's staged record is durably fenced (rejections never resume
    // into a Start entry), and its schedule slot is freed: the session claim no longer needs a working slot.
    let input_id =
        bcs_dist_store::group_admission::strict_round_input_id(&loser).unwrap();
    assert_eq!(
        two.producer
            .admission_decision(&scope(), &input_id)
            .await
            .unwrap(),
        Some(AdmitOutcome::Quarantined)
    );
    let (total, strict) = strict_slots(&rig).await;
    assert_eq!((total, strict), (0, 0), "no resident loser slot");

    // The forfeited round never resurrects at its OLD generation: after the
    // winner's round retires, re-sending the loser's original gen-1 request
    // is an error, writes nothing and executes nothing (nuance (b)).
    rig.retire_round(&one).await;
    let before = physical_writes(&rig.store);
    assert!(matches!(
        two.rounds.admit(&loser).await,
        Err(StoreError::Invalid { ref code }) if code == "stale_generation"
    ));
    assert_eq!(physical_writes(&rig.store), before);
    assert_eq!(rig.inbox_entries(&one).await, 1, "no new executable Start");

    // Same messageId at the NEW generation re-admits instead of wedging at
    // the forfeited record: supersede → stage → license → one new Start.
    let resubmit = round("msg-b", 2);
    assert_eq!(
        two.rounds.admit(&resubmit).await.unwrap(),
        Admission::New { accepted: resubmit.clone() }
    );
    let input_id =
        bcs_dist_store::group_admission::strict_round_input_id(&resubmit).unwrap();
    assert!(matches!(
        two.producer.admission_decision(&scope(), &input_id).await.unwrap(),
        Some(AdmitOutcome::Duplicate(_))
    ));
    assert_eq!(rig.inbox_entries(&one).await, 2, "exactly one new Start");
    let (total, strict) = strict_slots(&rig).await;
    assert_eq!((total, strict), (0, 0));

    // Duel 2 at the next generation: retire so the session is free, duel
    // again, and prove the slot budget only carries winners — a later
    // install still succeeds, never OutcomeUnknown.
    rig.retire_round(&one).await;
    let winner2 = round("msg-d", 3);
    let loser2 = round("msg-c", 3);
    let pause = rig
        .store
        .pause_after("before.document.replace", &rig.ckpt_key(), 1);
    let loser_task = tokio::spawn({
        let rounds = two.rounds.clone();
        let loser2 = loser2.clone();
        async move { rounds.admit(&loser2).await }
    });
    pause.reached().await;
    assert_eq!(
        one.rounds.admit(&winner2).await.unwrap(),
        Admission::New { accepted: winner2.clone() }
    );
    pause.resume();
    assert_eq!(loser_task.await.unwrap(), Ok(Admission::Busy));
    let input_id2 =
        bcs_dist_store::group_admission::strict_round_input_id(&loser2).unwrap();
    assert_eq!(
        two.producer
            .admission_decision(&scope(), &input_id2)
            .await
            .unwrap(),
        Some(AdmitOutcome::Quarantined)
    );
    let (total, strict) = strict_slots(&rig).await;
    assert_eq!(
        (total, strict),
        (0, 0),
        "completed duels retain no working slots"
    );
    // The session keeps working: the winner replays by original identity.
    assert!(matches!(
        one.rounds.admit(&winner2).await.unwrap(),
        Admission::Replay { .. }
    ));
}

#[tokio::test]
async fn lost_acceptance_reply_recovers_the_original_round() {
    let rig = Rig::new().await;
    let one = rig.gateway();
    let two = rig.gateway();
    let winner = round("msg-a", 1);
    // The license CAS is durable but its caller dies before the reply: the
    // admission record itself is unknown to the crashed Gateway. A successor
    // recovers the original Tid through the same message key and delivers the
    // single Start; the loser stays busy. One business round survives.
    let pause = rig
        .store
        .pause_after("document.replace", &rig.ckpt_key(), 1);
    let crashed = tokio::spawn({
        let rounds = one.rounds.clone();
        let winner = winner.clone();
        async move { rounds.admit(&winner).await }
    });
    pause.reached().await;
    crashed.abort();
    drop(pause);
    let mut competing_normalization = winner.clone();
    competing_normalization.input.execution_deadline.0 += 1;
    assert_eq!(
        two.rounds.admit(&competing_normalization).await.unwrap(),
        Admission::Replay { accepted: winner.clone() },
    );
    assert_eq!(rig.inbox_entries(&one).await, 1, "replay repairs the original Start");
    let loser = round("msg-b", 1);
    assert_eq!(two.rounds.admit(&loser).await.unwrap(), Admission::Busy);

    // Once a successor takes the active license, the recovered key must
    // still answer Replay rather than reverting to a prepared record.
    rig.retire_round(&one).await;
    let next = round("msg-b", 2);
    assert!(matches!(two.rounds.admit(&next).await.unwrap(), Admission::New { .. }));
    assert_eq!(
        two.rounds.admit(&winner).await.unwrap(),
        Admission::Replay { accepted: winner },
    );
    assert_eq!(rig.inbox_entries(&one).await, 2);
}

#[tokio::test]
async fn successive_rounds_do_not_consume_the_56_start_slots() {
    let rig = Rig::new().await;
    let gateway = rig.gateway();
    for generation in 1..=60 {
        let r = round(&format!("request-{generation}"), generation);
        assert!(matches!(gateway.rounds.admit(&r).await.unwrap(), Admission::New { .. }));
        assert_eq!(strict_slots(&rig).await, (0, 0));
        rig.retire_round(&gateway).await;
    }
}

#[tokio::test]
async fn interrupted_stages_at_one_checkpoint_do_not_block_the_next_request() {
    let rig = Rig::new().await;
    let gateway = rig.gateway();
    for index in 0..56 {
        interrupt_start(&rig, &gateway, &round(&format!("interrupted-{index}"), 1)).await;
    }
    let checkpoint = rig.store.read_document(&rig.ckpt_key()).await.unwrap().unwrap();
    assert_eq!(checkpoint.value["checkpoint"]["commit_seq"], 0);
    let staged = round("interrupted-0", 1);
    assert_eq!(rig.feed.restore(&scope(), &staged.input.key.tid).await.unwrap(), None);
    assert!(matches!(gateway.producer.admit(legacy_start("generic-after-stage")).await,
        Err(StoreError::NotApplied { ref code }) if code == "strict_claim_source"));
    let winner = round("winner-after-interruptions", 1);
    assert_eq!(gateway.rounds.admit(&winner).await.unwrap(), Admission::New { accepted: winner });
    assert_eq!(strict_slots(&rig).await, (0, 0), "pre-license stages need no working slots");
    assert_eq!(rig.inbox_entries(&gateway).await, 1);
}

async fn interrupt_start(rig: &Rig, gateway: &Gateway, request: &AcceptedRound) {
    let pause = rig.store.pause_after("before.document.replace", &rig.ckpt_key(), 1);
    let pending = tokio::spawn({
        let rounds = gateway.rounds.clone();
        let request = request.clone();
        async move { rounds.admit(&request).await }
    });
    tokio::time::timeout(Duration::from_secs(5), pause.reached()).await.unwrap();
    pending.abort();
    let _ = pending.await;
}

/// Reproduce the persisted pre-fix shape without depending on new preparation
/// continuing to allocate slots. The record and slot identities are unchanged.
async fn retain_legacy_slot(rig: &Rig, request: &AcceptedRound) {
    let input = bcs_dist_store::group_admission::strict_round_input_id(request).unwrap();
    let key = rig.layout.admission(&scope(), &input).unwrap();
    let mut record = rig.store.read_document(&key).await.unwrap().unwrap();
    record.value["registered"] = true.into();
    assert!(matches!(rig.store.replace_document(&key, record.version, &record.value).await.unwrap(),
        bcs_store_api::WriteOutcome::Applied { .. }));
    let key = rig.layout.schedule(&request.input.key.sid).unwrap();
    let mut schedule = rig.store.read_document(&key).await.unwrap().unwrap();
    schedule.value["slots"][rig.layout.admission(&scope(), &input).unwrap()] = serde_json::json!({
        "generation": 1, "start": true, "decision": null,
        "strict": true, "strict_generation": 1,
    });
    assert!(matches!(rig.store.replace_document(&key, schedule.version, &schedule.value).await.unwrap(),
        bcs_store_api::WriteOutcome::Applied { .. }));
}

#[tokio::test]
async fn slotless_stage_persists_a_concurrent_task_identity_conflict() {
    let rig = Rig::new().await;
    let gateway = rig.gateway();
    let request = round("stage-task-conflict", 1);
    let task_key = rig.layout.task(&request.input.key.tid).unwrap();
    let pause = rig.store.pause_after("before.document.create", &task_key, 1);
    let pending = tokio::spawn({
        let rounds = gateway.rounds.clone();
        let request = request.clone();
        async move { rounds.admit(&request).await }
    });
    tokio::time::timeout(Duration::from_secs(5), pause.reached()).await.unwrap();
    let mut conflicting = task();
    conflicting.tid = request.input.key.tid.clone();
    conflicting.sid = Sid("00042.other-session".into());
    rig.store.create_document(&task_key, &serde_json::to_value(conflicting).unwrap()).await.unwrap();
    pause.resume();
    assert_eq!(pending.await.unwrap().unwrap(), Admission::Conflict);
    let input = bcs_dist_store::group_admission::strict_round_input_id(&request).unwrap();
    assert_eq!(gateway.producer.admission_decision(&scope(), &input).await.unwrap(),
        Some(AdmitOutcome::ContentConflict));
    assert_eq!(strict_slots(&rig).await, (0, 0));
    assert_eq!(rig.inbox_entries(&gateway).await, 0);
}

#[tokio::test]
async fn full_legacy_stages_allow_a_winner_before_reclaiming_delayed_installers() {
    let rig = Rig::new().await;
    let gateway = rig.gateway();
    let delayed = round("legacy-delayed", 1);
    let pause = rig.store.pause_after("before.document.replace", &rig.ckpt_key(), 1);
    let pending = tokio::spawn({
        let rounds = gateway.rounds.clone();
        let request = delayed.clone();
        async move { rounds.admit(&request).await }
    });
    tokio::time::timeout(Duration::from_secs(5), pause.reached()).await.unwrap();
    retain_legacy_slot(&rig, &delayed).await;
    for index in 0..55 {
        let request = round(&format!("legacy-interrupted-{index}"), 1);
        interrupt_start(&rig, &gateway, &request).await;
        retain_legacy_slot(&rig, &request).await;
    }
    assert_eq!(strict_slots(&rig).await, (56, 56));
    let winner = round("legacy-pressure-winner", 1);
    let winner_pause = rig.store.pause_after("before.document.replace", &rig.ckpt_key(), 1);
    let winner_task = tokio::spawn({
        let rounds = gateway.rounds.clone();
        let request = winner.clone();
        async move { rounds.admit(&request).await }
    });
    tokio::time::timeout(Duration::from_secs(5), winner_pause.reached()).await.unwrap();
    assert_eq!(strict_slots(&rig).await, (56, 56), "no pre-license reclamation");
    let delayed_id = bcs_dist_store::group_admission::strict_round_input_id(&delayed).unwrap();
    assert_eq!(gateway.producer.admission_decision(&scope(), &delayed_id).await.unwrap(), None);
    winner_pause.resume();
    let result = winner_task.await.unwrap();
    pause.resume();
    assert_eq!(result.unwrap(), Admission::New { accepted: winner.clone() });
    assert_eq!(pending.await.unwrap().unwrap(), Admission::Busy);
    assert_eq!(rig.inbox_entries(&gateway).await, 1);
    assert!(strict_slots(&rig).await.0 < 56);
    assert_eq!(rig.feed.restore(&scope(), &delayed.input.key.tid).await.unwrap(), None);
    assert_eq!(gateway.producer.admission_decision(&scope(), &delayed_id).await.unwrap(),
        Some(AdmitOutcome::Quarantined));
    assert_eq!(gateway.rounds.admit(&winner).await.unwrap(), Admission::Replay { accepted: winner });
}

#[tokio::test]
async fn takeover_repairs_license_before_first_hint_without_client_replay() {
    let rig = Rig::new().await;
    let one = rig.gateway();
    let winner = round("crashed", 1);
    let pause = rig.store.pause_after("document.replace", &rig.ckpt_key(), 1);
    let crashed = tokio::spawn({ let r = winner.clone(); async move { one.rounds.admit(&r).await } });
    pause.reached().await;
    crashed.abort();
    drop(pause);
    let successor = rig.gateway();
    let page = successor.producer.enumerate_pending(rig.claim.shard, PageRequest { after: None, limit: NonZeroU32::MIN }).await.unwrap();
    assert_eq!(page.items, [winner.input.key.sid.clone()]);
    // After repair, the marker must give way to the ordinary revision-qualified
    // active member, never a second, unretirable plain Sid.
    let active = rig.store.range(&rig.layout.active(rig.claim.shard), &ZSetRange {
        min: std::ops::Bound::Unbounded,
        max: std::ops::Bound::Unbounded,
        after: None,
        limit: NonZeroU32::new(8).unwrap(),
    }).await.unwrap();
    assert_eq!(active.len(), 1, "unexpected discovery members: {active:?}");
    let (sid, activation): (Sid, u64) = serde_json::from_str(&active[0].member).unwrap();
    assert_eq!(sid, winner.input.key.sid);
    assert!(activation > 0);
    assert_eq!(rig.inbox_entries(&successor).await, 1);
    assert_eq!(strict_slots(&rig).await, (0, 0));
    assert!(matches!(successor.rounds.lookup(&GroupRequestIdentity::strict(&scope(), &GroupId(GROUP.into()), &winner.request_id)).await.unwrap(), GroupRequestRecord::Accepted(_)));
}

#[tokio::test]
async fn takeover_releases_superseded_unlicensed_starts() {
    crashed_competitors(true).await;
}

#[tokio::test]
async fn pressure_can_help_an_unlicensed_start_without_a_scanner() {
    crashed_competitors(false).await;
}

async fn crashed_competitors(scan: bool) {
    let rig = Rig::new().await;
    let gateway = rig.gateway();
    // Each would-be winner is interrupted at the last cut before license CAS;
    // another request commits the generation and retires normally.
    for generation in 1..=60u64 {
        let phantom = round(&format!("abandoned-{generation}"), generation);
        let pause = rig
            .store
            .pause_after("before.document.replace", &rig.ckpt_key(), 1);
        let task = tokio::spawn({
            let rounds = gateway.rounds.clone();
            let pending = phantom.clone();
            async move { rounds.admit(&pending).await }
        });
        pause.reached().await;
        task.abort();
        let _ = task.await;
        drop(pause);
        let win = gateway
            .rounds
            .admit(&round(&format!("winner-{generation}"), generation))
            .await;
        assert!(
            matches!(win, Ok(Admission::New { .. })),
            "generation {generation}: {win:?}"
        );
        rig.retire_round(&gateway).await;
        // Without a takeover scan the next registrations must make progress
        // by helping old slots in place, including on reaching the cap.
        if !scan { continue; }
        let deadline = tokio::time::Instant::now() + Duration::from_secs(5);
        let mut after = None;
        loop {
            let pg = gateway
                .producer
                .enumerate_pending(
                    rig.claim.shard,
                    PageRequest {
                        after: after.clone(),
                        limit: NonZeroU32::new(8).unwrap(),
                    },
                )
                .await;
            let pg = match pg {
                Err(StoreError::NotApplied { code }) if code == PENDING_SCAN_DEFERRED => {
                    // Quota exhaustion did not read a page: retain the cursor
                    // and allow the shared discovery budget to refill.
                    assert!(tokio::time::Instant::now() < deadline, "discovery quota did not recover");
                    tokio::time::sleep(Duration::from_millis(10)).await;
                    continue;
                }
                result => result.unwrap(),
            };
            after = pg.next;
            if after.is_none() {
                break;
            }
        }
        assert_eq!(strict_slots(&rig).await, (0, 0));
        let lookup = GroupRequestIdentity::strict(
            &phantom.input.key.scope,
            &phantom.input.key.group,
            &phantom.request_id,
        );
        assert_eq!(
            gateway.rounds.lookup(&lookup).await.unwrap(),
            GroupRequestRecord::Absent
        );
    }
}
