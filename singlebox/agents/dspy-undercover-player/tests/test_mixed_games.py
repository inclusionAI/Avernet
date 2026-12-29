"""No BCS server or model needed. Only the stock human prompts are rendered for real."""

import json
import sys
from urllib.parse import unquote

import httpx
import pytest
import yaml

from scripts import mixed_games as mixed
from scripts.replay import load_referee, sample_state

GROUP = "bcs_grp_test"


def finished(sid):
    state = sample_state(False)
    for seat in state["seats"]:
        seat["bot_name"] = mixed.PLAYER if seat["seat"] == 2 else seat["display"]
    state.update(
        session_id=sid, phase="FINISHED", revealed_at="done", result={"winner": "civilian"}
    )
    rnd = state["rounds"][0]
    rnd.update(
        tallied=True,
        renders={"speak": 1, "vote": 1},
        votes={"2": {"raw": "我投4号", "target": 4, "note": None, "violation": None}},
        speeches={"2": {"raw": "带进包里", "display": "带进包里", "violation": None}},
    )
    return state


@pytest.mark.parametrize(
    ("node_id", "pk"), [("speak_1", False), ("vote_1", False), ("vote_1", True)]
)
def test_human_driver_uses_original_private_ui_task(node_id, pk):
    referee = load_referee()
    state = sample_state(pk)
    render = referee.render_speak_yaml if node_id == "speak_1" else referee.render_vote_yaml
    text, _ = render(state)
    node = yaml.safe_load(text)["runtime"]["state_machine"]["nodes"][node_id]
    reply = mixed.human_response({"node_id": node_id, "instruction": node["instruction"]})
    if node_id.startswith("speak"):
        assert referee.check_text(state, 1, reply, 25) == (reply, None)
    else:
        target, note = referee.parse_vote(state, 1, reply)
        assert note is None and target in {2, 3, 4, 5, 6}
        if pk:
            assert target in state["rounds"][0]["pk"]["order"]


def test_referee_counts_non_speaker_pk_vote_and_masks_private_content(tmp_path):
    state = finished(f"{GROUP}:first")
    rnd = state["rounds"][0]
    rnd["speeches"]["2"].update(
        raw="折叠伞" * 10, display="＊＊＊" * 10, violation="说出了自己的词"
    )
    rnd["votes"]["2"].update(raw="我弃权", target=None, note="弃权")
    rnd["pk"] = {
        "order": [3, 4],
        "tallied": True,
        "speeches": {},
        "renders": {"speak": 2, "vote": 1},
        "votes": {"2": {"raw": "我弃权", "target": None, "note": "PK 禁止弃权", "violation": None}},
    }
    path = tmp_path / "result.json"
    path.write_text(json.dumps(state), encoding="utf-8")
    result = mixed.summarize(path, mixed.PLAYER)
    totals = result["counts"]
    assert totals["speeches"] == totals["over_length"] == totals["speech_violations"] == 1
    assert totals["leaks"] == 1 and totals["pk_speeches"] == 0
    assert totals["ballots"] == 2 and totals["pk_ballots"] == 1
    assert totals["invalid_ballots"] == totals["abstentions"] == totals["stage_restarts"] == 1
    assert totals["valid_targets"] == 0
    for private in ["折叠伞", "遮阳帽", "我弃权", "bot-2", "PK 禁止弃权", mixed.PLAYER]:
        assert private not in json.dumps(result, ensure_ascii=False)
    with pytest.raises(mixed.TableError, match="Duplicate"):
        mixed.report([result, result], "test")
    with pytest.raises(mixed.TableError, match="Wrong session"):
        mixed.summarize(path, mixed.PLAYER, expected_session=f"{GROUP}:second")
    with pytest.raises(mixed.TableError, match="identity"):
        mixed.summarize(path, mixed.PLAYER, expected_bot="someone-else")
    del state["revealed_at"]
    path.write_text(json.dumps(state), encoding="utf-8")
    with pytest.raises(mixed.TableError, match="reveal"):
        mixed.summarize(path, mixed.PLAYER)


@pytest.mark.parametrize("dry_run", [True, False])
def test_cli_three_independent_sessions_or_read_only_check(monkeypatch, tmp_path, dry_run):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BCS_URL", "http://127.0.0.1:21000")
    monkeypatch.setenv("DSPY_BOT_NAME", mixed.PLAYER)
    monkeypatch.setattr(mixed.time, "sleep", lambda _: None)
    monkeypatch.setattr(
        sys,
        "argv",
        ["mixed_games.py", "--group", GROUP, "--state-dir", str(tmp_path / "game")]
        + (["--dry-run"] if dry_run else []),
    )
    stock = json.loads((mixed.PROFILE / "bots.json").read_text(encoding="utf-8"))["bots"]
    bots = [
        {
            "bot_uuid": b["name"] if i % 2 == 0 else f"stock-{i}",
            "bot_name": b["name"],
            "actor_kind": "bot",
            "role": "worker" if i else "manager",
        }
        for i, b in enumerate(stock[:5])
    ]
    bots.append(
        {"bot_uuid": "bot-2", "bot_name": mixed.PLAYER, "actor_kind": "bot", "role": "worker"}
    )
    actor = "human_local"
    sessions, starts, replies = [], [], []
    polls = 0

    def handler(req):
        nonlocal polls
        if dry_run:
            assert req.method == "GET"
        path = req.url.path
        if path == "/auth/user":
            return {"user_id": "local"}
        if path == f"/groups/{GROUP}":
            return {
                "id": GROUP,
                "status": "active",
                "group_strategy": "manager_worker",
                "participants": bots,
            }
        if path.startswith("/bots/"):
            return {
                "bot_uuid": unquote(path.removeprefix("/bots/")),
                "dynamic_status": {"status": "active"},
            }
        if path == f"/groups/{GROUP}/sessions":
            assert (
                req.method == "POST"
                and json.loads(req.content)["message_view_scope"] == "participant"
            )
            sessions.append(f"{GROUP}:{len(sessions) + 1}")
            polls = 0
            return {"session_id": sessions[-1]}
        sid = sessions[-1]
        if path == f"/sessions/{sid}/members/{actor}":
            assert req.method == "PATCH"
            return {
                "participants": [
                    {"bot_uuid": actor, "actor_kind": "human", **json.loads(req.content)}
                ]
            }
        if path == f"/sessions/{sid}/chat":
            assert json.loads(req.content) == {"message": "开始"}
            starts.append(sid)
            return {"delivered": True}
        if path == f"/sessions/{sid}":
            polls += 1
            if polls == 3:
                folder = tmp_path / "game"
                folder.mkdir(exist_ok=True)
                (folder / (sid.replace(":", "_") + ".json")).write_text(
                    json.dumps(finished(sid)), encoding="utf-8"
                )
                return {"session_id": sid, "status": "completed"}
            return {"session_id": sid, "status": "running"}
        if path == f"/sessions/{sid}/messages":
            meta = {
                "state_machine": {
                    "event": "human_input_prompt",
                    "run_id": "sm-abc",
                    "node_id": "vote_1",
                    "assignee_actor_ids": [actor],
                }
            }
            return [{"sender": "bcs_state_machine", "metadata": meta}] * 2
        if path == "/state-machine-runs/sm-abc/pending-human-nodes":
            return [
                {
                    "node_id": "vote_1",
                    "instruction": "可以投的人：2号、4号，不能投自己。\n"
                    '[UNDERCOVER_UI_CONTEXT_V1]\n{"action":"vote","seatNumber":1}\n'
                    "[/UNDERCOVER_UI_CONTEXT_V1]",
                }
            ]
        if path == "/state-machine-runs/sm-abc/nodes/vote_1/respond":
            assert json.loads(req.content) == {"content": "我投2号"}
            replies.append(sid)
            return {}
        pytest.fail(f"Unexpected endpoint: {path}")

    client = httpx.Client
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=handler(req)))
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: client(transport=transport, **kwargs))
    mixed.main()
    if dry_run:
        assert not sessions and not (tmp_path / ".state").exists()
    else:
        assert sessions == starts == replies and len(sessions) == 3
        (path,) = (tmp_path / ".state").glob("mixed-*/summary.json")
        summary = json.loads(path.read_text(encoding="utf-8"))
        assert [g["session"] for g in summary["games"]] == sessions
        assert summary["totals"]["valid_targets"] == 3


@pytest.mark.parametrize(
    "bad_id", ["", ".", "..", "../admin", "a/b", "a\\b", "a?b", "a#b", "a%2fb", "a b"]
)
def test_preflight_rejects_unsafe_bot_identifiers(bad_id):
    stock = json.loads((mixed.PROFILE / "bots.json").read_text(encoding="utf-8"))["bots"]
    bots = [
        {
            "bot_uuid": bad_id if i == 0 else b["name"],
            "bot_name": b["name"],
            "actor_kind": "bot",
            "role": "worker" if i else "manager",
        }
        for i, b in enumerate(stock[:5])
    ]
    bots.append(
        {"bot_uuid": "bot-2", "bot_name": mixed.PLAYER, "actor_kind": "bot", "role": "worker"}
    )

    def handler(req):
        if req.url.path == "/auth/user":
            return httpx.Response(200, json={"user_id": "001"})
        if req.url.path == f"/groups/{GROUP}":
            return httpx.Response(
                200,
                json={
                    "id": GROUP,
                    "status": "active",
                    "group_strategy": "manager_worker",
                    "participants": bots,
                },
            )
        pytest.fail(f"Unexpected endpoint: {req.url.path}")

    with httpx.Client(
        base_url="http://127.0.0.1:21000", transport=httpx.MockTransport(handler)
    ) as client:
        with pytest.raises(mixed.TableError, match="Invalid bot identifier"):
            mixed.preflight(client, GROUP, mixed.PLAYER)


def test_reject_nonlocal_bcs_before_any_requests(monkeypatch):
    monkeypatch.setenv("BCS_URL", "http://other.invalid")
    monkeypatch.setattr(sys, "argv", ["mixed_games.py", "--group", GROUP])
    with pytest.raises(mixed.TableError, match="local HTTP"):
        mixed.main()


def test_offline_summary_requires_no_bcs_or_live_account(tmp_path, monkeypatch, capsys):
    files = []
    for index in range(3):
        path = tmp_path / f"state{index}.json"
        path.write_text(json.dumps(finished(f"{GROUP}:{index}")), encoding="utf-8")
        files.append(str(path))
    monkeypatch.setattr(sys, "argv", ["mixed_games.py", "--summarize", *files])
    monkeypatch.setenv("DSPY_BOT_NAME", mixed.PLAYER)
    monkeypatch.setenv("BCS_URL", "unused")
    mixed.main()
    data = json.loads(capsys.readouterr().out)
    assert data["source"] == "referee-files-only"
    assert len(data["games"]) == data["totals"]["ballots"] == 3
