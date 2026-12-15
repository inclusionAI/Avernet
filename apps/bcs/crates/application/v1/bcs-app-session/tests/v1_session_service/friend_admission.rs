//! Consumer wiring only; edge/profile combinations belong to the store suites.
use super::*;
use bcs_domain::edge_permission::EdgeGrant;
use bcs_edge_permission_store::memory::MemoryEdgeGrantStore;
use bcs_service_api::ServiceError;
use bcs_service_api::port::repo::{
    EdgeGrantRepoPort,
    edge_grant::{FriendIdsPage, FriendListQuery},
};
use std::collections::HashSet;
use std::sync::atomic::{AtomicBool, Ordering};

type FriendRead = (String, String, Vec<String>);

pub(super) struct FriendReads {
    inner: Arc<MemoryEdgeGrantStore>,
    calls: Mutex<Vec<FriendRead>>,
    pub(super) fail: AtomicBool,
}

impl FriendReads {
    pub(super) fn new(inner: Arc<MemoryEdgeGrantStore>) -> Self {
        Self {
            inner,
            calls: Mutex::new(Vec::new()),
            fail: AtomicBool::new(false),
        }
    }

    pub(super) fn reset(&self) {
        self.calls.lock().unwrap().clear();
    }

    pub(super) fn assert_anchors(&self, anchors: &[&str]) {
        let expected: Vec<FriendRead> = anchors
            .iter()
            .map(|actor| (actor.to_string(), "dev".into(), vec!["px".into()]))
            .collect();
        assert_eq!(*self.calls.lock().unwrap(), expected);
    }
}

#[async_trait]
impl EdgeGrantRepoPort for FriendReads {
    async fn find_friend_peers(
        &self,
        actor: &str,
        env: &str,
        peers: &[String],
    ) -> ServiceResult<HashSet<String>> {
        self.calls
            .lock()
            .unwrap()
            .push((actor.into(), env.into(), peers.to_vec()));
        if self.fail.load(Ordering::SeqCst) {
            return Err(ServiceError::InternalError(
                "injected friend-read failure".into(),
            ));
        }
        self.inner.find_friend_peers(actor, env, peers).await
    }

    async fn list_active_grants(&self, from: &str, to: &str, env: &str) -> Vec<EdgeGrant> {
        self.inner.list_active_grants(from, to, env).await
    }

    async fn is_authorized(&self, from: &str, to: &str, env: &str) -> bool {
        self.inner.is_authorized(from, to, env).await
    }

    async fn list_friends(&self, actor: &str, env: &str) -> ServiceResult<Vec<String>> {
        self.inner.list_friends(actor, env).await
    }

    async fn list_friends_paginated(
        &self,
        actor: &str,
        env: &str,
        query: FriendListQuery,
    ) -> ServiceResult<FriendIdsPage> {
        self.inner.list_friends_paginated(actor, env, query).await
    }

    async fn insert_grant(&self, grant: EdgeGrant) -> ServiceResult<u64> {
        self.inner.insert_grant(grant).await
    }

    async fn revoke_grant(&self, id: u64, env: &str) -> ServiceResult<()> {
        self.inner.revoke_grant(id, env).await
    }

    async fn get_default_profile_id(&self, bot: &str, env: &str) -> Option<u64> {
        self.inner.get_default_profile_id(bot, env).await
    }
}

pub(super) async fn assert_no_mutation(
    fixture: &Fixture,
    session_id: &str,
    before: serde_json::Value,
    events: usize,
) {
    let after = fixture.session_repo.get(session_id).await.unwrap();
    assert_eq!(serde_json::to_value(after).unwrap(), before);
    assert_eq!(fixture.system_messages.events.lock().unwrap().len(), events);
}

#[tokio::test]
async fn caller_friend_short_circuits_other_session_anchors() {
    let fixture = eligibility_fixture("g1", "driver-bot", "originator-bot").await;
    fixture.add_bot_with("px", "protected", "other-owner").await;
    fixture.befriend("human_manager", "px").await;
    let outcome = create_session(
        &fixture,
        human_principal("manager"),
        "g1",
        "driver-bot",
        vec![],
        None,
        None,
    )
    .await;

    fixture.friend_reads.reset();
    let added = fixture
        .service
        .add_participant(AddSessionParticipant {
            caller: human_principal("manager"),
            session_id: outcome.session.session_id,
            bot_uuid: "px".into(),
            message_view_scope: None,
        })
        .await
        .expect("caller edge sponsors without driver/originator reads");
    assert_eq!(added.actor_id, "px");
    fixture.friend_reads.assert_anchors(&["human_manager"]);
}

#[tokio::test]
async fn friend_read_failure_is_internal_without_session_mutation() {
    let fixture = eligibility_fixture("g1", "driver-bot", "human_manager").await;
    fixture.add_bot_with("px", "protected", "other-owner").await;
    // Even a later driver hit cannot hide the earlier caller-anchor failure.
    fixture.befriend("driver-bot", "px").await;
    let outcome = create_session(
        &fixture,
        human_principal("manager"),
        "g1",
        "driver-bot",
        vec![],
        None,
        None,
    )
    .await;
    let session_id = outcome.session.session_id;
    let before =
        serde_json::to_value(fixture.session_repo.get(&session_id).await.unwrap()).unwrap();
    let events = fixture.system_messages.events.lock().unwrap().len();

    fixture.friend_reads.reset();
    fixture.friend_reads.fail.store(true, Ordering::SeqCst);
    let error = fixture
        .service
        .add_participant(AddSessionParticipant {
            caller: human_principal("manager"),
            session_id: session_id.clone(),
            bot_uuid: "px".into(),
            message_view_scope: None,
        })
        .await
        .expect_err("friend read failure must not become a denial or a later anchor hit");
    assert!(
        matches!(error, V1ApplicationError::Internal(ref message) if message.contains("injected friend-read failure")),
        "got {error:?}"
    );
    fixture.friend_reads.assert_anchors(&["human_manager"]);
    assert_no_mutation(&fixture, &session_id, before, events).await;
}
