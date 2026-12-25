"""Run the real Java process against loopback BCN and model doubles, using the upstream referee."""

import asyncio
import json
import os
import runpy
import tempfile
from pathlib import Path

import yaml
from aiohttp import web

ROOT = Path(__file__).resolve().parents[1]
REFEREE = ROOT.parent / "6bots_undercover_game_profile/referee/skills/undercover-game-referee/scripts/undercover.py"


def game():
    seats = [
        dict(seat=i, display=f"玩家{i}", binding=f"seat{i}", kind="human" if i == 1 else "bot",
             bot_uuid=None if i == 1 else f"bot-{i}", alive=True,
             role="undercover" if i == 3 else "civilian", word="阳伞" if i == 3 else "雨伞")
        for i in range(1, 4)
    ]
    return dict(session_id="g:a", group_id="g", human_actor_id="human-1", referee_uuid="referee",
                config={"max_rounds": 6}, phase="SPEAK", round=1, seats=seats,
                words={"civilian": "雨伞", "undercover": "阳伞"},
                rounds=[dict(round=1, order=[1, 2, 3], speeches={}, votes={}, counts={}, renders={})])


async def exercise(ws, model_started, release_model):
    referee = runpy.run_path(str(REFEREE))
    state = game()

    async def dispatch(run_id, node):
        render = referee["render_speak_yaml" if node.startswith("speak") else "render_vote_yaml"]
        nodes = yaml.safe_load(render(state)[0])["runtime"]["state_machine"]["nodes"]
        rules = nodes[node]["instruction"]
        prompt = (f"[State Machine Task]\nnode_id: {node}\ndisplay_name: 玩家\n\n"
                  '[Input]\n{"alive":["1号 玩家1","2号 玩家2","3号 玩家3"]}\n\n'
                  f"[Upstream Outputs]\n(none)\n\n\n[Instruction]\n{rules}")
        await ws.send_json(dict(type="req", id=run_id, method="chat.send", params=dict(
            session_key="g:a", bcs_session_id="g:a", message=dict(content=[dict(type="text", text=prompt)]))))
        ack = await ws.receive_json(timeout=5)
        assert ack["ok"] and ack["payload"]["run_id"] == run_id, ack

    async def turn(run_id, node):
        await dispatch(run_id, node)
        event = await ws.receive_json(timeout=10)
        result = event["payload"]
        assert result["state"] == "final" and result["sessionId"] == "g:a", event
        assert result["runId"] == run_id and event["seq"] == result["seq"] == 1
        return result["content"]

    clue = await turn("s1", "speak_2")
    assert referee["check_text"](state, 2, clue, 25) == (clue, None)
    assert await turn("ready", "vote_start") == "投票开始，请大家投出一票，等待主持人公布结果。"
    assert referee["parse_vote"](state, 2, await turn("v1", "vote_2")) == (3, None)
    state["rounds"][0]["pk"] = dict(order=[1, 3], speeches={}, votes={}, renders={})
    assert referee["parse_vote"](state, 2, await turn("v2", "vote_2")) == (1, None)
    await dispatch("cancelled", "vote_2")
    await asyncio.wait_for(model_started.wait(), 5)
    await ws.send_json(dict(type="req", id="stop", method="chat.abort",
                            params=dict(session_key="g:a", run_id="cancelled")))
    aborted = (await ws.receive_json(timeout=5))["payload"]
    assert aborted["state"] == "aborted" and aborted["runId"] == "cancelled"
    assert (await ws.receive_json(timeout=5))["payload"]["aborted_run_ids"] == ["cancelled"]
    release_model.set()
    assert referee["parse_vote"](state, 2, await turn("v3", "vote_2")) == (3, None)


async def main():
    done = asyncio.get_running_loop().create_future()
    onboarded = asyncio.Event()
    model_started, release_model = asyncio.Event(), asyncio.Event()
    answers = iter(["雨伞", "天气变化时会带着。", {"target": 3},
                    {"target": 0}, {"target": 1}, "hold", {"target": 3}])

    async def connect(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        try:
            frame = await ws.receive_json(timeout=5)
            assert frame["method"] == "bot.connect" and frame["params"]["protocol_version"] == 3
            await ws.send_json(dict(type="res", id=frame["id"], ok=True, payload=dict(
                token="offline-session", bot_uuid="test-seat", protocol_version=3,
                capabilities=dict(unified_run_events=True, canonical_session_id=True))))
            await asyncio.wait_for(onboarded.wait(), 5)
            await exercise(ws, model_started, release_model)
            assert next(answers, None) is None
            done.set_result(True)
        except Exception as error:
            done.set_exception(error)
        await ws.close()
        return ws

    async def onboard(request):
        assert request.headers["Authorization"] == "Bearer offline-session"
        assert (await request.json())["name"] == "LangChain4j玩家"
        onboarded.set()
        return web.json_response({"onboarded": True})

    async def model(request):
        assert (await request.json())["model"] == "fixture"
        answer = next(answers)
        if answer == "hold":
            model_started.set()
            await asyncio.wait_for(release_model.wait(), 8)
            answer = {"target": 1}
        message = dict(role="assistant", content=answer if isinstance(answer, str) else json.dumps(answer))
        return web.json_response(dict(id="test", object="chat.completion", created=1, model="fixture",
                                      choices=[dict(index=0, message=message, finish_reason="stop")]))

    app = web.Application()
    app.router.add_get("/ws/bot", connect)
    app.router.add_post("/bots/onboard", onboard)
    app.router.add_post("/v1/chat/completions", model)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    url = f"http://127.0.0.1:{runner.addresses[0][1]}"
    env = dict(os.environ, PLAYER_BCS_API_URL=url, PLAYER_MODEL_BASE_URL=url + "/v1",
               PLAYER_API_KEY="offline", PLAYER_MODEL="fixture")
    cp = str(ROOT / "target/classes") + os.pathsep + (ROOT / "target/classpath.txt").read_text().strip()
    try:
        with tempfile.TemporaryDirectory() as work:
            proc = await asyncio.create_subprocess_exec(
                "java", "-cp", cp, "io.avernet.undercover.Main", cwd=work, env=env)
            try:
                await asyncio.wait_for(done, timeout=25)
            finally:
                if proc.returncode is None:
                    proc.terminate()
                await proc.wait()
    finally:
        await runner.cleanup()
    print("PASS: BCN V3 handshake, onboarding, clue retry, ready, ballot, PK retry, abort and next vote")


if __name__ == "__main__":
    asyncio.run(main())
