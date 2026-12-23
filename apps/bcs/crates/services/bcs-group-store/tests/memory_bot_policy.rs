//! Memory Group admission shares the Bot policy write gate.
//!
//! `Reader` is a test double for [`BotPolicyRepoPort`]. It records every batch
//! id set, can inject a missing row, a read fault or a timeout, and fails the
//! test immediately if a Group operation ever calls `ensure` or `save`: Group
//! commits must never initialize or rewrite a Bot policy.

use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use async_trait::async_trait;

use bcs_group_store::{GroupRepoPort, MemoryGroupRepo};
use bcs_service_api::port::repo::bot_policy::BotPolicyRepoPort;
use bcs_service_api::types::bot_policy::{
    BotPolicyFact, PolicyChange, PolicyWrite, POLICY_BATCH,
};
use bcs_service_api::{Group, Participant, ParticipantRole, ServiceError};

#[derive(Default)]
struct ReaderState {
    batches: Vec<Vec<String>>,
    grants: HashMap<String, bool>,
    grant_all: bool,
    fail: bool,
    timeout: bool,
}

struct Reader {
    state: Mutex<ReaderState>,
    pause: AtomicBool,
    entered: tokio::sync::Notify,
    release: tokio::sync::Notify,
}

impl Reader {
    fn new() -> Self {
        Self {
            state: Mutex::new(ReaderState::default()),
            pause: AtomicBool::new(false),
            entered: tokio::sync::Notify::new(),
            release: tokio::sync::Notify::new(),
        }
    }

    fn granting_all() -> Self {
        let reader = Self::new();
        reader.state.lock().expect("reader state").grant_all = true;
        reader
    }

    fn timing_out() -> Self {
        let reader = Self::new();
        reader.state.lock().expect("reader state").timeout = true;
        reader
    }

    fn grant(&self, id: &str) {
        self.state
            .lock()
            .expect("reader state")
            .grants
            .insert(id.to_string(), true);
    }

    fn deny(&self, id: &str) {
        self.state
            .lock()
            .expect("reader state")
            .grants
            .insert(id.to_string(), false);
    }

    fn batches(&self) -> Vec<Vec<String>> {
        self.state.lock().expect("reader state").batches.clone()
    }

    fn calls(&self) -> usize {
        self.state.lock().expect("reader state").batches.len()
    }

    fn pause_between_facts_and_write(&self) {
        self.pause.store(true, Ordering::SeqCst);
    }

    fn resume(&self) {
        self.pause.store(false, Ordering::SeqCst);
        self.release.notify_one();
    }
}

#[async_trait]
impl BotPolicyRepoPort for Reader {
    async fn facts(&self, ids: &[String]) -> bcs_service_api::ServiceResult<Vec<BotPolicyFact>> {
        self.state
            .lock()
            .expect("reader state")
            .batches
            .push(ids.to_vec());
        if self.pause.load(Ordering::SeqCst) {
            self.entered.notify_one();
            self.release.notified().await;
        }
        let (fail, timeout, grant_all, grants) = {
            let state = self.state.lock().expect("reader state");
            (
                state.fail,
                state.timeout,
                state.grant_all,
                state.grants.clone(),
            )
        };
        if timeout {
            tokio::time::sleep(Duration::from_secs(3600)).await;
        }
        if fail {
            return Err(ServiceError::InternalError(
                "injected policy read fault".to_string(),
            ));
        }
        Ok(ids
            .iter()
            .filter_map(|id| {
                grants
                    .get(id)
                    .copied()
                    .or(if grant_all { Some(true) } else { None })
                    .map(|granted| BotPolicyFact {
                        id: id.clone(),
                        granted,
                    })
            })
            .collect())
    }

    async fn registration_epoch(&self, _: &str) -> bcs_service_api::ServiceResult<u64> {
        unreachable!("admission does not authenticate policy writes")
    }

    async fn ensure_at(&self, _id: &str, _: u64) -> bcs_service_api::ServiceResult<PolicyWrite> {
        panic!("Group operations must never initialize a Bot policy");
    }

    async fn save_at(&self, _change: &PolicyChange, _: u64) -> bcs_service_api::ServiceResult<PolicyWrite> {
        panic!("Group operations must never write a Bot policy");
    }
}

fn gate() -> Arc<tokio::sync::Mutex<()>> {
    Arc::new(tokio::sync::Mutex::new(()))
}

fn memory_repo(reader: Arc<Reader>) -> MemoryGroupRepo {
    MemoryGroupRepo::new().with_public_group_admission(gate(), reader)
}

fn erase(reader: &Arc<Reader>) -> Arc<dyn BotPolicyRepoPort> {
    reader.clone()
}

fn wired_repo(
    shared_gate: Arc<tokio::sync::Mutex<()>>,
    reader: &Arc<Reader>,
) -> MemoryGroupRepo {
    MemoryGroupRepo::new().with_public_group_admission(shared_gate, erase(reader))
}

fn bot(id: &str, role: ParticipantRole) -> Participant {
    Participant::bot(id, role)
}

fn public_group(id: &str, bots: &[&str]) -> Group {
    let driver = bots.first().copied().expect("at least one Bot");
    let participants = bots
        .iter()
        .map(|bot_id| {
            bot(
                bot_id,
                if *bot_id == driver {
                    ParticipantRole::Driver
                } else {
                    ParticipantRole::Consultant
                },
            )
        })
        .collect();
    let mut group = Group::new(id, driver, participants);
    group.visibility = "public".to_string();
    group
}

#[tokio::test]
async fn missing_policy_bot_cannot_enter_memory_public_group() {
    let reader = Arc::new(Reader::new());
    let repo = memory_repo(Arc::clone(&reader));
    let group = public_group("missing", &["b"]);

    let error = tokio::time::timeout(Duration::from_secs(5), repo.upsert(group))
        .await
        .expect("admission must not deadlock")
        .expect_err("a missing policy row denies admission");
    match error {
        ServiceError::ExistNonPublicBots { bots } => {
            assert_eq!(bots, vec![("b".to_string(), None)]);
        }
        other => panic!("unexpected error: {other:?}"),
    }

    assert!(repo.try_get("missing").await.unwrap().is_none());
    assert_eq!(reader.batches(), vec![vec!["b".to_string()]]);
}

#[tokio::test]
async fn public_creation_reads_policy_in_batches_of_at_most_policy_batch() {
    let reader = Arc::new(Reader::granting_all());
    let repo = memory_repo(Arc::clone(&reader));
    let ids = (0..150)
        .map(|index| format!("bot-{index}"))
        .collect::<Vec<_>>();
    let participants = ids
        .iter()
        .map(|id| Participant::bot(id.clone(), ParticipantRole::Consultant))
        .collect();
    let mut group = Group::new("batched", "bot-0", participants);
    group.visibility = "public".to_string();

    repo.upsert(group).await.unwrap();

    let batches = reader.batches();
    assert_eq!(batches.len(), 2, "150 ids must use two batches");
    assert_eq!(batches[0].len(), POLICY_BATCH);
    assert_eq!(batches[1].len(), 50);
    assert!(batches.iter().all(|batch| batch.len() <= POLICY_BATCH));
    assert_eq!(repo.get("batched").await.unwrap().participants.len(), 150);
}

#[tokio::test]
async fn unchanged_public_members_skip_the_bot_gate() {
    let reader = Arc::new(Reader::granting_all());
    let repo = memory_repo(Arc::clone(&reader));
    let group = public_group("stable", &["a", "b"]);

    repo.upsert(group.clone()).await.unwrap();
    let calls = reader.calls();
    assert_eq!(calls, 1);
    let before = repo.get("stable").await.unwrap();

    repo.upsert(group).await.unwrap();

    assert_eq!(reader.calls(), calls, "an empty diff must not read policy");
    assert_eq!(repo.get("stable").await.unwrap().version, before.version);
}

#[tokio::test]
async fn private_group_writes_never_read_bot_policy() {
    let reader = Arc::new(Reader::new());
    let repo = memory_repo(Arc::clone(&reader));

    repo.upsert(Group::new(
        "private",
        "a",
        vec![Participant::bot("a", ParticipantRole::Driver)],
    ))
    .await
    .unwrap();

    assert_eq!(reader.calls(), 0);
}

#[tokio::test]
async fn existing_public_group_checks_only_newly_admitted_members() {
    let reader = Arc::new(Reader::granting_all());
    let repo = memory_repo(Arc::clone(&reader));
    repo.upsert(public_group("delta", &["a"])).await.unwrap();

    reader.deny("b");
    let error = repo
        .upsert(public_group("delta", &["a", "b"]))
        .await
        .expect_err("the newly admitted Bot is denied");
    assert!(matches!(error, ServiceError::ExistNonPublicBots { .. }));
    assert_eq!(
        reader.batches().last(),
        Some(&vec!["b".to_string()]),
        "only the incremental id is checked"
    );
    assert_eq!(repo.get("delta").await.unwrap().participants.len(), 1);

    reader.grant("b");
    repo.upsert(public_group("delta", &["a", "b"]))
        .await
        .unwrap();
    assert_eq!(repo.get("delta").await.unwrap().participants.len(), 2);
}

#[tokio::test]
async fn rejected_member_admission_leaves_version_and_members_unchanged() {
    let reader = Arc::new(Reader::granting_all());
    let repo = memory_repo(Arc::clone(&reader));
    repo.upsert(public_group("frozen", &["a"])).await.unwrap();
    let before = repo.get("frozen").await.unwrap();

    reader.deny("b");
    let error = repo
        .add_participant("frozen", bot("b", ParticipantRole::Consultant))
        .await
        .expect_err("denied member must not enter");
    assert!(matches!(error, ServiceError::ExistNonPublicBots { .. }));

    let after = repo.get("frozen").await.unwrap();
    assert_eq!(after.version, before.version);
    assert_eq!(after.participants.len(), 1);
    assert!(after.participants.iter().all(|participant| participant.bot_uuid != "b"));
}

#[tokio::test]
async fn duplicate_member_add_stays_idempotent_without_reading_policy() {
    let reader = Arc::new(Reader::granting_all());
    let repo = memory_repo(Arc::clone(&reader));
    repo.upsert(public_group("duplicate", &["a"])).await.unwrap();
    let calls = reader.calls();

    repo.add_participant("duplicate", bot("a", ParticipantRole::Consultant))
        .await
        .unwrap();

    assert_eq!(reader.calls(), calls);
    assert_eq!(repo.get("duplicate").await.unwrap().participants.len(), 1);
}

#[tokio::test]
async fn policy_read_timeout_fails_closed_without_deadlock() {
    let reader = Arc::new(Reader::timing_out());
    let shared_gate = gate();
    let repo = wired_repo(Arc::clone(&shared_gate), &reader);

    let outcome = tokio::time::timeout(
        Duration::from_millis(250),
        repo.upsert(public_group("slow", &["a"])),
    )
    .await;

    assert!(outcome.is_err(), "the policy read must still be pending");
    assert!(repo.try_get("slow").await.unwrap().is_none());
    assert!(
        shared_gate.try_lock().is_ok(),
        "dropping the timed-out commit must release the Bot gate"
    );
}

#[tokio::test]
async fn admission_holds_the_bot_gate_until_the_group_write_commits() {
    let body = async {
        let reader = Arc::new(Reader::granting_all());
        reader.pause_between_facts_and_write();
        let shared_gate = gate();
        let repo = Arc::new(wired_repo(Arc::clone(&shared_gate), &reader));

        let entered = reader.entered.notified();
        let first = {
            let repo = Arc::clone(&repo);
            tokio::spawn(async move { repo.upsert(public_group("first", &["a"])).await })
        };
        entered.await;

        // The admitting commit holds the shared Bot gate while reading facts.
        assert!(
            shared_gate.try_lock().is_err(),
            "the admitting commit must hold the shared Bot gate"
        );

        let mut second = {
            let repo = Arc::clone(&repo);
            tokio::spawn(async move { repo.upsert(public_group("second", &["b"])).await })
        };
        assert!(
            tokio::time::timeout(Duration::from_millis(50), &mut second)
                .await
                .is_err(),
            "a competing group write must wait for the Bot gate"
        );
        assert!(
            shared_gate.try_lock().is_err(),
            "a revocation must not slip in while the gate is held"
        );

        reader.resume();
        first.await.unwrap().unwrap();
        second.await.unwrap().unwrap();
        assert!(shared_gate.try_lock().is_ok());
    };

    tokio::time::timeout(Duration::from_secs(5), body)
        .await
        .expect("the admission/gate protocol must not deadlock");
}

fn admission_event(event_id: &str, group_id: &str) -> bcs_service_api::port::repo::AppendEventRecord {
    use bcs_service_api::port::NewEvent;
    use bcs_service_api::types::{
        EventScope, EventSubject, EVENT_SCHEMA_VERSION_V1,
    };

    bcs_service_api::port::repo::AppendEventRecord {
        event: NewEvent {
            event_id: event_id.to_string(),
            event_type: "group.participant.added".to_string(),
            schema_version: EVENT_SCHEMA_VERSION_V1.to_string(),
            producer: "admission-test".to_string(),
            producer_key: event_id.to_string(),
            occurred_at: "2026-12-17T00:00:00.000Z".to_string(),
            subject: EventSubject {
                subject_type: "group".to_string(),
                id: group_id.to_string(),
            },
            scope: EventScope {
                group_id: Some(group_id.to_string()),
                ..EventScope::default()
            },
            stream_key: format!("group:{group_id}"),
            actor: None,
            correlation_id: None,
            causation_event_id: None,
            trace_id: None,
            data: std::collections::BTreeMap::new(),
        },
        recorded_at: "2026-12-17T00:00:00.000Z".to_string(),
        retention_until_ms: 4_000_000_000_000,
        env: "admission-env".to_string(),
    }
}

#[tokio::test]
async fn denied_admission_never_appends_the_candidate_event() {
    use bcs_event_store::MemoryEventStore;
    use bcs_service_api::port::repo::{
        EventRepoPort, GroupEventfulMutation,
    };

    let events = Arc::new(MemoryEventStore::new());
    let reader = Arc::new(Reader::granting_all());
    let repo = wired_repo(gate(), &reader).with_event_store(events.clone(), "admission-env");
    repo.upsert(public_group("events", &["a"])).await.unwrap();
    let before = repo.get("events").await.unwrap();

    reader.deny("b");
    let error = repo
        .commit_eventful_mutation_with_snapshot(
            bcs_service_api::port::repo::CommitGroupEventfulMutation {
                group_id: "events".to_string(),
                expected_version: before.version,
                mutated_at_ms: 1234,
                mutation: GroupEventfulMutation::AddParticipant {
                    participant: Participant::bot("b", ParticipantRole::Consultant),
                    actor_is_public: true,
                },
                event: Some(admission_event("evt-denied", "events")),
            },
        )
        .await
        .expect_err("the denied member must abort before the Event append");
    assert!(matches!(error, ServiceError::ExistNonPublicBots { .. }));

    let after = repo.get("events").await.unwrap();
    assert_eq!(after.version, before.version);
    assert_eq!(after.participants.len(), 1);
    assert!(
        events
            .get_event("evt-denied", "admission-env")
            .await
            .unwrap()
            .is_none()
    );
}

#[tokio::test]
async fn committed_revocation_before_the_group_write_denies_admission() {
    let body = async {
        let reader = Arc::new(Reader::new());
        let shared_gate = gate();
        let repo = Arc::new(wired_repo(Arc::clone(&shared_gate), &reader));

        // A policy write (revocation) takes the shared gate first.
        let revocation = Arc::clone(&shared_gate).lock_owned().await;
        let mut pending = {
            let repo = Arc::clone(&repo);
            tokio::spawn(async move { repo.upsert(public_group("revoked", &["b"])).await })
        };
        assert!(
            tokio::time::timeout(Duration::from_millis(50), &mut pending)
                .await
                .is_err(),
            "the group write must wait behind the present policy write"
        );

        reader.deny("b");
        drop(revocation);

        let error = pending
            .await
            .unwrap()
            .expect_err("the group write must observe the committed revocation");
        assert!(matches!(error, ServiceError::ExistNonPublicBots { .. }));
        assert!(repo.try_get("revoked").await.unwrap().is_none());
    };

    tokio::time::timeout(Duration::from_secs(5), body)
        .await
        .expect("the gate handoff must not deadlock");
}
