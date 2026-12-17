"""Check the original judge's saved rows against the parents delivered to its manager."""
import copy
import json
import unittest

from audit_referee import audit, vote_outcomes

HUMAN, MANAGER, SID = "human_001", "本桌主持人", "bcs_grp_abc:12345678"


def compiled(round_no=3, stage="pk", attempt=2, node="tally", sender="bcs_state_machine"):
    parent, action = ("vote", "votes-set") if node == "tally" else ("speak", "speeches-set")
    body = (f"[State Machine Task]\nnode_id: {node}\n[Input]\n" +
            json.dumps({"game": "谁是卧底", "round": round_no}, ensure_ascii=False) +
            f'\n\n[Upstream Outputs]\n[{parent}_2]\n我投5号\n\n[{parent}_5]\n{{"vote":"我投2号"}}' +
            f"\n\n[Instruction]\nundercover.py {action} --session '<当前会话ID>' --round {round_no} "
            f"--stage {stage} --attempt {attempt} --json '<JSON>'")
    prompt = (f'<GroupContext>\nGroupContext.session_id: "{SID}"\nGroupContext.recipient: "{MANAGER}"\n'
              f'</GroupContext>\n[BCS Group Context]\n- 你的角色: manager\n'
              f'- 发送者bot_id: {sender}\n\n[消息内容]\n{body}')
    return {"type": "context.compiled", "runId": "trace-id", "data": {"prompt": prompt}}


class RefereeAuditTest(unittest.TestCase):
    def setUp(self):
        self.stage = {"renders": {"vote": 2}, "votes": {
            "2": {"raw": "我投5号"}, "5": {"raw": '{"vote":"我投2号"}'}}}
        self.state = {"session_id": SID, "referee_uuid": MANAGER, "phase": "AWAIT_NEXT_ROUND",
                      "rounds": [{"round": 3, "pk": self.stage}]}

    def test_reject_ambiguous_routes_and_worker_copies_of_a_manager_task(self):
        from referee_nodes import delivery
        prompt = compiled()["data"]["prompt"]
        self.assertEqual(delivery([{"type": "text", "text": prompt}]).node, "tally")
        for bad in (prompt.replace("manager", "worker"), prompt.replace("bcs_state_machine", HUMAN),
                    prompt.replace("</GroupContext>", f'GroupContext.session_id: "{SID}"\n</GroupContext>'),
                    prompt.replace("node_id: tally", "node_id: vote_3")):
            self.assertIsNone(delivery(bad))

    def test_matches_exact_human_input_and_current_pk_attempt_only(self):
        stale = compiled(attempt=1)
        foreign = compiled()
        foreign["data"]["prompt"] = foreign["data"]["prompt"].replace(SID, SID+"a")
        mutated_stale = copy.deepcopy(stale)
        mutated_stale["data"]["prompt"] = mutated_stale["data"]["prompt"].replace("我投5号", "旧票")
        answer = audit(self.state, [stale, mutated_stale, foreign, compiled(sender=HUMAN), compiled(), compiled()])
        self.assertTrue(answer["all_rendered_inputs_match"])
        self.assertEqual(len(answer["nodes"]), 1)
        row = answer["nodes"][0]
        self.assertEqual((row["stage"], row["attempt"], row["matched_seats"]), ("pk", 2, 2))
        self.assertNotIn("我投", json.dumps(answer, ensure_ascii=False))

    def test_identifies_changed_parent_missing_trace_and_precheck(self):
        self.stage["votes"]["5"]["raw"] = "我投2号"
        run = compiled()
        error = {"type":"model.completed", "runId":"trace-id", "data":{"promptErrorSource":"precheck"}}
        answer = audit(self.state, [run, error])
        self.assertEqual(answer["nodes"][0]["different_seats"], [5])
        self.assertFalse(answer["all_rendered_inputs_match"])
        self.assertTrue(answer["nodes"][0]["precheck_observed"])
        self.stage["votes"] = {}
        self.assertEqual(audit(self.state, [run])["nodes"][0]["status"], "unrecorded")
        self.assertEqual(audit(self.state, [])["nodes"][0]["status"], "missing_trace")
        self.assertFalse(audit({**self.state, "rounds": []}, [])["all_rendered_inputs_match"])
        legacy = {"round": 1, "speeches": {"2": {"raw": "旧局发言"}}}
        self.state["rounds"].append(legacy)
        self.assertEqual(audit(self.state, [run])["nodes"][-1]["status"], "unknown_attempt")

    def test_changed_speech_shows_whether_the_source_already_broke_the_rule(self):
        record = {"renders": {"speak": 1}, "speeches": {"2": {"raw": "长" * 26, "violation": "超过 25 字"},
                                                        "5": {"raw": '{"vote":"我投2号"}', "violation": None}}}
        state = {**self.state, "words": {"civilian": "台灯", "undercover": "蜡烛"},
                 "seats": [{"seat": i, "word": "台灯"} for i in (2, 5)], "rounds": [{"round": 3, **record}]}
        answer = audit(state, [compiled(stage="regular", attempt=1, node="collect")])
        self.assertEqual(answer["nodes"][0]["changed_speeches"],
                         [{"seat": 2, "source_chars": 4, "saved_chars": 26,
                           "source_violation": None, "saved_violation": "超过 25 字"}])
        self.assertNotIn("台灯", json.dumps(answer, ensure_ascii=False))

    def test_reports_exact_history_wrapper_without_exposing_name_or_speech(self):
        person, source = "示例玩家", "我投5号"
        wrong = {"raw": str({"player": person, "text": source}), "violation": "超过 25 字"}
        state = {**self.state, "words": {"civilian": "台灯", "undercover": "蜡烛"},
                 "seats": [{"seat": 2, "word": "台灯", "display": person}],
                 "rounds": [{"round": 3, "renders": {"speak": 1}, "speeches": {"2": wrong}}]}
        event = compiled(stage="regular", attempt=1, node="collect")
        details = audit(state, [event])["nodes"][0]["changed_speeches"][0]
        self.assertTrue(details["matches_history_object"])
        wrong["raw"] = str({"player": "2号 " + person, "text": source})
        self.assertTrue(audit(state, [event])["nodes"][0]["changed_speeches"][0]["matches_history_object"])
        wrong["raw"] = source
        event["data"]["prompt"] = event["data"]["prompt"].replace(source, "**" + source + "**")
        self.assertTrue(audit(state, [event])["nodes"][0]["changed_speeches"][0]["dropped_outer_bold"])
        event["data"]["prompt"] = event["data"]["prompt"].replace("**" + source + "**", source)
        for private in (person, source):
            self.assertNotIn(private, json.dumps(details, ensure_ascii=False))
        for fake in ({"player": "其他玩家", "text": source}, {"player": person, "text": source + "。"}):
            wrong["raw"] = str(fake)
            self.assertNotIn("matches_history_object", audit(state, [event])["nodes"][0]["changed_speeches"][0])

    def test_consistency_requires_the_actual_tie_candidates_and_revote_backfill(self):
        seats = [{"seat": n, "kind": "bot", "bot_uuid": f"b-{n}", "word": "台灯"} for n in (2, 5)]
        game = {**self.state, "seats": seats, "words": {"civilian": "台灯", "undercover": "蜡烛"}}
        self.stage["votes"]["5"]["raw"] = "我投2号"
        for s, target in (("2", 5), ("5", 2)):
            self.stage["votes"][s].update(target=target, note=None, display=f"我投{target}号", violation=None)
        self.stage.update(order=[2, 5], counts={"2": 1, "5": 1}, tie=True, tallied=True, eliminated=None)
        regular = game["rounds"][0]
        regular.update(copy.deepcopy(self.stage))
        events = [compiled(stage="regular"), compiled()]
        for e in events:
            prompt = e["data"]["prompt"]
            e["data"]["prompt"] = prompt.replace('{"vote":"我投2号"}', '我投2号')
        first = audit(game, events)
        self.assertTrue(first["all_rendered_inputs_match"])
        self.assertTrue(first["all_observed_tallies_match"])
        self.assertEqual(first["nodes"][0]["vote_outcomes"]["expected_pk"], [2, 5])
        self.assertEqual(first["nodes"][1]["vote_outcomes"]["expected_pk"], [])
        for obj, key, bad in ((regular, "eliminated", 2), (regular, "counts", {"2": 2}),
                              (self.stage, "order", [2, 3]), (self.stage, "tie", False),
                              (regular["votes"]["2"], "target", None)):
            value, obj[key] = obj[key], bad
            self.assertFalse(audit(game, events)["all_observed_tallies_match"])
            obj[key] = value
        for key, bad in (("display", "我弃权"), ("note", "弃权"), ("violation", "超过 25 字"), ("raw", "我弃权")):
            record = self.stage["votes"]["2"]
            old, record[key] = record[key], bad
            result = audit(game, events)
            self.assertFalse(result["all_observed_tallies_match"])
            self.assertEqual(result["nodes"][1]["vote_outcomes"]["inconsistent_records"], [2])
            record[key] = old
        self.assertFalse(audit(game, [])["all_observed_tallies_match"])
        regular["order"].append(2)
        self.assertFalse(audit(game, events)["all_observed_tallies_match"])
        regular["order"].pop()
        previous = {"round": 1, "order": [2, 5], "eliminated": 2}
        game["rounds"].insert(0, previous)
        self.assertTrue(audit(game, events)["nodes"][0]["unexpected_voters"])
        self.assertFalse(audit(game, events)["all_observed_tallies_match"])
        previous["eliminated"] = None
        self.assertTrue(audit(game, events)["all_observed_tallies_match"])
        game["rounds"].pop(0)
        self.stage["renders"].clear()
        self.assertFalse(audit(game, events)["all_observed_tallies_match"])
        self.stage["renders"]["vote"] = 2
        del self.stage["votes"]["2"]
        events[1]["data"]["prompt"] = events[1]["data"]["prompt"].replace("[vote_2]\n我投5号\n\n", "")
        self.assertFalse(audit(game, events)["all_observed_tallies_match"])

    def test_vote_semantics_keep_exact_mismatch_and_restore_historical_eligibility(self):
        words = {"civilian": "手套", "undercover": "围巾"}
        seats = [{"seat": n, "alive": False, "kind": "bot", "bot_uuid": f"bot-{n}", "word": "手套"}
                 for n in (1, 2, 3)]
        state = {"seats": seats, "words": words}
        regular = {"order": [1, 2, 3], "votes": {"1": {"target": 2, "note": None},
                   "2": {"target": 3, "note": None}, "3": {"target": None, "note": "弃权"}}}
        parents = {"1": "我投 2 号", "2": "我投1号", "3": "我弃权"}
        result = vote_outcomes(state, regular, regular, parents)
        self.assertEqual(result, {"compared_seats": 3, "changed_seats": [2], "invalid_source_seats": []})
        pk = {"order": [1, 2], "votes": regular["votes"]}
        self.assertEqual(vote_outcomes(state, regular, pk, parents)["invalid_source_seats"], [3])
        secret = {**parents, "1": "手套，我投2号"}
        self.assertEqual(vote_outcomes(state, regular, regular, secret)["invalid_source_seats"], [1])
        self.assertIsNone(vote_outcomes(state, regular, regular, {"1": "我投2号"}))

    def test_conflicting_inputs_do_not_pass_and_regular_stage_is_separate(self):
        one, other = compiled(), compiled()
        other["data"]["prompt"] = other["data"]["prompt"].replace("我投5号", "我投3号")
        self.state["rounds"][0].update(renders={"speak":1}, speeches={})
        result = audit(self.state, [one, other, compiled(stage="regular", attempt=1, node="collect")])
        self.assertEqual([n["status"] for n in result["nodes"]], ["unrecorded", "conflicting_inputs"])
        self.assertFalse(result["all_rendered_inputs_match"])
