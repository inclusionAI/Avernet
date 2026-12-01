//! The group public index (plan T8) end to end over the strict group fixture:
//! the materialized cut (versioning, lease renewal, conflict and contention
//! refusals), the expanded projected cuts with their content-addressed TTL
//! view blocks (`group_projection`), and the signed continuation discipline
//! (`group_listing`'s cursor checks).
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "listing assertions")]

mod common;
mod group_support;

use common::{layout, other_scope, scope};
use group_support::*;
use async_trait::async_trait;
use bcs_dist_gateway_store::CURSOR_LIFETIME_MILLIS;
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::common::StoreError;
use bcs_service_api::port::repo::distributed::group_listing::{GroupIndexQuery, GroupListingPort};
use bcs_store_api::document::DocumentStorePlugin;
use bcs_store_api::kv::KvStorePlugin;
use bcs_store_api::zset::{ZAddMode, ZSetEntry, ZSetStorePlugin};
use bcs_store_api::{KeyTtl, StoreCapability, StorePlugin, StoreResult, Version, Versioned, WriteOutcome};
use std::collections::{BTreeMap, BTreeSet};
use std::num::NonZeroU32;
use std::sync::Arc;
use std::time::Duration;

fn query(statuses: Vec<TaskStatus>, limit: u32, load_rows: bool) -> GroupIndexQuery {
    GroupIndexQuery {
        statuses,
        limit: NonZeroU32::new(limit).unwrap(),
        load_rows,
    }
}

fn invalid(code: &str) -> StoreError {
    StoreError::Invalid { code: code.into() }
}

fn not_applied(code: &str) -> StoreError {
    StoreError::NotApplied { code: code.into() }
}

/// Two sessions of the published group: `a` holds one live round; `b` holds a
/// live round plus one superseded (cold-archived) round, so cuts mix live and
/// archived rows.
async fn two_session_group() -> GroupFixture {
    let f = group_fixture();
    let sid_a = gsid(1);
    let tid_a = Tid(format!("{}.live-a", sid_a.0));
    open_live_round(
        &f,
        &sid_a,
        &group_snapshot(
            &sid_a,
            &tid_a,
            TaskStatus::Working,
            100,
            200,
            serde_json::json!({"text": "a"}),
        ),
        &[],
    )
    .await;

    let sid_b = gsid(2);
    let tid_live = Tid(format!("{}.live-b", sid_b.0));
    let tid_old = Tid(format!("{}.archived-b", sid_b.0));
    let record = final_record(&sid_b, &tid_old, TerminalStatus::Completed, 300);
    install_round(
        &f,
        &sid_b,
        &tid_old,
        std::num::NonZeroU64::new(1).unwrap(),
        record,
        vec![],
    );
    open_live_round(
        &f,
        &sid_b,
        &group_snapshot(
            &sid_b,
            &tid_live,
            TaskStatus::InputRequired,
            90,
            100,
            serde_json::json!({"text": "b"}),
        ),
        std::slice::from_ref(&tid_old),
    )
    .await;
    // The superseded round's task is listed by the frozen group too.
    index_task(&f, &tid_old, 80).await;
    f
}

#[tokio::test]
async fn first_page_serves_a_versioned_cut_and_continues_through_it() {
    let f = two_session_group().await;
    // An unpublished group materializes an empty cut: no rows, no continuation.
    let unknown = f
        .reader
        .first_page(&scope(), &GroupId("never-published".into()), &query(vec![], 5, false))
        .await
        .unwrap();
    assert_eq!(unknown.rows, vec![]);
    assert_eq!(unknown.total, 0);
    assert_eq!(unknown.next, None);

    let first = f
        .reader
        .first_page(&scope(), &group(), &query(vec![], 2, false))
        .await
        .unwrap();
    // Fixed contract order: status_updated_at DESC (the archived authority
    // row answers with its finalized_at channel).
    assert_eq!(
        first
            .rows
            .iter()
            .map(|row| (row.status_updated_at.0, row.tid.0.clone()))
            .collect::<Vec<_>>(),
        vec![
            (300, format!("{}.archived-b", gsid(2).0)),
            (200, format!("{}.live-a", gsid(1).0)),
        ]
    );
    assert_eq!(first.rows[0].status, TaskStatus::Completed);
    assert_eq!(first.rows[1].status, TaskStatus::Working);
    // Unexpanded rows never carry a projection.
    assert!(first.rows.iter().all(|row| row.view.is_none()));
    assert_eq!(first.total, 3);
    let cut = first.cut.clone();
    assert!(!cut.is_empty());
    let token = first.next.clone().expect("three rows must continue");

    let second = f
        .reader
        .continue_page(&scope(), &group(), &token, &[], false)
        .await
        .unwrap();
    assert_eq!(second.total, 3);
    assert_eq!(second.rows.len(), 1);
    assert_eq!(second.rows[0].tid.0, format!("{}.live-b", gsid(2).0));
    assert_eq!(second.rows[0].status, TaskStatus::InputRequired);
    assert_eq!(second.cut, cut);
    assert_eq!(second.next, None, "the cut ends after its last row");
}

#[tokio::test]
async fn the_status_filter_selects_its_own_cut_identity() {
    let f = two_session_group().await;
    let unfiltered = f
        .reader
        .first_page(&scope(), &group(), &query(vec![], 5, false))
        .await
        .unwrap();
    assert_eq!(unfiltered.total, 3);
    let completed = f
        .reader
        .first_page(&scope(), &group(), &query(vec![TaskStatus::Completed], 5, false))
        .await
        .unwrap();
    assert_eq!(completed.total, 1);
    assert_eq!(completed.rows[0].tid.0, format!("{}.archived-b", gsid(2).0));
    assert_eq!(completed.next, None);
    let rejected = f
        .reader
        .first_page(&scope(), &group(), &query(vec![TaskStatus::Rejected], 5, false))
        .await
        .unwrap();
    assert_eq!(rejected.rows, vec![]);
    assert_eq!(rejected.total, 0);
    // Each filter is part of the cut identity: three distinct materialized cuts.
    let cuts = [unfiltered.cut, completed.cut, rejected.cut];
    for (i, a) in cuts.iter().enumerate() {
        assert!(cuts.iter().skip(i + 1).all(|b| a != b), "cut identities were not distinct");
    }
}

#[tokio::test]
async fn the_same_cut_serves_a_fresh_query_and_renews_only_its_lease() {
    let f = two_session_group().await;
    let group = group();
    let first = f
        .reader
        .first_page(&scope(), &group, &query(vec![], 1, false))
        .await
        .unwrap();
    let cut = first.cut.clone();
    assert_eq!(first.rows.len(), 1);
    let old_token = first.next.clone().expect("one paged row of three");

    // A repeated identical query reuses the materialized document verbatim.
    f.advance_clock(1);
    let again = f
        .reader
        .first_page(&scope(), &group, &query(vec![], 1, false))
        .await
        .unwrap();
    assert_eq!(again.cut, cut);
    assert_eq!(again.total, 3);

    // Past the lease: the immutable row set is renewed, but the OLD cursor's
    // own signed expiry never regains validity.
    f.advance_clock(CURSOR_LIFETIME_MILLIS as i64 + 1);
    let renewed = f
        .reader
        .first_page(&scope(), &group, &query(vec![], 1, false))
        .await
        .unwrap();
    assert_eq!(renewed.cut, cut);
    assert_eq!(
        f.reader
            .continue_page(&scope(), &group, &old_token, &[], false)
            .await,
        Err(invalid("cursor_expired"))
    );
    let new_token = renewed.next.clone().expect("the renewed cut still pages");
    let page = f
        .reader
        .continue_page(&scope(), &group, &new_token, &[], false)
        .await
        .unwrap();
    assert_eq!(page.total, 3);
    assert_eq!(page.rows.len(), 1);
}

/// A mutated materialized document under an unchanged digest identity is a
/// loud conflict, never silently served.
#[tokio::test]
async fn a_tampered_cut_document_is_a_loud_conflict() {
    let f = two_session_group().await;
    let group = group();
    let first = f
        .reader
        .first_page(&scope(), &group, &query(vec![], 3, false))
        .await
        .unwrap();
    let doc = f
        .model
        .read_document(&cut_key(&first.cut))
        .await
        .unwrap()
        .unwrap();
    let mut value = doc.value.clone();
    value["page_size"] = serde_json::json!(7);
    assert!(matches!(
        f.model
            .replace_document(&cut_key(&first.cut), doc.version, &value)
            .await
            .unwrap(),
        WriteOutcome::Applied { .. }
    ));
    assert_eq!(
        f.reader.first_page(&scope(), &group, &query(vec![], 3, false)).await,
        Err(not_applied("cut_conflict"))
    );
}

/// Between the reader's consistent read of the expired lease and its renewal
/// CAS, a rival renewal steals the window: the reader refuses the whole page
/// (`cut_refresh_contention`) instead of answering from a torn document.
#[tokio::test]
async fn a_rival_renewal_of_an_expired_lease_is_admitted_contention() {
    struct Rival {
        inner: Arc<bcs_test_support::store_model::Model>,
    }
    #[async_trait]
    impl StorePlugin for Rival {
        fn supports(&self, capability: StoreCapability) -> bool {
            self.inner.supports(capability)
        }
    }
    #[async_trait]
    impl DocumentStorePlugin for Rival {
        async fn read_document(&self, key: &str) -> StoreResult<Option<Versioned<serde_json::Value>>> {
            let doc = self.inner.read_document(key).await?;
            // The rival renews the lease (same content, fresh version) right
            // after the reader's consistent read, before its CAS.
            if let Some(stored) = &doc {
                if key.contains(":group-cut:") {
                    self.inner
                        .replace_document(key, stored.version, &stored.value)
                        .await?;
                }
            }
            Ok(doc)
        }
        async fn create_document(
            &self,
            key: &str,
            value: &serde_json::Value,
        ) -> StoreResult<WriteOutcome> {
            DocumentStorePlugin::create_document(self.inner.as_ref(), key, value).await
        }
        async fn replace_document(
            &self,
            key: &str,
            expected: Version,
            value: &serde_json::Value,
        ) -> StoreResult<WriteOutcome> {
            DocumentStorePlugin::replace_document(self.inner.as_ref(), key, expected, value).await
        }
    }

    let f = group_fixture_on(|model| Arc::new(Rival { inner: model }));
    let sid = gsid(7);
    let tid = Tid(format!("{}.t1", sid.0));
    open_live_round(
        &f,
        &sid,
        &group_snapshot(&sid, &tid, TaskStatus::Working, 1, 2, serde_json::json!({"text": "x"})),
        &[],
    )
    .await;
    let group = group();
    // Fresh cuts never read the lease document: materializing succeeds.
    let first = f.reader.first_page(&scope(), &group, &query(vec![], 5, false)).await.unwrap();
    assert_eq!(first.total, 1);
    // The expired window: the reader's read of the document is superseded
    // before its CAS, so the renewal refuses instead of tearing.
    f.advance_clock(CURSOR_LIFETIME_MILLIS as i64 + 1);
    assert_eq!(
        f.reader.first_page(&scope(), &group, &query(vec![], 5, false)).await,
        Err(not_applied("cut_refresh_contention"))
    );
}

#[tokio::test]
async fn first_page_refuses_queries_outside_the_candidate_profile() {
    let f = two_session_group().await;
    let group = group();
    // Zero is unrepresentable by the query type; above the profile bound is not.
    assert_eq!(
        f.reader.first_page(&scope(), &group, &query(vec![], 101, false)).await,
        Err(invalid("page_size_budget"))
    );
    assert_eq!(
        f.reader
            .first_page(&scope(), &group, &query((0..9).map(|_| TaskStatus::Working).collect(), 2, false))
            .await,
        Err(invalid("status_filter_budget"))
    );
    // A reader without a signing key serves no group listing at all.
    let unsigned = group_fixture_with(|config| config.cursor_signing_key = None);
    assert_eq!(
        unsigned
            .reader
            .first_page(&scope(), &group, &query(vec![], 2, false))
            .await,
        Err(not_applied("cursor_secret_unconfigured"))
    );
}

#[tokio::test]
async fn projected_pages_need_configured_projection_storage() {
    // This fixture's reader has no projection store wired.
    let bare = group_fixture_without_projections();
    let sid = gsid(9);
    let tid = Tid(format!("{}.t1", sid.0));
    open_live_round(
        &bare,
        &sid,
        &group_snapshot(&sid, &tid, TaskStatus::Working, 1, 2, serde_json::json!({"text": "x"})),
        &[],
    )
    .await;
    let second_sid = gsid(8);
    let second_tid = Tid(format!("{}.t1", second_sid.0));
    open_live_round(
        &bare,
        &second_sid,
        &group_snapshot(&second_sid, &second_tid, TaskStatus::Working, 1, 2, serde_json::json!({"text": "y"})),
        &[],
    )
    .await;
    let group = group();
    assert_eq!(
        bare.reader.first_page(&scope(), &group, &query(vec![], 5, true)).await,
        Err(not_applied("group_projections_unconfigured"))
    );
    // An unexpanded first page succeeds; its continuation is refused when it
    // asks for rows the reader cannot pin.
    let page = bare
        .reader
        .first_page(&scope(), &group, &query(vec![], 1, false))
        .await
        .unwrap();
    let token = page.next.clone().unwrap();
    assert_eq!(
        bare.reader
            .continue_page(&scope(), &group, &token, &[], true)
            .await,
        Err(not_applied("group_projections_unconfigured"))
    );
}

#[tokio::test]
async fn a_scan_beyond_the_cut_candidate_budget_never_publishes_a_partial_total() {
    let f = group_fixture_without_projections();
    // 4097 ghost members: one more than the 4096-candidate budget; none of
    // them resolves as a strict session task.
    let entries: Vec<ZSetEntry> = (0..4097)
        .map(|n| ZSetEntry {
            member: format!("ghost.{n}"),
            score: n as f64,
        })
        .collect();
    ZSetStorePlugin::add(
        f.model.as_ref(),
        &layout().tasks(&scope()).unwrap(),
        &entries,
        ZAddMode::InsertOnly,
    )
    .await
    .unwrap();
    assert_eq!(
        f.reader.first_page(&scope(), &group(), &query(vec![], 10, false)).await,
        Err(not_applied("group_cut_scan_budget"))
    );
}

#[tokio::test]
async fn a_reader_without_strict_archives_fails_closed_on_group_sessions() {
    // The shared fixture wires no strict archive: one strict member makes the
    // whole group listing fail closed instead of leaking a live-only answer.
    let f = common::fixture();
    let sid = gsid(3);
    let tid = Tid(format!("{}.t1", sid.0));
    // The session is published for the group, so its listed member resolves
    // into a strict read.
    f.model
        .create_document(
            &layout().spec(&sid).unwrap(),
            &bcs_dist_store::codec::encode_json(&group_spec(&sid)).unwrap(),
        )
        .await
        .unwrap();
    ZSetStorePlugin::add(
        f.model.as_ref(),
        &layout().tasks(&scope()).unwrap(),
        &[ZSetEntry {
            member: tid.0.clone(),
            score: 1.0,
        }],
        ZAddMode::InsertOnly,
    )
    .await
    .unwrap();
    assert_eq!(
        (&f.reader)
            .first_page(&scope(), &group(), &query(vec![], 5, false))
            .await,
        Err(not_applied("group_archives_unconfigured"))
    );
}

/// Three live rounds of the same published group, one per session. Size 0
/// means a small fixture payload.
async fn three_live_rounds(seed: char, sizes: [usize; 3]) -> GroupFixture {
    let f = group_fixture();
    for (n, size) in sizes.iter().enumerate() {
        let sid = gsid(10 + n as u32);
        let tid = Tid(format!("{}.t{}", sid.0, n));
        let text = if *size == 0 {
            serde_json::json!({"text": "small"})
        } else {
            serde_json::json!({"text": seed.to_string().repeat(*size)})
        };
        open_live_round(
            &f,
            &sid,
            &group_snapshot(&sid, &tid, TaskStatus::Working, 100 * (n + 1) as i64, 100 * (n + 1) as i64, text),
            &[],
        )
        .await;
    }
    f
}

fn views_key(block: &str) -> String {
    format!("{}:group-cut-views:{}", layout().namespace_identity(), block)
}

#[tokio::test]
async fn expanded_cuts_pack_rows_into_content_addressed_ttl_blocks() {
    // Collect order (small, big, big): the first two views share one block,
    // the third is packed after a mid-cut flush into a second block.
    let f = three_live_rounds('x', [0, 140_000, 140_000]).await;
    let page = f
        .reader
        .first_page(&scope(), &group(), &query(vec![], 10, true))
        .await
        .unwrap();
    assert_eq!(page.total, 3);
    assert!(page.next.is_none(), "one page covers the whole cut");
    for row in &page.rows {
        let view = row.view.as_ref().expect("the pinned view restores");
        assert_eq!(view.tid, row.tid);
        assert_eq!(view.sid, row.sid);
        assert_eq!(view.content.status, TaskStatus::Working);
        let expected = if row.tid.0.ends_with("t0") {
            serde_json::json!({"text": "small"})
        } else {
            serde_json::json!({"text": "x".repeat(140_000)})
        };
        assert_eq!(view.content.snapshot, Payload::Inline(expected));
    }

    // The durable cut document carries block references, never the views.
    let doc = cut_document(&f, &page.cut).await;
    let rows = doc.value["rows"].as_array().unwrap();
    assert_eq!(rows.len(), 3);
    let block = |row: &serde_json::Value| row["projection"]["block"].as_str().unwrap().to_owned();
    let mut by_tid: BTreeMap<String, serde_json::Value> = rows
        .iter()
        .map(|row| (row["tid"].as_str().unwrap().to_owned(), row.clone()))
        .collect();
    let small = block(&by_tid.remove(&format!("{}.t0", gsid(10).0)).unwrap());
    let big1 = block(by_tid.values().next().unwrap());
    let blocks: BTreeSet<String> = rows.iter().map(block).collect();
    assert_eq!(blocks.len(), 2, "expected one mid-cut flush into a second block");
    assert_eq!(
        small, big1,
        "consecutive views under the block budget share one block"
    );
    // Every block is served under its digest identity with a bounded TTL.
    for name in &blocks {
        let bytes = KvStorePlugin::get(f.model.as_ref(), &views_key(name)).await.unwrap();
        assert!(bytes.is_some_and(|bytes| !bytes.is_empty()), "block {name} missing");
        match KvStorePlugin::ttl(f.model.as_ref(), &views_key(name)).await.unwrap() {
            KeyTtl::ExpiresIn(remaining) => {
                assert!(!remaining.is_zero());
                assert!(remaining <= Duration::from_millis(CURSOR_LIFETIME_MILLIS));
            }
            other => panic!("block {name} is not TTL-bound: {other:?}"),
        }
    }
}

#[tokio::test]
async fn continuation_pages_restore_the_views_pinned_by_the_cut() {
    let f = three_live_rounds('q', [0, 0, 0]).await;
    let group = group();
    let first = f
        .reader
        .first_page(&scope(), &group, &query(vec![], 2, true))
        .await
        .unwrap();
    assert_eq!(first.total, 3);
    assert_eq!(first.rows.len(), 2);
    assert!(first.rows.iter().all(|row| row.view.is_some()));
    let second = f
        .reader
        .continue_page(&scope(), &group, first.next.as_ref().unwrap(), &[], true)
        .await
        .unwrap();
    assert_eq!(second.rows.len(), 1);
    let view = second.rows[0].view.as_ref().expect("the pinned view restores");
    assert_eq!(view.content.snapshot, Payload::Inline(serde_json::json!({"text": "small"})));
    assert_eq!(second.next, None);
}

#[tokio::test]
async fn one_projection_beyond_the_cut_byte_budget_fails_the_whole_page() {
    // Views of ~20 MB each: the cut budget is 32 MiB (~33.5 MB), so the
    // second projection exceeds the remaining headroom of the cut.
    let f = three_live_rounds('z', [20_000_000, 20_000_000, 0]).await;
    assert_eq!(
        f.reader.first_page(&scope(), &group(), &query(vec![], 10, true)).await,
        Err(not_applied("group_cut_bytes_budget"))
    );
}

async fn cut_document(f: &GroupFixture, cut: &str) -> Versioned<serde_json::Value> {
    f.model
        .read_document(&cut_key(cut))
        .await
        .unwrap()
        .expect("the cut document exists")
}

async fn rewrite_cut(f: &GroupFixture, cut: &str, value: serde_json::Value) {
    let doc = cut_document(f, cut).await;
    let value = match value {
        serde_json::Value::Object(fields) => {
            let mut whole = doc.value.clone();
            if let serde_json::Value::Object(whole_fields) = &mut whole {
                for (key, field) in &fields {
                    whole_fields.insert(key.clone(), field.clone());
                }
            }
            whole
        }
        other => other,
    };
    assert!(matches!(
        f.model
            .replace_document(&cut_key(cut), doc.version, &value)
            .await
            .unwrap(),
        WriteOutcome::Applied { .. }
    ));
}

/// A projected cut over two rows of one supplied fixture: the first page
/// serves row one and hands out a continuation token paging at row two.
async fn two_row_cut_in(f: &GroupFixture) -> (String, PageToken) {
    let sid = gsid(31);
    let tid_a = Tid(format!("{}.t1", sid.0));
    open_live_round(
        f,
        &sid,
        &group_snapshot(&sid, &tid_a, TaskStatus::Working, 10, 10, serde_json::json!({"text": "a"})),
        &[],
    )
    .await;
    let sid_b = gsid(32);
    let tid_b = Tid(format!("{}.t1", sid_b.0));
    open_live_round(
        f,
        &sid_b,
        &group_snapshot(&sid_b, &tid_b, TaskStatus::Failed, 20, 20, serde_json::json!({"text": "b"})),
        &[],
    )
    .await;
    let page = f
        .reader
        .first_page(&scope(), &group(), &query(vec![], 1, true))
        .await
        .unwrap();
    let token = page.next.clone().expect("two rows must continue");
    (page.cut.clone(), token)
}

async fn pinnable_cut() -> (GroupFixture, String, PageToken) {
    let f = group_fixture();
    let (cut, token) = two_row_cut_in(&f).await;
    (f, cut, token)
}

#[tokio::test]
async fn continued_cuts_refuse_released_or_corrupted_documents() {
    let (f, cut, token) = pinnable_cut().await;
    drop_document(&f.model, &cut_key(&cut)).await;
    assert_eq!(
        f.reader.continue_page(&scope(), &group(), &token, &[], true).await,
        Err(not_applied("cut_released"))
    );

    let (f, cut, token) = pinnable_cut().await;
    rewrite_cut(&f, &cut, serde_json::json!("no longer a cut"))
        .await;
    assert_eq!(
        f.reader.continue_page(&scope(), &group(), &token, &[], false).await,
        Err(invalid("cut_encoding"))
    );
}

#[tokio::test]
async fn continued_cuts_refuse_documents_that_no_longer_bind_the_cursor() {
    let (f, cut, token) = pinnable_cut().await;
    rewrite_cut(&f, &cut, serde_json::json!({"group": "another-group"}))
        .await;
    assert_eq!(
        f.reader.continue_page(&scope(), &group(), &token, &[], false).await,
        Err(invalid("cursor_binding"))
    );
    // The snapshot's own expiry was moved into the past while the signed
    // cursor is still fresh: cut expiry is refused from the document read.
    let (f, cut, token) = pinnable_cut().await;
    rewrite_cut(&f, &cut, serde_json::json!({"expires_at_ms": 1})).await;
    assert_eq!(
        f.reader.continue_page(&scope(), &group(), &token, &[], false).await,
        Err(invalid("cut_expired"))
    );
    // No row of the cut answers the cursor's last key anymore.
    let (f, cut, token) = pinnable_cut().await;
    let doc = cut_document(&f, &cut).await;
    let mut rows = doc.value["rows"].clone();
    rows[0]["status_updated_at"] = serde_json::json!(99);
    rewrite_cut(&f, &cut, serde_json::json!({"rows": rows})).await;
    assert_eq!(
        f.reader.continue_page(&scope(), &group(), &token, &[], false).await,
        Err(invalid("cursor_last_key"))
    );
}

#[tokio::test]
async fn the_pinned_view_of_a_continued_page_survives_only_verifiable_reconstruction() {
    // A missing projection reference is a binding refusal, not a live lookup.
    let (f, cut, token) = pinnable_cut().await;
    let doc = cut_document(&f, &cut).await;
    let mut rows = doc.value["rows"].clone();
    rows[1]["projection"] = serde_json::Value::Null;
    rewrite_cut(&f, &cut, serde_json::json!({"rows": rows})).await;
    assert_eq!(
        f.reader.continue_page(&scope(), &group(), &token, &[], true).await,
        Err(invalid("cursor_binding"))
    );

    // A released view block is an explicit refusal, never a live projection.
    let (f, cut, token) = pinnable_cut().await;
    let doc = cut_document(&f, &cut).await;
    let block = doc.value["rows"][1]["projection"]["block"].as_str().unwrap().to_owned();
    assert!(KvStorePlugin::delete(f.model.as_ref(), &views_key(&block)).await.unwrap());
    assert_eq!(
        f.reader.continue_page(&scope(), &group(), &token, &[], true).await,
        Err(not_applied("cut_released"))
    );

    // Corrupted block bytes fail the content digest.
    let (f, cut, token) = pinnable_cut().await;
    let doc = cut_document(&f, &cut).await;
    let block = doc.value["rows"][1]["projection"]["block"].as_str().unwrap().to_owned();
    KvStorePlugin::set(
        f.model.as_ref(),
        &views_key(&block),
        b"tampered bytes",
        bcs_store_api::Expiry::Persistent,
    )
    .await
    .unwrap();
    assert_eq!(
        f.reader.continue_page(&scope(), &group(), &token, &[], true).await,
        Err(invalid("cut_encoding"))
    );

    // An out-of-range window cannot be sliced out of any block.
    let (f, cut, token) = pinnable_cut().await;
    let doc = cut_document(&f, &cut).await;
    let mut rows = doc.value["rows"].clone();
    rows[1]["projection"]["offset"] = serde_json::json!(usize::MAX - 1);
    rewrite_cut(&f, &cut, serde_json::json!({"rows": rows})).await;
    assert_eq!(
        f.reader.continue_page(&scope(), &group(), &token, &[], true).await,
        Err(invalid("cut_encoding"))
    );

    // A well-formed window whose decoded view disagrees with the cut row's
    // own registered facts is refused — never served as a newer live state.
    let (f, cut, token) = pinnable_cut().await;
    let doc = cut_document(&f, &cut).await;
    let mut rows = doc.value["rows"].clone();
    rows[1]["status"] = serde_json::json!("failed");
    rewrite_cut(&f, &cut, serde_json::json!({"rows": rows})).await;
    assert_eq!(
        f.reader.continue_page(&scope(), &group(), &token, &[], true).await,
        Err(invalid("cut_encoding"))
    );
}

#[tokio::test]
async fn continuation_cursors_stay_bound_to_their_reading_subject_and_group() {
    let (f, _cut, token) = pinnable_cut().await;
    // Another subject never continues someone else's pagination.
    assert_eq!(
        f.reader
            .continue_page(&other_scope(), &group(), &token, &[], false)
            .await,
        Err(invalid("cursor_subject_mismatch"))
    );
    // Nor does the cursor follow a different group's listing.
    assert_eq!(
        f.reader
            .continue_page(&scope(), &GroupId("another-group".into()), &token, &[], false)
            .await,
        Err(invalid("cursor_binding"))
    );
    // Undecodable or unsigned tokens are invalid input.
    for bad in ["", "1.legacy", "2.zz:zz", "2.00ff:00ff:extra"] {
        assert_eq!(
            f.reader
                .continue_page(&scope(), &group(), &PageToken(bad.into()), &[], false)
                .await,
            Err(invalid("cursor_format"))
        );
    }
}


/// An expanded query of an unpublished group materializes (and serves) an
/// empty projected cut: no block is ever written.
#[tokio::test]
async fn an_expanded_query_of_an_unpublished_group_materializes_an_empty_cut() {
    let f = group_fixture();
    let page = f
        .reader
        .first_page(&scope(), &GroupId("quiet-group".into()), &query(vec![], 2, true))
        .await
        .unwrap();
    assert_eq!(page.rows, vec![]);
    assert_eq!(page.total, 0);
    assert_eq!(page.next, None);
}

/// A storage read failure of the cut document surfaces as an error of the
/// page, never as an empty or stale answer.
#[tokio::test]
async fn a_failed_read_of_a_cut_document_is_propagated_never_swallowed() {
    use std::sync::atomic::{AtomicBool, Ordering};

    struct FailingCutRead {
        inner: Arc<bcs_test_support::store_model::Model>,
        armed: AtomicBool,
    }
    #[async_trait]
    impl StorePlugin for FailingCutRead {
        fn supports(&self, capability: StoreCapability) -> bool {
            self.inner.supports(capability)
        }
    }
    #[async_trait]
    impl DocumentStorePlugin for FailingCutRead {
        async fn read_document(&self, key: &str) -> StoreResult<Option<Versioned<serde_json::Value>>> {
            if key.contains(":group-cut:") && self.armed.swap(false, Ordering::SeqCst) {
                return Err(bcs_store_api::StoreError::OutcomeUnknown("injected cut read".into()));
            }
            self.inner.read_document(key).await
        }
        async fn create_document(
            &self,
            key: &str,
            value: &serde_json::Value,
        ) -> StoreResult<WriteOutcome> {
            self.inner.create_document(key, value).await
        }
        async fn replace_document(
            &self,
            key: &str,
            expected: Version,
            value: &serde_json::Value,
        ) -> StoreResult<WriteOutcome> {
            self.inner.replace_document(key, expected, value).await
        }
    }

    let f = group_fixture_on(|model| {
        Arc::new(FailingCutRead {
            inner: model,
            armed: AtomicBool::new(true),
        })
    });
    let (cut, token) = two_row_cut_in(&f).await;
    assert_eq!(
        f.reader.continue_page(&scope(), &group(), &token, &[], false).await,
        Err(not_applied("store_read_unknown"))
    );
    let _ = cut;
}

#[tokio::test]
async fn repeat_filter_must_match_the_signed_cut() {
    let f = two_session_group().await;
    let g = group();
    let first = f.reader.first_page(&scope(), &g, &query(vec![], 1, false)).await.unwrap();
    let token = first.next.unwrap();
    assert!(matches!(f.reader.continue_page(&scope(), &g, &token, &[TaskStatus::Completed], false).await,
        Err(StoreError::Invalid { code }) if code == "cursor_binding"));
}
