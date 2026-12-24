//! A session's turns share one `ev(sid)` stream. Reading a new turn must not
//! depend on how much output the earlier turns left there.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "provider regression assertions")]
mod common;
mod task_feed_support;

use bcs_dist_model::*;
use bcs_dist_store::{
    inbox::{InboxProducerConfig, StoreInboxProducer},
    task_feed::StoreTaskFeed,
};
use bcs_service_api::port::repo::distributed::{
    common::{IdempotentWrite, StoreError},
    inbox::*,
    result::*,
    session::EffectKind,
    task_feed::*,
};
use bcs_store_api::{document::DocumentStorePlugin, stream::StreamStorePlugin};
use common::*;
use futures::StreamExt;
use std::{num::NonZeroU32, ops::Bound, sync::Arc, sync::atomic::Ordering};
use task_feed_support::*;

/// Working, two text events and the terminal event.
const EVENTS_PER_TURN: usize = 4;
/// 81 short turns leave 324 rows, beyond the 224 a restore may scan.
const PRIOR_TURNS: u64 = 81;

struct Session {
    f: Fixture,
    feed: StoreTaskFeed,
    producer: StoreInboxProducer,
    /// Newest row of `ev(sid)`.
    tail: Option<EventId>,
    commit: u64,
}

impl Session {
    async fn new() -> Self {
        let f = Fixture::new().await;
        let producer = StoreInboxProducer::new(
            Arc::new(
                bcs_dist_store::budget::SharedScanBudget::new(
                    bcs_dist_store::budget::ScanBudgetConfig::default(),
                )
                .unwrap(),
            ),
            Arc::new(bcs_dist_projection::OutputProjectionService),
            f.storage.clone(),
            f.storage.clone(),
            f.storage.clone(),
            f.layout.clone(),
            Arc::new(FixedClock(1_794_371_200_123)),
            InboxProducerConfig::new(BackendId("tbase".into())),
        )
        .unwrap();
        let feed = f.reopen();
        Self { f, feed, producer, tail: None, commit: 0 }
    }

    fn tid(turn: u64) -> Tid {
        Tid(format!("{SID}.turn{turn:04}"))
    }

    /// Admits the Start of one turn through the real Inbox provider.
    async fn submit(&self, turn: u64) -> Tid {
        let tid = Self::tid(turn);
        let mut input = user_input(&format!("start-{turn:04}"), "hello");
        input.tid = tid.clone();
        let mut initial = task();
        initial.tid = tid.clone();
        let outcome = self
            .producer
            .admit(AdmitRequest {
                scope: scope(),
                input,
                create_session: (turn == 1).then(|| spec("grp-research-01")),
                create_task: Some(initial),
            })
            .await
            .unwrap();
        assert!(matches!(outcome, AdmitOutcome::Accepted(_)), "{outcome:?}");
        tid
    }

    async fn stored(&self, tid: &Tid) -> serde_json::Value {
        self.f.storage.read_document(&self.f.layout.task(tid).unwrap()).await.unwrap().unwrap().value
    }

    async fn working(&mut self, tid: &Tid) -> PublishCommittedWorking {
        self.commit += 1;
        let mut snapshot = self.feed.load_snapshot(&scope(), tid).await.unwrap().unwrap();
        snapshot.source_commit = CommitSeq(self.commit);
        snapshot.content.status = TaskStatus::Working;
        let event = OutputEvent {
            hop: HopMetadata::new(1100, Some("trace-a".into())),
            tid: tid.clone(),
            id: event_id(self.commit, 1),
            body: OutputBody::Status { status: TaskStatus::Working, detail: Default::default() },
        };
        snapshot.snapshot_event_id = Some(event.id);
        let previous = self.tail;
        let source = self
            .f
            .commit(self.commit, vec![EffectKind::PublishWorking {
                previous,
                event: event.clone(),
                snapshot: snapshot.clone(),
            }])
            .await
            .remove(0);
        PublishCommittedWorking { source, previous, event, snapshot }
    }

    async fn publish_working(&mut self, tid: &Tid) -> OutputEvent {
        let request = self.working(tid).await;
        let event = request.event.clone();
        assert_eq!(self.feed.publish_working(request).await.unwrap(), IdempotentWrite::Applied);
        self.tail = Some(event.id);
        event
    }

    async fn append_text(&mut self, tid: &Tid) -> Vec<OutputEvent> {
        self.commit += 1;
        let events: Vec<_> = text_events(self.commit)
            .into_iter()
            .map(|event| OutputEvent { tid: tid.clone(), ..event })
            .collect();
        let request = self.f.append_request(self.commit, self.tail, events.clone()).await;
        assert_eq!(self.feed.append(request).await.unwrap(), AppendOutcome::Appended);
        self.tail = events.last().map(|event| event.id);
        events
    }

    async fn complete(&mut self, tid: &Tid) -> OutputEvent {
        self.commit += 1;
        let stored = self.feed.load_snapshot(&scope(), tid).await.unwrap().unwrap();
        let display = hello_snapshot(self.commit, event_id(self.commit, 1)).content.snapshot;
        let record = FinalTaskRecord {
            detail: Default::default(),
            schema_version: 2,
            scope: scope(),
            sid: Sid(SID.into()),
            tid: tid.clone(),
            status: TerminalStatus::Completed,
            snapshot: display.clone(),
            result: Payload::Inline(serde_json::json!({"done": true})),
            source_commit: CommitSeq(self.commit),
            finalized_at: TimestampMillis(42),
        };
        let sources = self.f.commit(self.commit, vec![EffectKind::SaveResult { record: record.clone() }]).await;
        let SavedResult::Saved(reference) = self.f.archive.save_final(sources[0].clone(), record).await.unwrap()
        else {
            panic!("saved result")
        };
        self.commit += 1;
        let event = OutputEvent {
            hop: HopMetadata::new(4100, Some("trace-a".into())),
            id: event_id(self.commit, 1),
            tid: tid.clone(),
            body: OutputBody::Terminal { detail: Default::default(), status: TerminalStatus::Completed, result_ref: reference.clone() },
        };
        let mut snapshot = stored;
        snapshot.source_commit = CommitSeq(self.commit);
        snapshot.snapshot_event_id = Some(event.id);
        snapshot.output_usage.cumulative_bytes = 9;
        snapshot.content.status = TaskStatus::Completed;
        snapshot.content.snapshot = display;
        snapshot.content.result_ref = Some(reference);
        let previous = self.tail;
        let sources = self
            .f
            .commit(self.commit, vec![
                EffectKind::AppendEvents { previous, events: vec![event.clone()] },
                EffectKind::PublishSnapshot { snapshot: snapshot.clone() },
            ])
            .await;
        let append = AppendCommittedEvents { source: sources[0].clone(), previous, events: vec![event.clone()] };
        assert_eq!(self.feed.append(append).await.unwrap(), AppendOutcome::Appended);
        self.tail = Some(event.id);
        let publish = PublishCommittedSnapshot { source: sources[1].clone(), snapshot };
        assert_eq!(self.feed.publish(publish).await.unwrap(), PublishOutcome::Published);
        event
    }

    /// One whole earlier turn, never trimmed.
    async fn finished_turn(&mut self, turn: u64) {
        let tid = self.submit(turn).await;
        self.publish_working(&tid).await;
        self.append_text(&tid).await;
        self.complete(&tid).await;
    }

    async fn with_history() -> Self {
        let mut session = Self::new().await;
        for turn in 1..=PRIOR_TURNS {
            session.finished_turn(turn).await;
        }
        assert_eq!(session.output_rows().await, PRIOR_TURNS as usize * EVENTS_PER_TURN);
        session
    }

    async fn output_rows(&self) -> usize {
        let key = self.f.layout.ev(&Sid(SID.into())).unwrap();
        let mut rows = 0;
        let mut after = Bound::Unbounded;
        loop {
            let page = StreamStorePlugin::range(
                &self.f.storage.model, &key, after, Bound::Unbounded, NonZeroU32::new(100).unwrap(), false,
            )
            .await
            .unwrap();
            let Some(last) = page.entries.last() else { return rows };
            rows += page.entries.len();
            after = Bound::Excluded(last.id);
        }
    }

    /// Runs `read` and returns how many `ev` stream calls it made.
    async fn stream_calls<T>(&self, read: impl Future<Output = T>) -> (T, usize) {
        let model = &self.f.storage.model;
        model.store_operations.lock().unwrap().clear();
        model.measure_io.store(true, Ordering::Relaxed);
        let before = self.f.storage.output_reads.lock().unwrap().len();
        let value = read.await;
        model.measure_io.store(false, Ordering::Relaxed);
        let ranges = model.store_operations.lock().unwrap().iter().filter(|op| op.contains("|stream.")).count();
        let follows = self.f.storage.output_reads.lock().unwrap().len() - before;
        (value, ranges.max(follows))
    }
}

async fn live(restored: Result<Option<RestoredTask>, StoreError>) -> (TaskView, TaskCursor) {
    match restored.unwrap().unwrap() {
        RestoredTask::Live { view, cursor } => (view, cursor),
        RestoredTask::Final(view) => panic!("expected a live task, got {:?}", view.content.status),
    }
}

async fn next_events(follow: &mut futures::stream::BoxStream<'static, Result<FollowItem, StoreError>>) -> Vec<OutputEvent> {
    match tokio::time::timeout(std::time::Duration::from_secs(5), follow.next()).await.unwrap().unwrap().unwrap() {
        FollowItem::Events { items, .. } => items,
        FollowItem::Gap => panic!("unexpected gap"),
    }
}

#[tokio::test]
async fn admission_records_the_output_tail_before_the_task_can_run() {
    let mut session = Session::new().await;
    let first = session.submit(1).await;
    assert!(session.stored(&first).await.get("output_baseline").is_none(), "an empty stream has no baseline");
    session.publish_working(&first).await;
    session.append_text(&first).await;
    let last = session.complete(&first).await;

    let second = session.submit(2).await;
    let stored = session.stored(&second).await;
    assert_eq!(stored["output_baseline"], serde_json::to_value(last.id).unwrap());
    // The public snapshot and its admission checks are unchanged.
    let snapshot = session.feed.load_snapshot(&scope(), &second).await.unwrap().unwrap();
    assert_eq!(snapshot.snapshot_event_id, None);
    assert_eq!(snapshot.content.status, TaskStatus::Submitted);

    // Later publications keep the admission-time baseline.
    session.publish_working(&second).await;
    assert_eq!(session.stored(&second).await["output_baseline"], stored["output_baseline"]);
    session.append_text(&second).await;
    session.complete(&second).await;
    assert_eq!(session.stored(&second).await["output_baseline"], stored["output_baseline"]);
}

#[tokio::test]
async fn a_new_turn_restores_follows_and_completes_after_more_than_320_events() {
    let mut session = Session::with_history().await;
    let history_tail = session.tail;
    let tid = session.submit(PRIOR_TURNS + 1).await;

    let (restored, calls) = session.stream_calls(session.feed.restore(&scope(), &tid)).await;
    let (view, cursor) = live(restored).await;
    assert_eq!(view.content.status, TaskStatus::Submitted);
    assert_eq!(view.covered_through, None);
    assert!(display(&view).units.is_empty());
    assert!(calls <= 1, "restore read the session history: {calls} stream calls");
    assert_eq!(session.feed.validate_resume(&scope(), &cursor).await.unwrap(), ResumeCheck::Valid);

    let view = session.feed.get_view(&scope(), &tid).await.unwrap().unwrap();
    assert_eq!(view.content.status, TaskStatus::Submitted);
    let (tail_view, tail_cursor) = live(session.feed.restore_at_stream_tail(&scope(), &tid).await).await;
    assert_eq!(tail_view.content.status, TaskStatus::Submitted);
    assert_eq!(session.feed.validate_resume(&scope(), &tail_cursor).await.unwrap(), ResumeCheck::Valid);

    // Subscribe first, as Gateway does right after submit.
    let mut follow = session.feed.follow(scope(), cursor.clone());
    let working = session.publish_working(&tid).await;
    let text = session.append_text(&tid).await;
    let terminal = session.complete(&tid).await;
    let expected: Vec<EventId> =
        [working.id].into_iter().chain(text.iter().map(|event| event.id)).chain([terminal.id]).collect();
    let (delivered, calls) = session
        .stream_calls(async {
            let mut delivered = Vec::new();
            while delivered.len() < expected.len() {
                let items = next_events(&mut follow).await;
                assert!(items.iter().all(|event| event.tid == tid), "another turn's event was delivered");
                delivered.extend(items.into_iter().map(|event| event.id));
            }
            delivered
        })
        .await;
    assert_eq!(delivered, expected);
    assert!(calls <= expected.len(), "follow reread the session history: {calls} stream reads");
    assert!(follow.next().await.is_none(), "the terminal event ends the follow");
    assert!(expected.iter().all(|id| Some(*id) > history_tail));

    let Some(RestoredTask::Final(view)) = session.feed.restore(&scope(), &tid).await.unwrap() else {
        panic!("final")
    };
    assert_eq!(view.content.status, TaskStatus::Completed);
    assert_eq!(display(&view).units.len(), 1);
    assert_eq!(session.feed.get_view(&scope(), &tid).await.unwrap().unwrap().content.status, TaskStatus::Completed);
}

#[tokio::test]
async fn a_running_turn_is_restored_from_its_own_events_only() {
    let mut session = Session::with_history().await;
    let tid = session.submit(PRIOR_TURNS + 1).await;
    let working = session.publish_working(&tid).await;
    let text = session.append_text(&tid).await;

    let (restored, calls) = session.stream_calls(session.feed.restore(&scope(), &tid)).await;
    let (view, cursor) = live(restored).await;
    assert_eq!(view.content.status, TaskStatus::Working);
    assert_eq!(view.covered_through, Some(text[1].id));
    assert_eq!(display(&view).units[0].content, serde_json::json!("hello"));
    assert!(calls <= 3, "{calls} stream calls");
    assert!(Some(working.id) > session.stored(&tid).await.get("output_baseline").map(|id| {
        serde_json::from_value::<EventId>(id.clone()).unwrap()
    }));

    let terminal = session.complete(&tid).await;
    let mut follow = session.feed.follow(scope(), cursor);
    assert_eq!(next_events(&mut follow).await, vec![terminal]);
}

/// `PublishWorking` appends the event and then replaces the task document. A
/// reader between those two writes sees `Submitted` without coverage while the
/// task's first event is already in the stream.
#[tokio::test]
async fn the_first_working_event_is_not_lost_while_the_task_document_is_stale() {
    let mut session = Session::with_history().await;
    let tid = session.submit(PRIOR_TURNS + 1).await;
    let (_, before) = live(session.feed.restore(&scope(), &tid).await).await;

    let request = session.working(&tid).await;
    let event = request.event.clone();
    // The stream append is applied; the document replace that follows fails.
    session.f.storage.fail_write(2);
    assert!(session.feed.publish_working(request.clone()).await.is_err());
    let stale = session.stored(&tid).await;
    assert_eq!(stale["snapshot_event_id"], serde_json::Value::Null);
    assert_eq!(stale["content"]["status"], serde_json::json!("submitted"));
    assert_eq!(session.output_rows().await, PRIOR_TURNS as usize * EVENTS_PER_TURN + 1);

    // A fresh process has no local hint about the publication.
    let reader = session.f.reopen();
    let (restored, calls) = session.stream_calls(reader.restore(&scope(), &tid)).await;
    let (view, after) = live(restored).await;
    assert_eq!(view.content.status, TaskStatus::Working, "the appended Working event was skipped");
    assert_eq!(view.covered_through, Some(event.id));
    assert!(calls <= 3, "{calls} stream calls");

    // A subscriber that restored before the append receives it exactly once.
    let mut follow = reader.follow(scope(), before);
    assert_eq!(next_events(&mut follow).await, vec![event.clone()]);

    // The publication is repaired by replay, and both cursors keep working.
    assert_ne!(session.f.reopen().publish_working(request).await.unwrap(), IdempotentWrite::ContentConflict);
    session.tail = Some(event.id);
    let text = session.append_text(&tid).await;
    let mut resumed = reader.follow(scope(), after);
    let mut delivered = Vec::new();
    while delivered.len() < text.len() {
        delivered.extend(next_events(&mut follow).await);
    }
    assert_eq!(delivered, text);
    assert_eq!(next_events(&mut resumed).await[0], text[0]);
}

#[tokio::test]
async fn a_cursor_without_a_position_starts_after_the_baseline() {
    let mut session = Session::with_history().await;
    let tid = session.submit(PRIOR_TURNS + 1).await;
    let (_, mut cursor) = live(session.feed.restore(&scope(), &tid).await).await;
    // What a reader issued before the baseline existed.
    cursor.token.value = serde_json::json!({ "tid": tid, "after": null }).to_string();
    assert_eq!(session.feed.validate_resume(&scope(), &cursor).await.unwrap(), ResumeCheck::Valid);

    let working = session.publish_working(&tid).await;
    let mut follow = session.feed.follow(scope(), cursor);
    let (items, calls) = session.stream_calls(next_events(&mut follow)).await;
    assert_eq!(items, vec![working]);
    assert!(calls <= 2, "follow reread the session history: {calls} stream calls");
}

#[tokio::test]
async fn a_baseline_beyond_an_emptied_stream_does_not_hide_new_output() {
    let mut session = Session::new().await;
    let tid = Session::tid(1);
    let mut initial = serde_json::to_value(Tasked(tid.clone()).snapshot()).unwrap();
    initial["output_baseline"] = serde_json::to_value(event_id(40, 1)).unwrap();
    session.f.storage.create_document(&session.f.layout.task(&tid).unwrap(), &initial).await.unwrap();

    let (view, cursor) = live(session.feed.restore(&scope(), &tid).await).await;
    assert_eq!(view.content.status, TaskStatus::Submitted);
    assert_eq!(session.feed.validate_resume(&scope(), &cursor).await.unwrap(), ResumeCheck::Valid);
    session.commit = 40;
    let working = session.publish_working(&tid).await;
    let mut follow = session.feed.follow(scope(), cursor);
    assert_eq!(next_events(&mut follow).await, vec![working]);
}

#[tokio::test]
async fn a_task_document_without_a_baseline_still_reads_from_the_start() {
    let mut session = Session::new().await;
    let tid = Session::tid(1);
    let initial = serde_json::to_value(Tasked(tid.clone()).snapshot()).unwrap();
    session.f.storage.create_document(&session.f.layout.task(&tid).unwrap(), &initial).await.unwrap();
    let (view, cursor) = live(session.feed.restore(&scope(), &tid).await).await;
    assert_eq!(view.covered_through, None);
    let working = session.publish_working(&tid).await;
    assert!(session.stored(&tid).await.get("output_baseline").is_none());
    let mut follow = session.feed.follow(scope(), cursor);
    assert_eq!(next_events(&mut follow).await, vec![working]);
}

struct Tasked(Tid);
impl Tasked {
    fn snapshot(&self) -> TaskSnapshot {
        let mut initial = task();
        initial.tid = self.0.clone();
        initial
    }
}
