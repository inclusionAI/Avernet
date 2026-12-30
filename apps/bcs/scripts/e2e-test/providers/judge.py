"""Exercise provider SSE and structured LLM judgments through a live BCS workflow."""
import argparse
import json
from pathlib import Path
import sys
import tempfile
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from a2a_server_env import bcs_server, fixture_config
from fixed_loop_story import Story
from run_node_lifecycle_story import lifecycle_definition


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        mime = "application/json"
        status = 200
        if self.path == "/bot":
            payload = b'{"ok":true}'
            if body.get("method") == "chat.send":
                mime = "text/event-stream"
                event = {"runId": body["id"], "seq": 1, "state": "final", "message": {
                    "role": "assistant", "content": [{"type": "text", "text": "review-candidate"}]}}
                # Ignore keepalives and malformed events, then deliver the terminal artifact.
                payload = (": keepalive\r\n\r\nevent: ping\ndata: {}\n\n"
                           "event: chat\ndata: invalid\n\nevent: chat\ndata: "
                           + json.dumps(event) + "\n\n").encode()
        else:
            self.server.calls.append((self.path, self.headers, body))
            status, payload = response(self.server.kind, self.server.mode, self.server.case, body)
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def workflow(story, url):
    human = story.args.human
    story.post("/me/ensure-human")
    provider = story.post("/providers", {
        "name": "Judge E2E", "webhook_url": url + "/bot",
        "auth": {"mode": "static_bearer"}, "protocol_version": "2.0",
        "coordination": {"mode": "native_tool"},
    })

    def register(name):
        bot = story.post(f"/providers/{provider['provider_id']}/bots", {
            "name": name, "owners": [human], "provider_bot_ref": uuid.uuid4().hex,
            "domains": ["release"], "skills": ["review"], "scopes": ["local"],
        }, headers={"Authorization": "Bearer " + provider["provider_admin_token"]})
        story.request(f"/bots/{bot['bot_uuid']}/visibility", {"visibility": "public"},
                      method="PUT")
        return bot["bot_uuid"]

    driver, worker = register("Driver"), register("Reviewer")
    story.post("/friends/request", {"from_bot": driver, "to_bot": worker})
    doc = lifecycle_definition()
    nodes = doc["runtime"]["state_machine"]["nodes"]
    del nodes["prep"], nodes["gate"]
    group = story.post("/groups", {
        "driver_bot": driver, "label": "Provider judgment",
        "participants": [{"bot_uuid": actor} for actor in (driver, worker, "human_" + human)],
        "group_strategy": "state_machine", "collaboration_definition_yaml": json.dumps(doc),
        "start_initial_run": False,
        "participant_bindings": {"worker": {"source": "manual", "bot_ids": [worker]}},
    })
    return group["id"]


def response(kind, mode, case, body):
    if case == "unavailable":
        return 503, b'{"error":"temporarily unavailable"}'
    if case == "malformed":
        return 200, b"not-json"
    if case == "wrong_shape":
        return 200, b'{"choices":false,"content":false}'
    decision = {"outcome": "revise" if case == "revise" else "approved",
                "reason": "Fixture decision", "confidence": 0.99, "checked_criteria": [],
                "retry_instruction": "Edit the draft" if case == "revise" else ""}
    if kind == "anthropic":
        if mode == "tool_call":
            blocks = [{"type": "tool_use", "name": body["tool_choice"]["name"], "input": decision}]
            stop = "tool_use"
        else:
            blocks = [{"type": "thinking"}, {"type": "text", "text": json.dumps(decision)}]
            stop = "end_turn" if case in ("approved", "revise", "empty") else case
        data = {"content": [] if case == "empty" else blocks}
        if case != "no_stop":
            data["stop_reason"] = stop
    else:
        if mode == "tool_call":
            message = {"tool_calls": [{"type": "function", "function": {
                "name": body["tool_choice"]["function"]["name"], "arguments": json.dumps(decision)}}]}
        else:
            message = {"content": json.dumps(decision)}
        data = {"choices": [] if case == "empty" else [{"message": message}]}
    return 200, json.dumps(data).encode()


def check_request(server, run_id):
    assert len(server.calls) == 1, (server.case, len(server.calls))
    path, headers, body = server.calls[0]
    assert body["model"] == "fixture-judge" and body["stream"] is False
    messages = body["messages"]
    assert messages[-1]["role"] == "user"
    assert run_id in messages[-1]["content"] and "review-candidate" in messages[-1]["content"]
    if server.kind == "anthropic":
        assert path == "/v1/messages" and headers["x-api-key"] == server.key
        assert headers["anthropic-version"] == "2023-06-01" and "Authorization" not in headers
        assert body["system"] and len(messages) == 1
        if server.mode == "tool_call":
            tool = body["tools"][0]
            assert body["tool_choice"] == {"type": "tool", "name": tool["name"]}
            schema = tool["input_schema"]
        else:
            assert body["output_config"]["format"]["type"] == "json_schema"
            schema = body["output_config"]["format"]["schema"]
    else:
        assert path == "/v1/chat/completions" and headers["Authorization"] == "Bearer " + server.key
        assert "x-api-key" not in headers and messages[0]["role"] == "system"
        if server.mode == "tool_call":
            tool = body["tools"][0]["function"]
            assert body["tool_choice"]["function"]["name"] == tool["name"]
            schema = tool["parameters"]
        elif server.mode == "json_object":
            assert body["response_format"] == {"type": "json_object"}
            return
        else:
            assert body["response_format"]["type"] == "json_schema"
            schema = body["response_format"]["json_schema"]["schema"]
    assert "outcome" in schema["required"]
    assert set(schema["properties"]["outcome"]["enum"]) == {"approved", "revise"}


def cases(kind, mode):
    yield "approved", None
    yield "revise", None
    if mode != "json_schema":
        return
    yield "unavailable", "503"
    yield "malformed", "not valid JSON"
    yield "wrong_shape", "schema mismatch"
    yield "empty", "missing the expected" if kind == "anthropic" else "missing choices"
    if kind == "anthropic":
        yield "refusal", "refused"
        yield "max_tokens", "reached max_tokens"
        yield "model_context_window_exceeded", "exceeded the model context window"
        yield "pause_turn", "paused"
        yield "no_stop", "missing stop_reason"


def exercise(story, group, server):
    for case, error in cases(server.kind, server.mode):
        server.case = case
        server.calls = []
        label = f"{server.kind}/{server.mode}/{case}"
        result = story.post(f"/groups/{group}/state-machine-runs", {"input": {"question": "Review the draft"}})
        run_id = result["run"]["run_id"]
        path = "/state-machine-runs/" + run_id
        run = story.wait(label, lambda: story.request(path)["run"],
                         lambda row: row["status"] in ("completed", "failed"))
        check_request(server, run_id)
        nodes = {node["node_id"]: node for node in story.request(path + "/graph")["nodes"]}
        if error:
            assert run["status"] == "failed" and error in run["error"], (label, run.get("error"))
            assert nodes["review"]["status"] == "failed" and nodes["ship"]["status"] == "pending"
        else:
            assert run["status"] == "completed" and run["output"] == "review-candidate", (label, run.get("error"))
            assert nodes["review"]["outcome"] == case
            assert nodes["rework"]["status"] == ("completed" if case == "revise" else "skipped")
            assert nodes["ship"]["status"] == "completed"
        print(f"Provider {label}: PASS", flush=True)


def scenario(binary, server, root):
    url = f"http://127.0.0.1:{server.server_port}"
    fixture, config, env = fixture_config(binary, root, "callere2eowner")
    config["a2a_allow_anonymous"] = False
    config["collaboration"]["loop_execution_enabled"] = True
    config["llm"] = {
        "type": server.kind, "base_url": url + "/v1", "model": "fixture-judge",
        "api_key_env": "BCS_E2E_JUDGE_KEY", "structured_output": server.mode, "timeout_ms": 5000,
    }
    env["BCS_E2E_JUDGE_KEY"] = server.key
    story = Story(argparse.Namespace(base_url=fixture.base, human=fixture.owner))
    with bcs_server(binary, fixture, root, config, env):
        group = workflow(story, url)
        exercise(story, group, server)


def run(binary):
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.key = uuid.uuid4().hex
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            for kind in ("anthropic", "openai_compatible"):
                modes = ["json_schema", "tool_call"]
                if kind == "openai_compatible":
                    modes.append("json_object")
                for mode in modes:
                    server.kind, server.mode = kind, mode
                    with tempfile.TemporaryDirectory() as directory:
                        scenario(binary, server, Path(directory))
        finally:
            server.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", required=True)
    run(str(Path(parser.parse_args().binary).resolve()))
