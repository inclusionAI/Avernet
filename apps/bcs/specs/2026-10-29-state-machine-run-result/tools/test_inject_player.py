import json
import sqlite3
import unittest

from inject_player import actual_dispatch_keys, eligible_candidates, record_successor_observation, select_candidate


class SelectionTest(unittest.TestCase):
    def test_selection_is_seeded_and_excludes_non_worker_or_inactive_nodes(self):
        nodes = [
            {"node_id": "speak_1", "status": "running", "assignee_bot_id": "a", "attempt": 0},
            {"node_id": "vote_2", "status": "running", "assignee_bot_id": "b", "attempt": 0},
            {"node_id": "speak_3", "status": "completed", "assignee_bot_id": "a", "attempt": 0},
            {"node_id": "collect", "status": "running", "assignee_bot_id": "a", "attempt": 0},
            {"node_id": "vote_start", "status": "running", "assignee_bot_id": "a", "attempt": 0},
            {"node_id": "speak_4", "status": "running", "assignee_bot_id": "manager", "attempt": 0},
        ]
        first, candidates = select_candidate(nodes, {"a", "b"}, 261001)
        self.assertEqual(len(candidates), 2)
        self.assertEqual(first, select_candidate(list(reversed(nodes)), {"a", "b"}, 261001)[0])
        self.assertEqual({select_candidate(nodes, {"a", "b"}, seed)[0]["assignee_bot_id"]
                          for seed in range(20)}, {"a", "b"})

    def test_empty_selection_fails_before_injection(self):
        with self.assertRaises(ValueError):
            select_candidate([], {"a"}, 1)
        with self.assertRaises(ValueError):
            select_candidate([{"node_id": "vote_1", "status": "running", "assignee_bot_id": "a", "attempt": 0}], {"a"}, 1, minimum=2)

    def test_candidates_require_a_delivered_websocket_dispatch(self):
        nodes = [
            {"node_id": "speak_1", "status": "running", "assignee_bot_id": "a", "attempt": 0,
             "delivery_request_id": "smnode-run-speak_1-0"},
            {"node_id": "vote_2", "status": "running", "assignee_bot_id": "b", "attempt": 0,
             "delivery_request_id": "smnode-run-vote_2-0"},
        ]
        dispatched = {("speak_1", 0, "a", "smnode-run-speak_1-0")}
        self.assertEqual(eligible_candidates(nodes, {"a", "b"}, dispatched), [nodes[0]])
        with self.assertRaises(ValueError):
            select_candidate(nodes, {"a", "b"}, 1, minimum=2, dispatched=dispatched)

    def test_dispatch_checkpoint_filter_excludes_pending_and_http_provider(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE bcs_collaboration_delivery_checkpoints (aggregate_id TEXT, operation_kind TEXT, node_id TEXT, aggregate_attempt INTEGER, payload_json TEXT, status TEXT)")
        def add(node, attempt, bot, status, target="web_socket"):
            payload = {"run_id": "run", "node_id": node, "attempt": attempt,
                       "assignee_bot_id": bot, "delivery_request_id": f"smnode-run-{node}-{attempt}",
                       "target": {"kind": target}}
            db.execute("INSERT INTO bcs_collaboration_delivery_checkpoints VALUES (?, 'bot_dispatch', ?, ?, ?, ?)",
                       ("run", node, attempt, json.dumps(payload), status))
        add("speak_1", 0, "a", "pending")
        add("vote_2", 0, "b", "delivering")
        add("speak_3", 0, "a", "delivered", "http_provider")
        db.commit()
        self.assertEqual(actual_dispatch_keys(db, "run"),
                         {("vote_2", 0, "b", "smnode-run-vote_2-0")})

    def test_successor_timestamp_is_first_observation(self):
        evidence = {"T4_new_run_running_ms": None}
        record_successor_observation(evidence, 10, "run-1")
        record_successor_observation(evidence, 70, "run-1")
        self.assertEqual(evidence["T4_new_run_running_ms"], 10)
        self.assertEqual(evidence["successor_run_id"], "run-1")


if __name__ == "__main__":
    unittest.main()
