use std::sync::{Arc, Mutex};

use bcs_message_flow::BcsGroupMessageHistory;
use bcs_service_api::{
    BotActor, BotDeliveryTarget, CallerContext, GroupHistoryBotRequestPort, GroupHistoryCommand,
    GroupMessageHistoryService, Participant, ParticipantRole, SessionHistoryCommand,
};
use serde_json::{Value, json};

#[path = "../../../../test-support/message_flow_contract_support.rs"]
mod support;

const PRIVATE: &str = "[from:BCS State Machine][State Machine Run Result]\n{\"run_id\":\"hidden\"}";

struct History {
    newest_first: Vec<(u64, &'static str)>,
    ascending: bool,
    stuck: bool,
    calls: Mutex<Vec<Value>>,
}

#[async_trait::async_trait]
impl GroupHistoryBotRequestPort for History {
    async fn send_history_request(&self, target: BotDeliveryTarget, method: &str, params: Value, timeout: u64)
        -> Result<Value, String> {
        assert_eq!(method, "chat.history");
        assert_eq!(target.bot_id(), "bot-driver");
        assert!((1..=30_000).contains(&timeout));
        let limit = params["limit"].as_u64().unwrap() as usize;
        assert!((1..=1000).contains(&limit));
        let before = params["before"].as_u64();
        self.calls.lock().unwrap().push(params);
        let mut rows = self.newest_first.iter()
            .filter(|(at, _)| self.stuck || before.is_none_or(|cursor| *at < cursor))
            .map(|(at, text)| json!({"role": "user", "timestamp": at, "content": text}))
            .collect::<Vec<_>>();
        let more = self.stuck || rows.len() > limit;
        rows.truncate(limit);
        let next = rows.last().map(|row| row["timestamp"].clone());
        if self.ascending { rows.reverse(); }
        Ok(json!({"messages": rows, "has_more": more, "next_before": next}))
    }
}

async fn fixture(rows: Vec<(u64, &'static str)>, ascending: bool, stuck: bool)
    -> (BcsGroupMessageHistory, Arc<History>) {
    let f = support::FlowTestSupport::new_group_with_driver_and_observer().await;
    let request = Arc::new(History { newest_first: rows, ascending, stuck, calls: Mutex::default() });
    (BcsGroupMessageHistory::new(f.group, f.registry, f.bot_delivery, request.clone()), request)
}

fn session(limit: u64, before: Option<u64>) -> SessionHistoryCommand {
    SessionHistoryCommand {
        caller: CallerContext::Bot(BotActor { bot_uuid: "bot-driver".into() }),
        group_id: "group-1".into(), session_id: "group-1:00000000".into(),
        session_participants: vec![Participant::bot("bot-driver", ParticipantRole::Driver)],
        view_bot_id: None, limit, before,
    }
}

#[tokio::test]
async fn legacy_private_window_recovers_the_nearest_public_page_in_provider_order() {
    for ascending in [false, true] {
        let (history, request) = fixture(vec![
            (50, PRIVATE), (40, PRIVATE), (30, "three"), (20, "two"), (10, "one"),
        ], ascending, false).await;
        let first = history.get_session_history(session(2, None)).await.unwrap();
        let visible = first.messages.iter().map(|m| m.content.as_str()).collect::<Vec<_>>();
        assert_eq!(visible, if ascending { vec!["two", "three"] } else { vec!["three", "two"] });
        assert_eq!(first.next_before, Some(20));
        assert!(!serde_json::to_string(&first).unwrap().contains("hidden"));
        let second = history.get_session_history(session(2, first.next_before)).await.unwrap();
        assert_eq!(second.messages.len(), 1);
        assert_eq!(second.messages[0].content, "one");
        let calls = request.calls.lock().unwrap();
        assert_eq!(calls.len(), 3);
        assert!(calls.iter().all(|p| p["session_key"] == "group-1" && p.get("bcs_session_id").is_none()));
    }
}

#[tokio::test]
async fn private_window_keeps_public_rows_at_the_boundary_for_group_and_session_reads() {
    for group in [false, true] {
        let (history, request) = fixture(vec![(50, PRIVATE), (50, "same time"), (40, "older")], true, false).await;
        let cmd = session(1, Some(51));
        let (messages, next) = if group {
            let page = history.get_history(GroupHistoryCommand {
                caller: cmd.caller, group_id: cmd.group_id, view_bot_id: None, limit: 1, before: cmd.before,
            }).await.unwrap();
            (page.messages, page.next_before)
        } else {
            let page = history.get_session_history(cmd).await.unwrap();
            (page.messages, page.next_before)
        };
        assert_eq!(messages.len(), 1);
        assert_eq!(messages[0].content, "same time");
        assert_eq!(next, Some(50));
        assert_eq!(request.calls.lock().unwrap().len(), 2);
    }
}

#[tokio::test]
async fn private_window_never_returns_hidden_cursors_or_loops_on_a_stuck_provider() {
    let (history, request) = fixture(vec![(50, PRIVATE)], false, true).await;
    let page = history.get_session_history(session(1, None)).await.unwrap();
    assert!(page.messages.is_empty());
    assert_eq!(page.next_before, None);
    assert!((2..=3).contains(&request.calls.lock().unwrap().len()));

    for (rows, cursor) in [(vec![(50, PRIVATE)], None), (vec![(50, PRIVATE), (40, "visible"), (30, "older")], Some(40))] {
        let (history, request) = fixture(rows, false, false).await;
        let page = history.get_session_history(session(2, None)).await.unwrap();
        assert_eq!(page.next_before, cursor);
        assert_eq!(request.calls.lock().unwrap().len(), 1);
    }
}

#[tokio::test]
async fn private_window_advances_past_repeated_notices_with_bounded_requests() {
    for (count, limit, reads) in [(40, 1, 3), (1000, 1000, 2)] {
        let mut rows = (2..=count + 1).rev().map(|at| (at, PRIVATE)).collect::<Vec<_>>();
        rows.push((1, "oldest visible"));
        let (history, request) = fixture(rows, false, false).await;
        let page = history.get_session_history(session(limit, None)).await.unwrap();
        assert_eq!(page.messages.len(), 1);
        assert_eq!(page.messages[0].content, "oldest visible");
        assert_eq!(page.next_before, Some(1));
        let calls = request.calls.lock().unwrap();
        assert_eq!(calls.len(), reads);
        assert!(calls.last().unwrap()["before"].as_u64().unwrap() < count + 1);
    }
}
