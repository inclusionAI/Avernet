"""偷看者测试（#2609）：以一名人类的身份走遍可访问出口，断言拿不到别人的信息。

与 RFC §8 / 威胁模型 §7 的可见性矩阵逐格对应：

| 测试 | 本文件 |
| --- | --- |
| T1 群聊/公告/公开输出不含任何玩家的词 | test_public_surfaces_never_carry_a_word |
| T2 人类节点 instruction 不含词，且绑定到本人 | test_human_nodes_are_bound_and_wordless |
| T4 副屏参数不含词语、不含按人定制字段 | test_public_surfaces_never_carry_a_word |
| T5 run.input / 公开面板投影不含词语 | test_public_surfaces_never_carry_a_word |
| T7 Bot 的 profile / workspace 不含他人的词（含负向注入） | test_bot_workspaces_never_carry_another_players_word |
| T8 人类节点的上游只有 vote_start，没有其他人类节点 | test_human_vote_has_no_human_upstream |
| T10 词条目 visible_to 恰好是主持人 + 本人 | test_word_entries_are_owner_only |
| T11 人为把词写进公开参数，上面的断言必须失败 | test_injected_public_param_leak_is_caught |
| T13 玩家 Bot 全部出局后 vote_start 由已出局 Bot 担任 | test_eliminated_bot_starts_vote |

服务端侧（pending 按身份过滤、替别人提交被拒、参与者视角历史）由 BCS 的
`multi_human_input` / `runtime_progression::multi_human_votes` 覆盖；副屏侧
（计票前不请求票面、取词只认本人条目）由 panel 的 focused.mjs 覆盖。
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shlex
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).parents[1] / "scripts" / "undercover.py"
spec = importlib.util.spec_from_file_location("undercover_peeker", SCRIPT)
assert spec and spec.loader
uc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(uc)

SESSION = "group:peeker"
HUMANS = ("human_a", "human_b")
BOTS = ("bot-1", "bot-2", "bot-3", "bot-4", "bot-5")


def node_blocks(yaml_text: str) -> dict[str, str]:
    blocks: dict[str, str] = {}
    current = None
    for line in yaml_text.splitlines():
        if line.startswith("      ") and not line.startswith("       ") and line.strip().endswith(":"):
            current = line.strip()[:-1]
            blocks[current] = ""
        elif current:
            blocks[current] += line + "\n"
    return blocks


class PeekerIsolationTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {"BOT_DATA_DIR": self.temp.name}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.contexts: list[list[str]] = []
        self.context_result = (0, '{"ok":true}', "")

    def session(self):
        participants = [{"bot_uuid": "host-id", "bot_name": "主持人", "actor_kind": "bot", "role": "manager"}]
        participants += [{"bot_uuid": b, "bot_name": f"玩家{b}", "actor_kind": "bot", "role": "worker"} for b in BOTS]
        participants += [{"bot_uuid": h, "bot_name": h.upper(), "actor_kind": "human", "mode": "present"} for h in HUMANS]
        return {"id": SESSION, "group_id": "group", "participants": participants}

    def cli(self, *args, **kwargs):
        if args[:2] == ("session", "get"):
            return 0, json.dumps(self.session()), ""
        if args[:2] == ("group-context", "add"):
            self.contexts.append(list(args))
            return self.context_result
        return 0, '{"allowed":true}', ""

    def invoke(self, *args):
        out = io.StringIO()
        with patch("sys.argv", [str(SCRIPT), *args]), contextlib.redirect_stdout(out):
            try:
                uc.main()
            except SystemExit as exc:
                self.assertIn(exc.code, (0, 2))
        return json.loads(out.getvalue())

    def deal(self, players: int = 5, seed: int = 7):
        with patch.object(uc, "bcs_cli", side_effect=self.cli):
            begin = self.invoke("begin", "--session", SESSION, "--group", "group", "--referee-uuid", "host-id",
                                "--players", str(players), "--undercover", "1")
            args = shlex.split(begin["init_command"])[1:] + ["--seed", str(seed)]
            init = self.invoke(*args)
        self.assertTrue(init["ok"], init)
        return begin, init

    def rendered(self):
        self.deal()
        speak = uc.prepare_speak_run(SESSION, False)
        state = uc.load_state(SESSION)
        vote_yaml, _ = uc.render_vote_yaml(state)
        return state, speak, vote_yaml

    def assert_no_words(self, payload, state, where: str):
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        for word in state["words"].values():
            self.assertNotIn(word, text, f"word leaked through {where}")

    # T1/T4/T5：所有公开出口（群聊公告、init/status 输出、副屏参数、run.input、投票面板投影）
    def test_public_surfaces_never_carry_a_word(self):
        state, speak, _ = self.rendered()
        panel = json.loads(Path(speak["panel_params_path"]).read_text(encoding="utf-8"))
        run_input = json.loads(Path(speak["input_path"]).read_text(encoding="utf-8"))
        vote_panel = uc.public_panel_projection(state, "vote", 1)
        with patch.object(uc, "bcs_cli", side_effect=self.cli):
            status = self.invoke("status", "--session", SESSION, "--full")
        for name, payload in (("speak panel", panel), ("vote panel", vote_panel), ("run.input", run_input),
                              ("announcement", speak["announcement"]), ("status", status)):
            self.assert_no_words(payload, state, name)
        for params in (panel, vote_panel):
            self.assertNotIn("currentViewerActorId", params)
            self.assertNotIn("currentAction", params)

    # T2：人类节点绑定到本人，instruction 不含词
    def test_human_nodes_are_bound_and_wordless(self):
        state, speak, vote_yaml = self.rendered()
        for yaml_text in (Path(speak["yaml_path"]).read_text(encoding="utf-8"), vote_yaml):
            for node_id, body in node_blocks(yaml_text).items():
                if "kind: human_input" not in body:
                    continue
                seat = uc.seat_of(state, int(node_id.split("_")[1]))
                self.assertIn(f"type: runtime_actor\n          actor: \"{seat['actor_id']}\"", body)
                self.assert_no_words(body, state, f"instruction of {node_id}")

    # T8：人类投票节点的上游只有 vote_start（Bot），没有其他人类节点
    def test_human_vote_has_no_human_upstream(self):
        state, _, vote_yaml = self.rendered()
        blocks = node_blocks(vote_yaml)
        for node_id, body in blocks.items():
            if "kind: human_input" not in body:
                continue
            parents = [nid for nid, b in blocks.items() if node_id in b]
            self.assertEqual(parents, ["vote_start"], f"{node_id} upstream: {parents}")

    # T10：词条目 visible_to 恰好是 [主持人, 本人]，不设 collect_from
    def test_word_entries_are_owner_only(self):
        self.deal()
        state = uc.load_state(SESSION)
        key = state["word_context_key"]
        by_name = {}
        for call in self.contexts:
            opts = dict(zip(call[2::2], call[3::2]))
            by_name[opts["--name"]] = opts
        for seat in (s for s in state["seats"] if s["kind"] == "human"):
            opts = by_name[uc.word_context_name(key, seat["seat"])]
            self.assertEqual(json.loads(opts["--visible-to"]), {"userIds": ["host-id", seat["actor_id"]]})
            self.assertNotIn("--collect-from", opts)

    # T11：把词写进公开参数，T1/T4/T5 的断言必须失败
    def test_injected_public_param_leak_is_caught(self):
        original = uc.public_panel_projection

        def leaky(state, kind, attempt, *a, **kw):
            payload = original(state, kind, attempt, *a, **kw)
            payload["leak"] = state["words"]["civilian"]
            return payload

        state, _, _ = self.rendered()
        with patch.object(uc, "public_panel_projection", side_effect=leaky):
            leaked = uc.public_panel_projection(state, "vote", 1)
        with self.assertRaises(AssertionError):
            self.assert_no_words(leaked, state, "injected vote panel")

    # T7：Bot 的 profile / workspace 不出现他人的词（含负向注入）
    def _workspace_leaks(self, root: Path, state: dict) -> list[str]:
        """Every file that carries a seat's word outside that seat's own workspace."""
        words = {seat["seat"]: seat["word"] for seat in state["seats"] if seat.get("word")}
        leaks = []
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            owner = next((part[len("seat"):] for part in path.parts
                          if part.startswith("seat") and part[4:].isdigit()), None)
            for seat, word in words.items():
                if word in text and str(seat) != owner:
                    leaks.append(f"{path.name}: seat{seat} word in seat{owner}")
        return leaks

    def test_bot_workspaces_never_carry_another_players_word(self):
        self.deal()
        state = uc.load_state(SESSION)
        bots = [s for s in state["seats"] if s["kind"] == "bot"]
        self.assertTrue(bots)
        # Distinct marker words per seat: a shared faction word would hide a cross-player leak.
        for index, seat in enumerate(state["seats"], start=1):
            seat["word"] = f"MARKER{index}WORD"
        root = Path(self.temp.name) / "bot-root"
        for seat in bots:
            workspace = root / "workspaces" / f"seat{seat['seat']}"
            workspace.mkdir(parents=True)
            (workspace / "AGENTS.md").write_text(
                f"你是 {seat['seat']} 号，你的词是【{seat['word']}】。", encoding="utf-8")
        self.assertEqual(self._workspace_leaks(root, state), [], "a bot workspace only carries its own word")
        # Negative injection: another player's word written into a bot workspace must be caught.
        leak = root / "workspaces" / f"seat{bots[0]['seat']}" / "MEMORY.md"
        other = next(s for s in state["seats"] if s["seat"] != bots[0]["seat"])
        leak.write_text(f"别人的词：{other['word']}", encoding="utf-8")
        self.assertTrue(self._workspace_leaks(root, state), "the injected leak must be detected")

    # T13：玩家 Bot 全部出局后，vote_start 由座位最靠前的已出局 Bot 担任
    def test_eliminated_bot_starts_vote(self):
        self.deal()
        uc.prepare_speak_run(SESSION, False)
        state = uc.load_state(SESSION)
        for seat in state["seats"]:
            if seat["kind"] == "bot":
                seat["alive"] = False
        yaml_text, _ = uc.render_vote_yaml(state)
        blocks = node_blocks(yaml_text)
        self.assertIn("vote_start", blocks)
        self.assertIn("kind: bot_task", blocks["vote_start"])


if __name__ == "__main__":
    unittest.main()
