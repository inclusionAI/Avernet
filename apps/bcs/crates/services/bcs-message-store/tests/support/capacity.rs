//! Waiting is opt-in through the terminal transaction. Exercise repository
//! behavior independently of Run construction and the dispatch scheduler.
use bcs_db_api::{DbPlugin, DbStatement, DbTransactionStep, DbTransactionStepResult};
use bcs_db_local::LocalSqliteDbPlugin;
use bcs_domain::{DeliveryType, MessageAudience, MessageVisibilityDomain, NewMessage, SenderType};
use bcs_domain::message_delivery::{DeliveryFlowKind, MessageDeliveryStatus as Status, PersistedMessageDelivery as Row};
use bcs_message_store::{MemoryMessageRepo, MySqlMessageStore};
use bcs_service_api::port::repo::message_delivery::*;
use std::sync::{Arc, Mutex, atomic::{AtomicBool, Ordering}};

use super::migrations;

type Result<T = ()> = std::result::Result<T, Box<dyn std::error::Error>>;

fn command(id: &str, session: &str, kind: DeliveryType, limit: u32) -> AdmitMessageDeliveries {
    let key = format!("run-result:{id}");
    AdmitMessageDeliveries {
        message_id: key.clone(), now_ms: 100, expire_at_ms: Some(400),
        flow_kind: DeliveryFlowKind::System, display_message: None, event: None,
        message: NewMessage {
            group_id: "g".into(), session_id: session.into(), sender_id: "system".into(),
            sender_type: SenderType::System, message_type: "system".into(), content: serde_json::json!({"text":id}),
            client_msg_id: Some(key), created_at: 100, run_id: id.into(), owner_bot_id: Some("bot".into()),
            visibility_domain: MessageVisibilityDomain::ManagerWorker,
            audience: Some(MessageAudience::directed(["bot"]).unwrap()),
        },
        targets: vec![DeliveryAdmissionTarget { rejection: None, target_bot_id: "bot".into(), kind,
            max_queued: limit, run_id: None, semantic_projection_json: serde_json::json!({
                "version":1, "drain_context":true, "state_machine_run_result":id,
            }) }],
    }
}

fn change(mut row: Row, status: Status, at: i64) -> DeliveryCompareAndSet {
    let expected_state_version = row.state.state_version;
    row.state.status = status;
    row.state.state_version += 1;
    row.updated_at_ms = at;
    row.available_at_ms = at;
    if status == Status::Queued { row.wait_reason = None; }
    if status.is_terminal() { row.terminal_at_ms = Some(at); }
    DeliveryCompareAndSet { expected_state_version, delivery: row }
}

enum Store {
    Memory(MemoryMessageRepo),
    Sql(MySqlMessageStore),
}

impl Store {
    fn repo(&self) -> &dyn MessageDeliveryRepoPort {
        match self { Self::Memory(r) => r, Self::Sql(r) => r }
    }

    async fn terminal(&self, c: AdmitMessageDeliveries) -> Result<Row> {
        let mut result = match self {
            Self::Memory(r) => r.compose_run_result_transaction(Some(c), vec![], || Ok(())).await?,
            Self::Sql(r) => r.compose_run_result_transaction(Some(c), vec![], vec![]).await?,
        };
        Ok(result.remove(0).deliveries.remove(0))
    }
}

async fn database(db: &dyn DbPlugin) -> Result {
    migrations::run_sqlite_migrations(db).await?;
    db.execute(DbStatement::new("INSERT INTO bcs_group_sessions (session_id, group_id, env, participants)
        VALUES ('a','g','dev','[]'),('b','g','dev','[]'),('c','g','dev','[]'),('d','g','dev','[]')")).await?;
    Ok(())
}

async fn stores() -> Result<[Store; 2]> {
    let db = Arc::new(LocalSqliteDbPlugin::new()?);
    database(db.as_ref()).await?;
    Ok([Store::Memory(MemoryMessageRepo::new().with_environment("dev".into())),
        Store::Sql(MySqlMessageStore::sqlite(db, "dev".into()))])
}

#[tokio::test]
async fn release_invalidates_an_already_due_full_snapshot_before_deferral() -> Result {
    for store in stores().await? {
        let repo = store.repo();
        let holder = repo.admit(command("holder", "a", DeliveryType::Send, 1)).await?.deliveries.remove(0);
        store.terminal(command("result", "b", DeliveryType::Send, 1)).await?;
        let snapshot = repo.waiting_capacity(110, 32).await?.remove(0);
        assert_eq!(snapshot.queued, 1);
        // The full scan has read its candidate but has not yet committed its
        // backoff. An intervening release must invalidate even a due row.
        repo.commit_transition(vec![change(holder, Status::Cancelled, 111)], None).await?;
        let mut stale = change(snapshot.delivery, Status::WaitingCapacity, 112);
        stale.delivery.available_at_ms = 612;
        assert!(matches!(repo.commit_transition(vec![stale], None).await, Err(MessageDeliveryRepoError::Conflict)));
        let due = repo.waiting_capacity(113, 32).await?.remove(0);
        assert_eq!(due.queued, 0);
        assert!(repo.promote_waiting(change(due.delivery, Status::Queued, 113), 0, 1).await?);
    }
    Ok(())
}

#[tokio::test]
async fn stale_backoff_does_not_roll_back_another_waiter_or_change_its_deadline() -> Result {
    for store in stores().await? {
        let repo = store.repo();
        for id in ["holder1", "holder2"] {
            repo.admit(command(id, "a", DeliveryType::Send, 2)).await?;
        }
        let first = store.terminal(command("cancel", "b", DeliveryType::Send, 2)).await?;
        let second = store.terminal(command("live", "c", DeliveryType::Send, 2)).await?;
        let mut hint = change(second.clone(), Status::WaitingCapacity, 110);
        hint.delivery.available_at_ms = 300;
        hint.delivery.expire_at_ms = None;
        let stale = change(first.clone(), Status::WaitingCapacity, 110);
        repo.commit_transition(vec![change(first.clone(), Status::Cancelled, 109)], None).await?;
        // Strict transitions remain atomic. Advisory check times are independent.
        assert!(matches!(repo.commit_transition(vec![stale.clone(), hint.clone()], None).await,
            Err(MessageDeliveryRepoError::Conflict)));
        repo.defer_waiting(vec![stale, hint]).await?;
        assert_eq!(repo.get_delivery(&first.delivery_id).await?.unwrap().state.status, Status::Cancelled);
        let held = repo.get_delivery(&second.delivery_id).await?.unwrap();
        assert_eq!(held.available_at_ms, 300);
        assert_eq!(held.state.state_version, 2);
        assert_eq!(held.expire_at_ms, Some(400));
        assert_eq!(held.attempt_no, 0);
    }
    Ok(())
}

#[tokio::test]
async fn waiting_transitions_cannot_clear_or_extend_the_original_deadline() -> Result {
    for store in stores().await? {
        let repo = store.repo();
        repo.admit(command("holder", "a", DeliveryType::Send, 1)).await?;
        let waiting = store.terminal(command("live", "b", DeliveryType::Send, 1)).await?;
        let other = store.terminal(command("cancel", "c", DeliveryType::Send, 1)).await?;
        let mut hint = change(waiting.clone(), Status::WaitingCapacity, 110);
        hint.delivery.expire_at_ms = None;
        hint.delivery.available_at_ms = 200;
        repo.commit_transition(vec![hint], None).await?;
        let held = repo.get_delivery(&waiting.delivery_id).await?.unwrap();
        assert_eq!((held.available_at_ms, held.expire_at_ms), (200, Some(400)));

        // Mixed transactions must enforce the same rule as a pure deferral.
        let mut later = change(held, Status::WaitingCapacity, 210);
        later.delivery.expire_at_ms = Some(800);
        later.delivery.available_at_ms = 300;
        repo.commit_transition(vec![later, change(other, Status::Cancelled, 210)], None).await?;
        let held = repo.get_delivery(&waiting.delivery_id).await?.unwrap();
        assert_eq!((held.available_at_ms, held.expire_at_ms), (300, Some(400)));
        assert_eq!(repo.waiting_capacity(300, 32).await?.len(), 1);
        assert!(repo.waiting_capacity(401, 32).await?.is_empty());
    }
    Ok(())
}

#[tokio::test]
async fn consecutive_releases_do_not_starve_a_waiter_during_authorization() -> Result {
    for store in stores().await? {
        let repo = store.repo();
        let first = repo.admit(command("first", "a", DeliveryType::Send, 2)).await?.deliveries.remove(0);
        let second = repo.admit(command("second", "a", DeliveryType::Send, 2)).await?.deliveries.remove(0);
        let original = store.terminal(command("result", "b", DeliveryType::Send, 2)).await?;
        repo.commit_transition(vec![change(first, Status::Cancelled, 110)], None).await?;
        let checking = repo.waiting_capacity(111, 32).await?.remove(0);
        assert_eq!(checking.queued, 1);
        // Another lane may continuously fill and release its spare slot while
        // authorization is in flight. The first reserved slot stays free.
        repo.commit_transition(vec![change(second, Status::Cancelled, 112)], None).await?;
        for i in 0..3 {
            let later = command(&format!("later-{i}"), "c", DeliveryType::Send, 2);
            let holder = repo.admit(later).await?.deliveries.remove(0);
            assert_eq!(holder.state.status, Status::Queued);
            repo.commit_transition(vec![change(holder, Status::Cancelled, 113 + i)], None).await?;
        }
        assert!(repo.promote_waiting(change(checking.delivery, Status::Queued, 120), 0, 2).await?);
        let queued = repo.get_delivery(&original.delivery_id).await?.unwrap();
        assert_eq!(queued.state.status, Status::Queued);
        assert_eq!(queued.attempt_no, 0);
        assert!(repo.waiting_capacity(121, 32).await?.is_empty());
    }
    Ok(())
}

#[tokio::test]
async fn two_releases_favor_older_lane_heads_and_preserve_permission_backoff() -> Result {
    use bcs_domain::message_delivery::DeliveryWaitReason;
    for store in stores().await? {
        let repo = store.repo();
        let mut holders = vec![];
        for i in 0..5 {
            let c = command(&format!("holder-{i}"), "a", DeliveryType::Send, 5);
            holders.push(repo.admit(c).await?.deliveries.remove(0));
        }
        let mut pending = vec![];
        for (id, session, time) in [("old", "b", 100), ("same", "b", 101), ("auth", "c", 102), ("other", "d", 103)] {
            let mut c = command(id, session, DeliveryType::Send, 5);
            c.now_ms = time;
            c.message.created_at = time as u64;
            let mut delay = change(store.terminal(c).await?, Status::WaitingCapacity, 110);
            delay.delivery.available_at_ms = 300;
            if id == "auth" { delay.delivery.wait_reason = Some(DeliveryWaitReason::RetryBackoff); }
            pending.push(delay);
        }
        repo.commit_transition(pending, None).await?;
        let mut fresh = command("fresh", "a", DeliveryType::Send, 5);
        fresh.now_ms = 130;
        fresh.message.created_at = 130;
        store.terminal(fresh).await?;
        repo.commit_transition(holders.drain(..2).map(|r| change(r, Status::Cancelled, 140)).collect(), None).await?;
        let page = repo.waiting_capacity(140, 32).await?;
        assert_eq!(page.iter().map(|c| c.delivery.session_id.as_str()).collect::<Vec<_>>(), ["b", "d", "a"]);
        for c in page.into_iter().take(2) {
            assert!(repo.promote_waiting(change(c.delivery, Status::Queued, 141), 0, 5).await?);
        }
        for id in ["same", "auth"] {
            let row = repo.lookup(DeliveryLookup::Message(format!("run-result:{id}"))).await?.remove(0);
            assert_eq!(row.available_at_ms, 300);
            assert_eq!(row.state.state_version, 2);
        }
        // Even after a read retry comes due, releasing slots must not reset
        // its exponential delay or invalidate a check already in progress.
        repo.commit_transition(holders.into_iter().map(|r| change(r, Status::Cancelled, 310)).collect(), None).await?;
        let auth = repo.lookup(DeliveryLookup::Message("run-result:auth".into())).await?.remove(0);
        assert_eq!((auth.available_at_ms, auth.state.state_version), (300, 2));
    }
    Ok(())
}

async fn setup(store: &Store) -> Result<(Row, Row, Row)> {
    let repo = store.repo();
    let occupied = repo.admit(command("occupant", "a", DeliveryType::Send, 1)).await?.deliveries.remove(0);
    let mut old = command("old", "b", DeliveryType::Inject, 1);
    old.expire_at_ms = Some(120);
    repo.admit(old).await?;
    let before = repo.admit(command("before", "b", DeliveryType::Inject, 1)).await?.deliveries.remove(0);
    let waiting = store.terminal(command("first", "b", DeliveryType::Send, 1)).await?;
    assert_eq!(waiting.state.status, Status::WaitingCapacity);
    assert_eq!(repo.bounded_contexts(&waiting.delivery_id, 8).await?.total, 0);
    let after = repo.admit(command("after", "b", DeliveryType::Inject, 1)).await?.deliveries.remove(0);
    Ok((occupied, before, after))
}

async fn capacity_contract(store: Store) -> Result {
    let repo = store.repo();
    let (occupied, before, after) = setup(&store).await?;
    let page = repo.waiting_capacity(110, 32).await?;
    assert_eq!(page.len(), 1);
    assert_eq!(page[0].queued, 1);
    let waiting = page[0].delivery.clone();
    assert_eq!(repo.lookup(DeliveryLookup::LanePending { bot: "bot".into(), session: "b".into() }).await?[0].delivery_id, waiting.delivery_id);
    assert_eq!(repo.active_count("bot").await?, 0);
    let statistics = repo.queue_statistics().await?;
    let wait_stat = statistics.iter().find(|r| r.status == "waiting_capacity").unwrap();
    assert_eq!((wait_stat.count, wait_stat.oldest_created_at_ms), (1, Some(100)));
    assert_eq!(repo.queued_heads("bot", "", 10).await?.len(), 1);
    assert!(!repo.promote_waiting(change(waiting.clone(), Status::Queued, 110), 0, 1).await?);

    // Neither the business key nor a copied System projection can opt in.
    let copied = repo.admit(command("copy", "b", DeliveryType::Send, 1)).await?.deliveries.remove(0);
    assert_eq!(copied.state.status, Status::RejectedCapacity);
    assert!(repo.promote_waiting(change(copied.clone(), Status::Queued, 110), 0, 2).await.is_err());
    assert!(repo.commit_transition(vec![change(copied, Status::WaitingCapacity, 110)], None).await.is_err());
    assert!(repo.commit_transition(vec![change(waiting.clone(), Status::Queued, 110)], None).await.is_err());

    let mut defer = change(waiting.clone(), Status::WaitingCapacity, 110);
    defer.delivery.available_at_ms = 300;
    repo.commit_transition(vec![defer.clone()], None).await?;
    assert!(repo.waiting_capacity(119, 32).await?.is_empty());
    repo.commit_transition(vec![change(occupied, Status::Cancelled, 120)], None).await?;
    let woken = repo.waiting_capacity(120, 32).await?.remove(0);
    assert_eq!((woken.queued, woken.delivery.state.state_version), (0, defer.delivery.state.state_version + 1));
    assert_eq!(woken.delivery.attempt_no, 0);
    let stale = change(defer.delivery, Status::WaitingCapacity, 121);
    assert!(matches!(repo.commit_transition(vec![stale], None).await, Err(MessageDeliveryRepoError::Conflict)));

    let promote = change(woken.delivery, Status::Queued, 125);
    // Even if capacity increases, a same-lane successor cannot take a
    // slot or steal context. A subsequent reduction could deadlock FIFO.
    let later = repo.admit(command("later", "b", DeliveryType::Send, 3)).await?.deliveries.remove(0);
    assert_eq!(later.state.status, Status::RejectedCapacity);
    assert!(matches!(repo.promote_waiting(promote.clone(), 1, 2).await, Err(MessageDeliveryRepoError::Conflict)));
    let mut sent = promote.clone();
    sent.delivery.attempt_no = 1;
    assert!(repo.promote_waiting(sent, 0, 1).await.is_err());
    assert!(repo.promote_waiting(promote, 0, 1).await?);
    let bound = repo.bounded_contexts(&waiting.delivery_id, 8).await?;
    assert_eq!(bound.total, 1);
    assert_eq!(bound.rows[0].delivery_id, before.delivery_id);
    assert_eq!(repo.get_delivery(&after.delivery_id).await?.unwrap().state.status, Status::PendingContext);

    let second = store.terminal(command("second", "b", DeliveryType::Send, 1)).await?;
    let mut policy = repo.load_policy().await?;
    policy.version += 1;
    policy.policy.defaults.max_queued = 2;
    repo.replace_policy(0, policy).await?;
    let mut stale = command("policy-change", "b", DeliveryType::Send, 2);
    stale.targets[0].semantic_projection_json["policy_version"] = 0.into();
    assert!(store.terminal(stale.clone()).await.is_err());
    stale.targets[0].semantic_projection_json["policy_version"] = 1.into();
    let third = store.terminal(stale).await?;
    assert_eq!(third.state.status, Status::WaitingCapacity);
    assert_eq!(repo.waiting_capacity(130, 32).await?.len(), 1, "only the first waiter in a lane is eligible");
    assert!(repo.lane_blocked(&third).await?);
    assert!(!repo.promote_waiting(change(third.clone(), Status::Queued, 130), 1, 2).await?);
    assert!(repo.promote_waiting(change(second.clone(), Status::Queued, 130), 0, 2).await.is_err());
    assert!(repo.promote_waiting(change(second.clone(), Status::Queued, 130), 1, 2).await?);
    assert_eq!(repo.bounded_contexts(&second.delivery_id, 8).await?.rows[0].delivery_id, after.delivery_id);
    assert!(repo.waiting_capacity(400, 32).await?.is_empty());
    assert!(repo.work_batch(DeliveryWorkBatch::Expired, 400, "", 32).await?.iter().any(|d| d.delivery_id == third.delivery_id));
    assert!(repo.promote_waiting(change(third.clone(), Status::Queued, 400), 1, 3).await.is_err());
    repo.commit_transition(vec![change(third.clone(), Status::Expired, 400)], None).await?;
    assert!(repo.promote_waiting(change(third, Status::Queued, 390), 1, 3).await.is_err());
    Ok(())
}

#[tokio::test]
async fn memory_waiting_capacity_contract() -> Result {
    capacity_contract(Store::Memory(MemoryMessageRepo::new().with_environment("dev".into()))).await
}

#[tokio::test]
async fn sqlite_waiting_capacity_contract() -> Result {
    let db = Arc::new(LocalSqliteDbPlugin::new()?);
    database(db.as_ref()).await?;
    capacity_contract(Store::Sql(MySqlMessageStore::sqlite(db, "dev".into()))).await
}

#[tokio::test]
async fn promotion_preserves_existing_context_and_spare_capacity_on_another_lane() -> Result {
    for store in stores().await? {
        let repo = store.repo();
        let prior = repo.admit(command("prior", "b", DeliveryType::Inject, 1)).await?.deliveries.remove(0);
        let carrier = store.terminal(command("carrier", "b", DeliveryType::Send, 1)).await?;
        assert_eq!(carrier.expire_at_ms, None, "immediately admitted results keep their existing TTL contract");
        let waiting = store.terminal(command("wait", "b", DeliveryType::Send, 1)).await?;
        let later = repo.admit(command("other", "a", DeliveryType::Send, 3)).await?.deliveries.remove(0);
        assert_eq!(later.state.status, Status::Queued, "spare slots remain usable by other Sessions");
        assert!(!repo.promote_waiting(change(waiting.clone(), Status::Queued, 120), 0, 1).await?);
        assert!(repo.promote_waiting(change(waiting.clone(), Status::Queued, 120), 0, 3).await?);
        assert_eq!(repo.bounded_contexts(&waiting.delivery_id, 8).await?.total, 0);
        assert_eq!(repo.bounded_contexts(&carrier.delivery_id, 8).await?.rows[0].delivery_id, prior.delivery_id);
        assert_eq!(repo.queued_heads("bot", "a", 8).await?[0].delivery_id, carrier.delivery_id);
    }
    Ok(())
}

struct Probe {
    db: Arc<dyn DbPlugin>,
    queries: Mutex<Vec<(DbStatement, usize)>>,
    writes: Mutex<Vec<usize>>,
    lose_commit: AtomicBool,
    stale_count: Mutex<Option<(i64, i64, i64)>>,
}

#[async_trait::async_trait]
impl DbPlugin for Probe {
    async fn query(&self, s: DbStatement) -> bcs_db_api::DbResult<Vec<bcs_db_api::DbRow>> {
        if s.sql().starts_with("SELECT COUNT(*) AS total, COUNT(CASE") {
            let count = self.stale_count.lock().unwrap().take();
            if let Some((total, waiting, lane)) = count {
                return self.db.query(DbStatement::with_params("SELECT ? AS total, ? AS waiting, ? AS lane_waiters",
                    vec![total.into(), waiting.into(), lane.into()])).await;
            }
        }
        let rows = self.db.query(s.clone()).await?;
        self.queries.lock().unwrap().push((s, rows.len()));
        Ok(rows)
    }
    async fn execute(&self, s: DbStatement) -> bcs_db_api::DbResult<bcs_db_api::DbExecuteResult> {
        self.db.execute(s).await
    }
    async fn transaction(&self, steps: Vec<DbTransactionStep>) -> bcs_db_api::DbResult<Vec<DbTransactionStepResult>> {
        self.writes.lock().unwrap().push(steps.len());
        let result = self.db.transaction(steps).await?;
        if self.lose_commit.swap(false, Ordering::SeqCst) {
            return Err(bcs_db_api::DbError::Backend("lost commit confirmation".into()));
        }
        Ok(result)
    }
    async fn health_check(&self) -> bcs_db_api::DbResult<bcs_db_api::DbHealth> { self.db.health_check().await }
}

impl Probe {
    fn new(db: Arc<dyn DbPlugin>) -> Arc<Self> {
        Arc::new(Self { db, queries: Mutex::default(), writes: Mutex::default(),
            lose_commit: AtomicBool::new(false), stale_count: Mutex::default() })
    }
}

#[tokio::test]
async fn sqlite_full_result_admission_does_not_load_pending_contexts() -> Result {
    let db = Probe::new(Arc::new(LocalSqliteDbPlugin::new()?));
    database(db.db.as_ref()).await?;
    let store = Store::Sql(MySqlMessageStore::sqlite(db.clone(), "dev".into()));
    let repo = store.repo();
    for i in 0..8 {
        repo.admit(command(&format!("prior-{i}"), "b", DeliveryType::Inject, 1)).await?;
    }
    let holder = store.terminal(command("holder", "a", DeliveryType::Send, 1)).await?;
    let reads = || db.queries.lock().unwrap().iter().filter(|(q, _)| q.sql().contains("pending_context"))
        .map(|(_, count)| *count).collect::<Vec<_>>();
    db.queries.lock().unwrap().clear();
    let waiting = store.terminal(command("result", "b", DeliveryType::Send, 1)).await?;
    let rejected = store.terminal(command("excess", "b", DeliveryType::Send, 1)).await?;
    assert_eq!(waiting.state.status, Status::WaitingCapacity);
    assert_eq!(rejected.state.status, Status::RejectedCapacity);
    assert!(reads().is_empty());
    repo.commit_transition(vec![change(holder, Status::Cancelled, 110)], None).await?;
    let woken = repo.waiting_capacity(111, 32).await?.remove(0);
    assert!(repo.promote_waiting(change(woken.delivery, Status::Queued, 112), 0, 1).await?);
    assert_eq!(repo.bounded_contexts(&waiting.delivery_id, 8).await?.total, 8);

    repo.admit(command("extra", "c", DeliveryType::Inject, 2)).await?;
    db.queries.lock().unwrap().clear();
    let direct = store.terminal(command("direct", "c", DeliveryType::Send, 2)).await?;
    assert_eq!(direct.state.status, Status::Queued);
    assert_eq!(reads(), [1]);
    assert_eq!(repo.bounded_contexts(&direct.delivery_id, 8).await?.total, 1);
    Ok(())
}

#[tokio::test]
async fn sqlite_stale_full_snapshot_cannot_impose_waiting_ttl_on_a_free_slot() -> Result {
    let db = Probe::new(Arc::new(LocalSqliteDbPlugin::new()?));
    database(db.db.as_ref()).await?;
    let store = Store::Sql(MySqlMessageStore::sqlite(db.clone(), "dev".into()));
    let private = command("free", "b", DeliveryType::Send, 2);
    // Both snapshots demand waiting, but another writer has already released
    // the queued slots or cleared the earlier waiter in the same Session.
    for snapshot in [(2, 0, 0), (1, 1, 1)] {
        *db.stale_count.lock().unwrap() = Some(snapshot);
        let error = store.terminal(private.clone()).await.unwrap_err();
        assert!(matches!(error.downcast_ref::<MessageDeliveryRepoError>(), Some(MessageDeliveryRepoError::Conflict)));
        assert!(store.repo().lookup(DeliveryLookup::Message(private.message_id.clone())).await?.is_empty());
    }
    let admitted = store.terminal(private).await?;
    assert_eq!(admitted.source_session_seq, 1);
    assert_eq!(admitted.state.status, Status::Queued);
    assert_eq!(admitted.expire_at_ms, None);
    Ok(())
}

#[tokio::test]
async fn sqlite_stale_ordinary_admission_cannot_take_a_reserved_slot() -> Result {
    let db = Probe::new(Arc::new(LocalSqliteDbPlugin::new()?));
    database(db.db.as_ref()).await?;
    let store = Store::Sql(MySqlMessageStore::sqlite(db.clone(), "dev".into()));
    let repo = store.repo();
    let (occupied, _, _) = setup(&store).await?;
    repo.commit_transition(vec![change(occupied, Status::Cancelled, 120)], None).await?;
    let later = command("stale", "a", DeliveryType::Send, 1);
    *db.stale_count.lock().unwrap() = Some((0, 0, 0));
    assert!(matches!(repo.admit(later.clone()).await, Err(MessageDeliveryRepoError::Conflict)));
    assert!(repo.lookup(DeliveryLookup::Message(later.message_id.clone())).await?.is_empty());
    let retry = repo.admit(later).await?;
    assert_eq!(retry.message.session_seq, 2);
    assert_eq!(retry.deliveries[0].state.status, Status::RejectedCapacity);
    let waiting = repo.waiting_capacity(130, 32).await?.remove(0);
    assert!(repo.promote_waiting(change(waiting.delivery, Status::Queued, 130), 0, 1).await?);
    let private = command("released", "b", DeliveryType::Send, 1);
    *db.stale_count.lock().unwrap() = Some((1, 1, 0));
    let error = store.terminal(private.clone()).await.unwrap_err();
    assert!(matches!(error.downcast_ref::<MessageDeliveryRepoError>(), Some(MessageDeliveryRepoError::Conflict)));
    assert!(repo.lookup(DeliveryLookup::Message(private.message_id.clone())).await?.is_empty());
    assert_eq!(store.terminal(private).await?.state.status, Status::WaitingCapacity);
    Ok(())
}

#[tokio::test]
async fn sqlite_promotion_rollback_and_lost_commit_survive_restart() -> Result {
    let file = tempfile::NamedTempFile::new()?;
    let reopen = || LocalSqliteDbPlugin::new_file(file.path());
    let (waiting, inject) = {
        let db = Arc::new(reopen()?);
        database(db.as_ref()).await?;
        let store = Store::Sql(MySqlMessageStore::sqlite(db, "dev".into()));
        let (occupied, inject, _) = setup(&store).await?;
        store.repo().commit_transition(vec![change(occupied, Status::Cancelled, 120)], None).await?;
        (store.repo().waiting_capacity(130, 32).await?.remove(0).delivery, inject)
    };
    let promote = change(waiting.clone(), Status::Queued, 130);
    {
        let db = Probe::new(Arc::new(reopen()?));
        let repo = MySqlMessageStore::sqlite(db.clone(), "dev".into());
        db.execute(DbStatement::new("CREATE TRIGGER fail_bind BEFORE UPDATE ON bcs_message_deliveries
            WHEN NEW.status='bound' BEGIN SELECT RAISE(ABORT,'bind failed'); END")).await?;
        assert!(matches!(repo.promote_waiting(promote.clone(), 0, 1).await, Err(MessageDeliveryRepoError::Storage(_))));
        assert_eq!(repo.waiting_capacity(130, 32).await?[0].delivery.state, waiting.state);
        assert_eq!(repo.get_delivery(&inject.delivery_id).await?.unwrap().state, inject.state);
        db.execute(DbStatement::new("DROP TRIGGER fail_bind")).await?;
        db.lose_commit.store(true, Ordering::SeqCst);
        assert!(matches!(repo.promote_waiting(promote.clone(), 0, 1).await, Err(MessageDeliveryRepoError::Storage(_))));
        assert!(!db.lose_commit.load(Ordering::SeqCst));
        assert_eq!(*db.writes.lock().unwrap(), [4, 4]);
    }
    let repo = MySqlMessageStore::sqlite(Arc::new(reopen()?), "dev".into());
    let rows = repo.lookup(DeliveryLookup::Message(waiting.source_message_id.clone())).await?;
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0].state, promote.delivery.state);
    assert_eq!(rows[0].run_id, waiting.run_id);
    assert_eq!(rows[0].delivery_id, waiting.delivery_id);
    assert_eq!(repo.bounded_contexts(&waiting.delivery_id, 8).await?.rows[0].delivery_id, inject.delivery_id);
    assert!(matches!(repo.promote_waiting(promote, 0, 1).await, Err(MessageDeliveryRepoError::Conflict)));
    assert!(repo.waiting_capacity(130, 32).await?.is_empty());
    Ok(())
}

#[tokio::test]
async fn sqlite_capacity_scan_is_bounded_and_advances_under_continuous_load() -> Result {
    let db = Probe::new(Arc::new(LocalSqliteDbPlugin::new()?));
    database(db.db.as_ref()).await?;
    let repo = MySqlMessageStore::sqlite(db.clone(), "dev".into());
    assert!(repo.waiting_capacity(100, 1000).await?.is_empty());
    assert_eq!(db.queries.lock().unwrap().len(), 1);
    db.execute(DbStatement::new("WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x<10000)
        INSERT INTO bcs_message_deliveries (delivery_id,env,source_message_id,target_bot_id,session_id,group_id,
         source_session_seq,flow_kind,kind,status,state_version,may_have_been_sent,available_at_ms,created_at_ms,
         updated_at_ms,attempt_no,semantic_projection_json,run_id,idempotency_key)
        SELECT printf('d%05d',x),'dev',printf('m%05d',x),printf('bot%02d',x%8),printf('s%05d',x),'g',
         x,'system','send',CASE WHEN x<=64 THEN 'waiting_capacity' WHEN x<=128 THEN 'queued' ELSE 'completed' END,
         1,0,1,1,1,0,'{}',printf('r%05d',x),printf('r%05d',x) FROM n")).await?;
    let mut seen = std::collections::BTreeSet::new();
    for _ in 0..2 {
        db.queries.lock().unwrap().clear();
        let page = repo.waiting_capacity(100, 1000).await?;
        let queries = db.queries.lock().unwrap().clone();
        assert_eq!(page.len(), 32);
        assert_eq!(queries.len(), 2);
        assert_eq!((queries[0].1, queries[1].1), (32, 8));
        let q = &queries[0].0;
        let plan = db.db.query(DbStatement::with_params(format!("EXPLAIN QUERY PLAN {}", q.sql()), q.params().to_vec())).await?;
        let detail = plan.iter().map(|r| bcs_db_api::db_get_column::<String>(r, "detail").unwrap()).collect::<Vec<_>>().join("; ");
        eprintln!("waiting capacity plan: {detail}");
        assert!(detail.contains("idx_delivery_schedule"), "{detail}");
        assert!(detail.contains("idx_delivery_heads"), "{detail}");
        assert!(!detail.contains("USE TEMP B-TREE"), "{detail}");
        let mut pending = vec![];
        for c in page {
            assert_eq!(c.queued, 8);
            assert!(seen.insert(c.delivery.delivery_id.clone()));
            let mut defer = change(c.delivery, Status::WaitingCapacity, 100);
            defer.delivery.available_at_ms = 600;
            pending.push(defer);
        }
        repo.defer_waiting(pending).await?;
        assert_eq!(db.queries.lock().unwrap().len(), 2);
    }
    assert_eq!(*db.writes.lock().unwrap(), [32, 32]);
    assert_eq!(seen.len(), 64);
    assert!(repo.waiting_capacity(599, 32).await?.is_empty());
    let next = repo.waiting_capacity(600, 32).await?;
    assert_eq!(next.len(), 32);
    assert!(next.iter().all(|c| c.delivery.attempt_no == 0 && c.delivery.state.state_version == 2));
    Ok(())
}
