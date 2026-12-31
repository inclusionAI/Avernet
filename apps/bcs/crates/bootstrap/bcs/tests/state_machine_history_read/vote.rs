//! Writable setup for the read-only history tests. All vote records come from
//! the one-shot runtime, including their audience and response references.
use super::*;
use bcs_collaboration_runtime::CollaborationRuntime;
use bcs_domain::{MessageAudience, MessageVisibilityDomain, NewMessage, SenderType};
use std::{path::Path, time::Duration};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) struct Player {
    pub user: &'static str,
    pub actor: &'static str,
    pub node: &'static str,
    pub prompt: &'static str,
    pub ballot: &'static str,
}

pub(super) const A: Player = Player {
    user: "1001", actor: "human_1001", node: "vote_a",
    prompt: "Alpha private prompt", ballot: "Alpha chooses seat 3",
};
pub(super) const B: Player = Player {
    user: "2002", actor: "human_2002", node: "vote_b",
    prompt: "Bravo private prompt", ballot: "Bravo chooses seat 4",
};
pub(super) const DENIED: &str = "Rejected proxy ballot";
pub(super) const PUBLIC: &str = "The room is open";
pub(super) const GROUP_ONLY_USER: &str = "3003";

// Human gates at the start and tally keep the scenario independent of Bot delivery.
fn parallel_vote() -> String {
    format!(r#"
name: Parallel vote
participants:
  driver:
    required: false
runtime:
  kind: state_machine
  state_machine:
    version: 1
    graph_mode: acyclic
    nodes:
      vote_start:
        kind: human_input
        display_name: Open
        assignee: {{ type: runtime_actor, actor: {a} }}
        instruction: Open voting
        node_timeout_ms: 600000
        transitions:
          complete: {{ targets: [vote_a, vote_b] }}
      vote_a:
        kind: human_input
        display_name: A
        assignee: {{ type: runtime_actor, actor: {a} }}
        instruction: {prompt_a}
        node_timeout_ms: 600000
        transitions:
          complete: {{ targets: [tally] }}
      vote_b:
        kind: human_input
        display_name: B
        assignee: {{ type: runtime_actor, actor: {b} }}
        instruction: {prompt_b}
        node_timeout_ms: 600000
        transitions:
          complete: {{ targets: [tally] }}
      tally:
        kind: human_input
        display_name: Tally
        assignee: {{ type: runtime_actor, actor: {a} }}
        instruction: Close voting
        node_timeout_ms: 600000
"#, a = A.actor, b = B.actor, prompt_a = A.prompt, prompt_b = B.prompt)
}

// HTTP before is an exclusive millisecond cursor. Keep the public marker
// older than both prompts, and the first ballot newer than either prompt.
async fn next_tick() {
    let now = bcs_protocol::now_ms();
    tokio::time::timeout(Duration::from_secs(1), async {
        while bcs_protocol::now_ms() <= now {
            tokio::time::sleep(Duration::from_millis(1)).await;
        }
    }).await.expect("clock did not advance");
}

pub(super) struct Vote {
    pub db: Arc<LocalSqliteDbPlugin>,
    pub sid: String,
    pub run: String,
    runtime: CollaborationRuntime,
}

impl Vote {
    pub async fn start(path: &Path) -> Self {
        let db = Arc::new(LocalSqliteDbPlugin::new_file(path).unwrap());
        bcs::migrations::run_sqlite_migrations(db.as_ref()).await.unwrap();
        let groups = Arc::new(bcs_group_store::MySqlGroupStore::sqlite(db.clone(), "local".into()));
        let core = Arc::new(bcs_group::GroupCore::with_repo(groups.clone()));
        let sessions = Arc::new(bcs_session_store::MySqlSessionStore::sqlite(db.clone(), "local".into()));
        let messages = Arc::new(bcs_message_store::MySqlMessageStore::sqlite(db.clone(), "local".into()));
        let store = Arc::new(bcs_collaboration_store::MySqlCollaborationStore::sqlite(db.clone(), "local".into()));

        let mut participants = vec![
            Participant::bot("manager", ParticipantRole::Manager),
            Participant::bot("worker", ParticipantRole::Worker),
        ];
        // RFC C15's X belongs to the group, but never joins this session.
        let mut roster = participants.clone();
        let observer = format!("human_{GROUP_ONLY_USER}");
        roster.push(Participant::human(&observer, ParticipantRole::Observer));
        let mut group = Group::new("game", "manager", roster);
        group.group_strategy = GroupStrategy::ManagerWorker;
        core.upsert(group).await.unwrap();
        for player in [A, B] {
            let mut human = Participant::human(player.actor, ParticipantRole::Observer);
            human.mode = Some(ParticipantMode::Present);
            human.message_view_scope = MessageViewScope::Participant;
            participants.push(human);
        }
        let session = sessions.create("game", NewSessionParams {
            session_kind: SessionKind::Chat,
            participants,
            message_visibility_version: 1,
            ..Default::default()
        }).await.unwrap();
        assert!(core.get("game").await.unwrap().get_participant(&observer).is_some());
        assert!(session.participants.iter().all(|p| p.bot_uuid != observer));
        let sid = session.id;
        messages.append_message(NewMessage {
            group_id: "game".into(), session_id: sid.clone(),
            sender_id: "manager".into(), sender_type: SenderType::Bot,
            message_type: "chat".into(), content: json!({"text": PUBLIC}),
            client_msg_id: None, owner_bot_id: None, run_id: String::new(),
            visibility_domain: MessageVisibilityDomain::ManagerWorker,
            audience: Some(MessageAudience::Public), created_at: bcs_protocol::now_ms(),
        }).await.unwrap();
        next_tick().await;

        let runtime = CollaborationRuntime::new(
            store.clone(), store.clone(), store.clone(), store, core,
            Arc::new(bcs_session::SessionManagementServiceImpl::new(sessions, groups)),
            Arc::new(bcs_test_support::NoopBotDeliveryPort), Arc::new(UnusedPorts),
        ).with_message_repo(messages).with_history_persistence(true).with_history_cutoff_timestamp(0);
        let started = runtime.start_session_state_machine_run(StartSessionStateMachineRunCommand {
            session_id: sid.clone(), caller_bot_id: "manager".into(),
            definition_yaml: parallel_vote(), participant_bindings: Default::default(),
            opening_message: None, input: json!({"round": 1}), judge_available: false,
        }).await.expect("start ManagerWorker vote");
        let vote = Self { db, sid, run: started.view.run.run_id, runtime };
        vote.respond(A, "vote_start", "Begin").await.expect("open parallel voting");
        vote.check_pending(A, true).await;
        vote.check_pending(B, true).await;
        vote
    }

    async fn respond(&self, caller: Player, node: &str, content: &str)
        -> Result<RespondHumanNodeOutcome, CollaborationRuntimeError>
    {
        self.runtime.respond_human_node(RespondHumanNodeCommand {
            run_id: self.run.clone(), node_id: node.into(), caller_actor_id: caller.actor.into(),
            content: content.into(), source: HumanResponseSource::Http,
        }).await
    }

    async fn check_pending(&self, player: Player, expected: bool) {
        let nodes = self.runtime.list_pending_human_nodes(ListPendingHumanNodesCommand {
            run_id: self.run.clone(), caller_actor_id: player.actor.into(),
        }).await.unwrap();
        assert_eq!(nodes.len(), usize::from(expected), "pending count for {}", player.node);
        if expected {
            assert_eq!(nodes[0].node_id, player.node);
            assert!(nodes[0].instruction == player.prompt, "incorrect private prompt");
        }
    }

    pub async fn reject(&self, voter: Player, other: Player) {
        // Include hidden rows. An erroneous Full-only write would be invisible
        // to both Participant readers even if it contained the rejected text.
        let history = || self.db.query(DbStatement::with_params(
            "SELECT message_id, content, audience_kind, audience_actor_ids_json \
             FROM bcs_messages WHERE env = 'local' AND session_id = ? ORDER BY session_seq",
            vec![self.sid.as_str().into()],
        ));
        let before = history().await.unwrap();
        let result = self.respond(other, voter.node, DENIED).await;
        assert!(matches!(result, Err(CollaborationRuntimeError::Forbidden(_))));
        assert!(history().await.unwrap() == before, "rejected submission mutated stored history");
        self.check_pending(voter, true).await;
        self.check_pending(other, true).await;
    }

    pub async fn cast(&self, voter: Player, other: Player) {
        next_tick().await;
        let result = self.respond(voter, voter.node, voter.ballot).await.expect("cast own ballot");
        assert_eq!(result.node.status, StateMachineNodeStatus::Completed);
        assert_eq!(result.node.attempt, 0, "one-shot vote must use its first attempt");
        assert_eq!(result.node.responded_by.as_deref(), Some(voter.actor));
        assert_eq!(result.run.status, StateMachineRunStatus::Running);
        self.check_pending(voter, false).await;
        self.check_pending(other, true).await;
        let view = self.runtime.get_state_machine_run_for_human(HumanRunAccessCommand {
            run_id: self.run.clone(), caller_actor_id: voter.actor.into(),
        }).await.unwrap().expect("active run");
        let tally = view.nodes.iter().find(|node| node.node_id == "tally").expect("tally node");
        assert_eq!(tally.status, StateMachineNodeStatus::Pending);

        // Check the producer's actual rows independently of the HTTP visibility filter.
        let messages = bcs_message_store::MySqlMessageStore::sqlite(self.db.clone(), "local".into());
        let keys = [
            format!("{}:{}:0:human-input-prompt", self.run, A.node),
            format!("{}:{}:0:human-input-prompt", self.run, B.node),
            bcs_domain::state_machine_history::output_message_key(&self.run, voter.node, result.node.attempt),
        ];
        let rows = messages.get_state_machine_messages_by_keys(&self.sid, &keys).await.unwrap();
        assert_eq!(rows.len(), 3);
        for (player, event, kind, text) in [
            (A, "human_input_prompt", "state_machine_human_input_prompt", A.prompt),
            (B, "human_input_prompt", "state_machine_human_input_prompt", B.prompt),
            (voter, "output", "state_machine_output", voter.ballot),
        ] {
            let row = rows.iter().find(|row| {
                let meta = &row.content["metadata"]["state_machine"];
                meta["node_id"] == player.node && meta["event"] == event
            }).expect("missing stored voting event");
            assert_eq!(row.message_type, kind);
            if event == "output" {
                assert_eq!(row.sender_type, SenderType::Human);
                assert_eq!(row.sender_id, player.actor);
            }
            assert!(row.content["text"] == text, "wrong stored content for {}", player.node);
            assert_eq!(row.visibility_domain, Some(MessageVisibilityDomain::StateMachine));
            assert_eq!(row.audience, Some(MessageAudience::Directed { actor_ids: vec![player.actor.into()] }));
        }
    }
}
