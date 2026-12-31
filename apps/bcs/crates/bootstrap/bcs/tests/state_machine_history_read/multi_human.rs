//! #2609 C15/T12: read a one-shot vote before the second Human has voted.
use super::*;
use super::vote::{A, B, DENIED, GROUP_ONLY_USER, PUBLIC, Player, Vote};
use bcs_domain::state_machine_history::{StateMachineHistoryKey, output_message_key, physical_message_id};
use std::collections::HashSet;

const OPENAPI: usize = 1;

#[derive(Clone, Copy)]
enum View {
    Participant(Player, bool),
    Full(Player),
    Forbidden,
}

// Check the entire decoded response, including envelope fields and error bodies.
// All markers are distinct ASCII literals. Never print the response on failure.
fn check_exposure(body: &Value, run: &str, view: View) -> Result<(), &'static str> {
    let text = body.to_string();
    if text.contains(DENIED) {
        return Err("rejected submission");
    }
    for player in [A, B] {
        let output_id = physical_message_id(&output_message_key(run, player.node, 0));
        if let View::Participant(owner, voted) = view && owner == player {
            if !voted && (text.contains(player.ballot) || text.contains(&output_id)) {
                return Err("unexpected pending ballot");
            }
            continue;
        }
        if text.contains(player.prompt) {
            return Err("foreign prompt");
        }
        if text.contains(&format!("/{}", player.node)) {
            return Err("foreign response_ref");
        }
        // Full retains the known RFC §3 limitation for completed outputs.
        if !matches!(view, View::Full(voter) if voter == player) {
            if text.contains(player.ballot) {
                return Err("foreign ballot");
            }
            if text.contains(&output_id) {
                return Err("foreign output id");
            }
        }
        if text.contains(&format!(":{}:0:human-input-prompt", player.node)) {
            return Err("foreign prompt id");
        }
    }
    if matches!(view, View::Forbidden) && (text.contains(PUBLIC) || text.contains(run)) {
        return Err("history in rejection");
    }
    Ok(())
}

fn timestamp(row: &Value) -> u64 {
    row["timestamp"].as_u64().expect("message timestamp")
}

fn state(row: &Value) -> &Value {
    &row["metadata"]["state_machine"]
}

fn check_rows(rows: &[Value], run: &str, view: View) -> Result<(), &'static str> {
    let mut ids = HashSet::new();
    let mut keys = HashSet::new();
    for row in rows {
        let id = row["id"].as_str().filter(|id| !id.is_empty()).ok_or("missing message id")?;
        if !ids.insert(id) {
            return Err("duplicate message id");
        }
        let sm = state(row);
        if sm.is_null() {
            if row["content"] != PUBLIC {
                return Err("unexpected chat message");
            }
            continue;
        }
        let key = StateMachineHistoryKey::from_metadata(&row["metadata"]).ok_or("missing identity")?;
        if key.run_id != run || row.get("run_id").is_some_and(|value| value != "") {
            return Err("incorrect run projection");
        }
        if !keys.insert(key) {
            return Err("duplicate logical event");
        }
        if sm["event"] == "panel" {
            continue;
        }
        if let View::Participant(owner, _) = view {
            let start = owner == A && sm["node_id"] == "vote_start";
            if !start && sm["node_id"] != owner.node {
                return Err("foreign node");
            }
            if sm["event"] == "human_input_prompt"
                && (sm["assignee_actor_ids"] != json!([owner.actor])
                    || sm["response_ref"] != format!("{run}/{}", sm["node_id"].as_str().unwrap()))
            {
                return Err("incorrect prompt binding");
            }
        } else if sm["event"] == "human_input_prompt" {
            return Err("prompt shown in Full");
        }
    }
    if !rows.windows(2).all(|pair| timestamp(&pair[0]) >= timestamp(&pair[1])) {
        return Err("history order");
    }
    Ok(())
}

// Positive controls apply to the complete fixture, not to individual small pages.
fn check_participant(rows: &[Value], owner: Player, voted: bool) -> Result<(), &'static str> {
    if rows.iter().filter(|row| row["content"] == PUBLIC).count() != 1 {
        return Err("public chat missing or repeated");
    }
    let mut prompts = 0;
    let mut outputs = 0;
    for row in rows.iter().filter(|row| state(row)["node_id"] == owner.node) {
        match state(row)["event"].as_str() {
            Some("human_input_prompt") if row["content"] == owner.prompt => prompts += 1,
            Some("output") if row["content"] == owner.ballot
                && row["sender"] == owner.actor && row["role"] == "user" => {
                outputs += 1;
            }
            _ => return Err("unexpected vote event"),
        }
    }
    if prompts != 1 {
        return Err("own prompt missing or repeated");
    }
    if outputs != usize::from(voted) {
        return Err("incorrect ballot count");
    }
    Ok(())
}

struct Reader {
    guarded: Arc<ReadOnlyHistoryDb>,
    apps: [Router; 2],
    sid: String,
    run: String,
}

impl Reader {
    fn new(db: &Arc<LocalSqliteDbPlugin>, sid: &str, run: &str, user: &str) -> Self {
        let guarded = Arc::new(ReadOnlyHistoryDb::new(db.clone(), false));
        let apps = routers(guarded.clone(), "local", user, 0);
        Self { guarded, apps, sid: sid.into(), run: run.into() }
    }

    async fn request(&self, index: usize, query: &str, expected: StatusCode) -> Value {
        self.guarded.reset_counts();
        let prefix = ROUTES[index];
        let (status, body) = page(&self.apps[index], prefix, &self.sid, query).await;
        assert_eq!(status, expected, "route={prefix} query={query}");
        let reads = self.guarded.reads.load(Ordering::SeqCst);
        // OpenAPI can reject a foreign view before loading the session.
        assert!(reads <= 8, "route={prefix} query={query} reads={reads}");
        let messages = self.guarded.message_reads.load(Ordering::SeqCst);
        if status == StatusCode::FORBIDDEN {
            assert_eq!(messages, 0, "denied request queried messages on {prefix}");
            check_exposure(&body, &self.run, View::Forbidden).expect("history in rejection");
        } else {
            assert!(messages > 0, "expected a persisted history read");
        }
        let count = if prefix.is_empty() { &body } else { &body["data"] }.as_array().map(Vec::len);
        println!("route={prefix:?} query={query} status={status} rows={count:?} sql_reads={reads}");
        body
    }

    async fn rows(&self, query: &str, view: View) -> Vec<Value> {
        let mut reference = None;
        for (index, prefix) in ROUTES.iter().enumerate() {
            let body = self.request(index, query, StatusCode::OK).await;
            check_exposure(&body, &self.run, view).unwrap_or_else(|e| panic!("route={prefix} query={query}: {e}"));
            let rows = if prefix.is_empty() { &body } else { &body["data"] }
                .as_array().expect("HTTP message array");
            check_rows(rows, &self.run, view).unwrap_or_else(|e| panic!("route={prefix} query={query}: {e}"));
            if let Some(expected) = &reference {
                assert!(rows == expected, "HTTP projections differ for {query}");
            } else {
                reference = Some(rows.clone());
            }
        }
        reference.unwrap()
    }

    async fn participant(&self, owner: Player, voted: bool) -> Vec<Value> {
        let rows = self.rows("limit=100", View::Participant(owner, voted)).await;
        check_participant(&rows, owner, voted).expect("participant controls");
        rows
    }

    async fn forbidden(&self, query: &str) {
        for index in 0..ROUTES.len() {
            self.request(index, query, StatusCode::FORBIDDEN).await;
        }
    }
}

#[tokio::test]
async fn parallel_votes_remain_private_after_reopen() {
    for (voter, waiting) in [(A, B), (B, A)] {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("parallel.db");
        let vote = Vote::start(&path).await;
        let sid = vote.sid.clone();
        let run = vote.run.clone();
        let before_reopen = {
            let first = Reader::new(&vote.db, &sid, &run, voter.user);
            let second = Reader::new(&vote.db, &sid, &run, waiting.user);
            let initial = first.participant(voter, false).await;
            let pending = second.participant(waiting, false).await;
            vote.reject(voter, waiting).await;
            assert!(first.participant(voter, false).await == initial, "rejected vote changed history");
            assert!(second.participant(waiting, false).await == pending, "rejection changed sender history");

            vote.cast(voter, waiting).await;
            let submitted = first.participant(voter, true).await;
            assert!(second.participant(waiting, false).await == pending, "another vote changed history");
            (submitted, pending)
        };
        drop(vote);
        let reopened = Arc::new(LocalSqliteDbPlugin::new_file(&path).unwrap());
        let first = Reader::new(&reopened, &sid, &run, voter.user);
        let second = Reader::new(&reopened, &sid, &run, waiting.user);
        assert!(first.participant(voter, true).await == before_reopen.0, "voter history changed");
        assert!(second.participant(waiting, false).await == before_reopen.1, "pending history changed");
    }
}

// HTTP exposes an exclusive millisecond cursor, not the store's sequence number.
// At a page boundary several visible messages may share the same millisecond.
async fn check_pages(reader: &Reader, view: View, all: &[Value]) {
    let newest = timestamp(&all[0]);
    let older: Vec<_> = all.iter().filter(|row| timestamp(row) < newest).collect();
    assert!(older.iter().any(|row| row["content"] == PUBLIC), "empty older-page control");
    for limit in [1, 2] {
        let page = reader.rows(&format!("limit={limit}"), view).await;
        assert_eq!(page.len(), limit);
        for (actual, expected) in page.iter().zip(all) {
            assert_eq!(timestamp(actual), timestamp(expected));
            assert!(all.contains(actual), "unexpected small-page row");
        }
    }
    let page = reader.rows(&format!("limit=100&before={newest}"), view).await;
    assert!(page.iter().eq(older), "exclusive before returned a different visible window");
    let small = reader.rows(&format!("limit=1&before={newest}"), view).await;
    assert_eq!(small.len(), 1);
    assert_eq!(timestamp(&small[0]), timestamp(&page[0]));
    assert!(page.contains(&small[0]), "incorrect first older row");
    let oldest = timestamp(all.last().unwrap());
    assert!(reader.rows(&format!("limit=2&before={oldest}"), view).await.is_empty());
}

async fn set_scope(vote: &Vote, player: Player, scope: MessageViewScope) {
    let sessions = bcs_session_store::MySqlSessionStore::sqlite(vote.db.clone(), "local".into());
    sessions.update_participant_message_view_scope(&vote.sid, player.actor, scope).await.unwrap();
    let saved = sessions.try_get(&vote.sid).await.unwrap().unwrap();
    let participant = saved.participants.iter().find(|p| p.bot_uuid == player.actor).unwrap();
    assert_eq!(participant.message_view_scope, scope);
}

#[tokio::test]
async fn history_respects_current_view_on_each_page() {
    let dir = tempfile::tempdir().unwrap();
    let vote = Vote::start(&dir.path().join("views.db")).await;
    vote.cast(A, B).await;
    let reader = |user| Reader::new(&vote.db, &vote.sid, &vote.run, user);
    let a = reader(A.user);
    let b = reader(B.user);
    let submitted = a.participant(A, true).await;
    let pending = b.participant(B, false).await;
    check_pages(&a, View::Participant(A, true), &submitted).await;
    check_pages(&b, View::Participant(B, false), &pending).await;
    let explicit = b.rows(&format!("limit=100&view_bot_id={}", B.actor), View::Participant(B, false)).await;
    assert!(explicit == pending, "explicit self view changed history");

    // Change only the persisted scope, reusing the same authenticated routers.
    set_scope(&vote, B, MessageViewScope::Full).await;
    let full = b.rows("limit=100", View::Full(A)).await;
    let ballot = submitted.iter().find(|row| {
        state(row)["node_id"] == A.node && state(row)["event"] == "output"
    }).expect("voter's own output");
    assert_eq!(full.iter().filter(|row| *row == ballot).count(), 1,
        "Full compatibility control for the unpublished ballot");
    assert!(!full.iter().any(|row| state(row)["node_id"] == B.node), "pending node in Full");
    check_pages(&b, View::Full(A), &full).await;
    assert!(a.participant(A, true).await == submitted, "scope changed for another Human");
    set_scope(&vote, B, MessageViewScope::Participant).await;
    let restored = b.participant(B, false).await;
    assert!(restored == pending, "stale Full history after returning to Participant");
    check_pages(&b, View::Participant(B, false), &restored).await;
}

#[tokio::test]
async fn denied_views_do_not_read_messages() {
    let dir = tempfile::tempdir().unwrap();
    let vote = Vote::start(&dir.path().join("admission.db")).await;
    vote.cast(A, B).await;
    let reader = |user| Reader::new(&vote.db, &vote.sid, &vote.run, user);
    let foreign = format!("limit=100&view_bot_id={}", A.actor);
    let b = reader(B.user);
    b.participant(B, false).await;
    b.forbidden(&foreign).await;
    for user in [GROUP_ONLY_USER, "9009"] {
        let outsider = reader(user);
        outsider.forbidden(&foreign).await;
        // OpenAPI selects the authenticated Human when the view is omitted.
        // The external snapshot check requires default-view denial on both APIs.
        outsider.request(OPENAPI, "limit=100", StatusCode::FORBIDDEN).await;
        let own = format!("limit=100&view_bot_id=human_{user}");
        outsider.request(OPENAPI, &own, StatusCode::FORBIDDEN).await;
    }
}

#[tokio::test]
async fn history_checks_detect_injected_leaks() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("controls.db");
    let vote = Vote::start(&path).await;
    vote.cast(A, B).await;
    let sid = vote.sid.clone();
    let run = vote.run.clone();
    let mut submitted = Reader::new(&vote.db, &sid, &run, A.user).participant(A, true).await;
    let mut pending = Reader::new(&vote.db, &sid, &run, B.user).participant(B, false).await;
    let output = submitted.iter().find(|row| {
        state(row)["node_id"] == A.node && state(row)["event"] == "output"
    }).unwrap().clone();
    let private_id = &submitted.iter().find(|row| {
        state(row)["node_id"] == A.node && state(row)["event"] == "human_input_prompt"
    }).unwrap()["id"];
    let prompt = pending.iter().position(|row| state(row)["node_id"] == B.node).unwrap();

    let mut leaked = Value::Array(pending.clone());
    leaked[prompt]["content"] = json!(A.ballot);
    let waiting = View::Participant(B, false);
    assert_eq!(check_exposure(&leaked, &run, waiting), Err("foreign ballot"));
    let mut leaked = json!({"data": pending});
    leaked["data"][prompt]["metadata"]["state_machine"]["response_ref"] =
        json!(format!("{run}/{}", A.node));
    assert_eq!(check_exposure(&leaked, &run, waiting), Err("foreign response_ref"));
    let leaked = json!({"data": pending, "extra": {"message_id": private_id}});
    assert_eq!(check_exposure(&leaked, &run, waiting), Err("foreign prompt id"));
    let leaked = json!({"data": pending, "extra": {"message_id": output["id"]}});
    assert_eq!(check_exposure(&leaked, &run, waiting), Err("foreign output id"));
    let rejected = json!({"error": {"details": PUBLIC}});
    assert_eq!(check_exposure(&rejected, &run, View::Forbidden), Err("history in rejection"));
    pending.remove(prompt);
    assert_eq!(check_participant(&pending, B, false), Err("own prompt missing or repeated"));
    submitted.push(output.clone());
    assert_eq!(check_rows(&submitted, &run, View::Participant(A, true)), Err("duplicate message id"));
    submitted.last_mut().unwrap()["id"] = json!("distinct-id");
    assert_eq!(check_rows(&submitted, &run, View::Participant(A, true)), Err("duplicate logical event"));

    // Close every SQLite handle before copying the file (WAL). Widen only
    // this vote's audience in the disposable copy, then exercise both routes.
    drop(vote);
    let copy = dir.path().join("injected.db");
    std::fs::copy(path, &copy).unwrap();
    let db = Arc::new(LocalSqliteDbPlugin::new_file(copy).unwrap());
    let changed = db.execute(DbStatement::with_params(
        "UPDATE bcs_messages SET audience_actor_ids_json = ? \
         WHERE env = 'local' AND session_id = ? AND message_id = ? \
         AND message_type = 'state_machine_output' AND audience_kind = 'directed'",
        vec![json!([A.actor, B.actor]).to_string().into(), sid.as_str().into(),
            output["id"].as_str().unwrap().into()],
    )).await.unwrap();
    assert_eq!(changed.affected_rows, 1);
    let reader = Reader::new(&db, &sid, &run, B.user);
    for index in 0..ROUTES.len() {
        let body = reader.request(index, "limit=100", StatusCode::OK).await;
        assert_eq!(check_exposure(&body, &run, waiting), Err("foreign ballot"));
    }
}
