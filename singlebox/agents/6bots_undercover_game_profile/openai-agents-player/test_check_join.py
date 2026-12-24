"""The handoff receipt must belong to this SDK worker and this BCN run."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from evidence.check_join import INPUT, main, onboarding_timing, receipt


def exercise_records(sid, rid, bot):
    graph = {"definition": {"name": "Python 小满 BCN 产物联调"}, "run": {"run_id": rid, "session_id": sid, "status": "completed", "input": INPUT}}
    nodes = [{"node_id": name, "run_id": rid, "status": "completed", "delivery_request_id": f"smnode-{rid}-{name}-0",
              "assignee_bot_id": bot, "attempt": 0,
              "artifact_text": text} for name, text in (("speak_4", "断电时放在身边。"), ("vote_4", "我投2号"))]
    events = [{"event": event, "session_id": sid, "node": node["node_id"],
               "run_id": node["delivery_request_id"]} for node in nodes for event in ("accepted", "final")]
    events.insert(-1, dict(events[-1], event="vote_evidence", seat=2, refs=["E2"], basis="card"))
    return graph, nodes, events


class HandoffReceiptTest(unittest.TestCase):
    def test_ballot_must_match_the_single_sdk_decision_before_final(self):
        args = ("group:test", "sm-835ecde2-1775-4553-b30a-fb575d6c36ea", "xiaoman")
        graph, nodes, events = exercise_records(*args)
        with TemporaryDirectory() as tmp:
            log = Path(tmp) / "worker.log"

            def check(rows):
                log.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
                return receipt(*args, graph, nodes, log)

            self.assertEqual(check(events)["vote"], "我投2号")
            for bad_attempt in (1, False, None):
                nodes[1]["attempt"] = bad_attempt
                with self.assertRaises(ValueError):
                    check(events)
            nodes[1]["attempt"] = 0
            for wrong in (dict(events[-2], seat=1, refs=["E1"]), dict(events[-2], refs=["E1"]),
                          dict(events[-1], event="fallback_regular_draw", seat=2),
                          dict(events[-1], event="fallback_abstain"), dict(events[-2], seat=True)):
                with self.assertRaises(ValueError):
                    check(events[:-2] + [wrong, events[-1]])
            for bad in (events[:-2] + [events[-1]], events + [events[-2]], events[:-2] + events[-2:][::-1]):
                with self.assertRaises(ValueError):
                    check(bad)

    def test_onboarding_clock_uses_the_same_server_session_and_completed_run(self):
        session = {"id": "demo", "session_id": "demo", "created_at": 1000}
        run = {"session_id": "demo", "status": "completed", "created_at": 1500, "completed_at": 1801000}
        clock = onboarding_timing("demo", session, run)
        self.assertTrue(clock["within_30_minutes"])
        self.assertEqual(clock["elapsed_seconds"], 1800)
        self.assertFalse(onboarding_timing("demo", session, {**run, "completed_at": 1801001})["within_30_minutes"])
        for changed in ({"session_id": "old"}, {"status": "running"}, {"created_at": 999}, {"completed_at": None},
                        {"completed_at": 1499}, {"created_at": True}):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                onboarding_timing("demo", session, {**run, **changed})
        with self.assertRaises(ValueError):
            onboarding_timing("demo", {**session, "id": "other"}, run)

    def test_run_recheck_reads_the_default_worker_log_under_a_custom_runtime(self):
        sid, rid, bot = "group:test", "sm-835ecde2-1775-4553-b30a-fb575d6c36ea", "xiaoman"
        graph, nodes, events = exercise_records(sid, rid, bot)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bot_file = root / "profiles/undercover-player-xiaoman/.bcs/session.json"
            bot_file.parent.mkdir(parents=True)
            bot_file.write_text(json.dumps({"bot_uuid": bot}), encoding="utf-8")
            default_log = root / "undercover-openai-agents/xiaoman.log"
            default_log.parent.mkdir()
            default_log.write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
            graph["run"].update(created_at=2000, completed_at=3500)
            replies = [{**graph, "nodes": nodes}, {"node": nodes[0]}, {"node": nodes[1]}, {"id": sid, "created_at": 1000}]
            calls = [SimpleNamespace(stdout=json.dumps(reply), returncode=0) for reply in replies]
            args = ["check_join", "--session", sid, "--run", rid, "--runtime", str(root), "--time-from-session"]
            stdout = io.StringIO()
            with patch("sys.argv", args), patch("evidence.check_result.subprocess.run", side_effect=calls) as cli:
                with redirect_stdout(stdout), redirect_stderr(io.StringIO()):
                    main()
            self.assertEqual(json.loads(stdout.getvalue())["timing"]["elapsed_seconds"], 2.5)
            self.assertEqual(cli.call_args_list[-1].args[0][-3:], ["session", "get", sid])
            submit = [arg for arg in args if arg not in ("--run", rid)]
            with (patch("sys.argv", submit), patch("evidence.check_result.subprocess.run") as cli,
                  patch("evidence.check_join.table_scope", side_effect=ValueError("shared")),
                  self.assertRaisesRegex(ValueError, "shared")):
                main()
            cli.assert_not_called()
            for bad in ("", "  "):
                with (self.subTest(run=bad), patch("sys.argv", [bad if arg == rid else arg for arg in args]),
                      patch("evidence.check_result.subprocess.run") as cli, redirect_stderr(io.StringIO())):
                    with self.assertRaises(SystemExit):
                        main()
                    cli.assert_not_called()

    def test_exact_session_assignee_and_sdk_attempt_are_required(self):
        sid, rid, bot = "group:test", "sm-835ecde2-1775-4553-b30a-fb575d6c36ea", "xiaoman"
        graph, nodes, events = exercise_records(sid, rid, bot)
        with TemporaryDirectory() as tmp:
            log = Path(tmp) / "worker.log"
            log.write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
            check = lambda: receipt(sid, rid, bot, graph, nodes, log)
            self.assertEqual(check()["vote"], "我投2号")
            nodes[1]["artifact_text"] = "我弃权"
            with self.assertRaises(ValueError):
                check()
            events[-2] = dict(events[-1], event="fallback_abstain")
            log.write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
            self.assertEqual(check()["vote"], "我弃权")
            for obj, field, wrong in ((graph["run"], "session_id", "another:test"), (graph["run"], "input", {}),
                                      (graph["definition"], "name", "another exercise"), (nodes[0], "assignee_bot_id", "another"),
                                      (nodes[1], "run_id", "another run"), (nodes[1], "delivery_request_id", "retry"),
                                      (nodes[1], "status", "failed"), (nodes[1], "artifact_text", "我投4号"),
                                      (nodes[0], "artifact_text", "我的词是手电筒。")):
                with self.subTest(field=field):
                    prior, obj[field] = obj[field], wrong
                    with self.assertRaises(ValueError):
                        check()
                    obj[field] = prior
            events[-1]["event"] = "aborted"
            log.write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
            with self.assertRaises(ValueError):
                check()
