import assert from "node:assert/strict";
import { once } from "node:events";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { createServer, type Server } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { WebSocketServer } from "ws";
import { connect } from "../src/connection.ts";
import { createPi } from "../src/pi.ts";
import { player } from "../src/player.ts";

async function listen(server: Server) {
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const address = server.address();
  assert(address && typeof address === "object");
  return "http://127.0.0.1:" + address.port;
}

test("real Pi session to loopback SSE plus BCN V3 onboarding, delivery and token reuse",
  { timeout: 20000 }, async t => {
    const dir = await mkdtemp(join(tmpdir(), "pi-table-test-"));
    const calls: string[] = [];
    const token = "test-token";
    const api = createServer(async (req, res) => {
      let body = "";
      for await (const chunk of req) body += chunk;
      if (req.url === "/bots/onboard") {
        assert.equal(req.headers.authorization, "Bearer " + token);
        res.end(JSON.stringify({ onboarded: true }));
        return;
      }
      assert.equal(req.url, "/v1/chat/completions");
      calls.push(body);
      assert.equal(JSON.parse(body).tools?.length ?? 0, 0);
      res.writeHead(200, { "Content-Type": "text/event-stream" });
      const chunk = { id: "local", model: "fixture", object: "chat.completion.chunk",
        created: 1, choices: [{ index: 0, delta: { role: "assistant", content: "放在桌角。" }, finish_reason: "stop" }] };
      res.end("data: " + JSON.stringify(chunk) + "\n\ndata: [DONE]\n\n");
    });
    const ws = new WebSocketServer({ server: api, path: "/ws/bot" });
    const origin = await listen(api);
    const stop = new AbortController();
    t.after(async () => {
      stop.abort();
      for (const socket of ws.clients) socket.terminate();
      ws.close();
      api.closeAllConnections();
      api.close();
      await rm(dir, { recursive: true, force: true });
    });
    const pi = await createPi("undercover-local", "fixture", crypto.randomUUID(), origin + "/v1");
    t.after(pi.close);
    const options = { origin, state: join(dir, "identity.json"), name: "test" };
    let connections = 0;
    const answers: string[] = [];
    ws.on("connection", socket => {
      connections++;
      const key = "g:" + String(connections).padStart(8, "0");
      socket.on("message", data => {
        const frame = JSON.parse(data.toString());
        if (frame.method === "bot.connect") {
          assert.equal(frame.params.token, connections === 1 ? undefined : token);
          assert.equal(frame.params.protocol_version, 3);
          socket.send(JSON.stringify({ type: "res", id: frame.id, ok: true, payload: {
            protocol_version: 3, bot_uuid: "bot", token,
            capabilities: { unified_run_events: true, canonical_session_id: true },
          } }));
        } else if (frame.type === "res") {
          assert.equal(frame.payload.run_id, key);
        } else if (frame.type === "event") {
          assert.equal(frame.payload.sessionId, key);
          assert.equal(frame.payload.state, "final");
          answers.push(frame.payload.content);
          if (connections === 1) socket.close();
          else stop.abort();
        }
      });
    });
    // Deliver immediately after the player has entered the ready state.
    function onReady() {
      const key = "g:" + String(connections).padStart(8, "0");
      const word = connections === 1 ? "积木" : "蜡烛";
      const content = "[State Machine Task]\nnode_id: speak_2\n\n[Input]\n{}\n\n[Upstream Outputs]\n(none)\n\n" +
        "[Instruction]\n你是 2 号，你的词是【" + word + "】。第 1 轮发言。\n不超过 25 字。";
      for (const socket of ws.clients) socket.send(JSON.stringify({
        type: "req", method: "chat.send", id: key,
        params: { session_key: key, bcs_session_id: key, message: { content } },
      }));
    }
    await connect({ ...options, onReady }, player(pi.decide), stop.signal);
    assert.deepEqual(answers, ["放在桌角。", "放在桌角。"]);
    assert.equal(calls.length, 2);
    assert.match(calls[0], /积木/);
    assert.doesNotMatch(calls[1], /积木/);
  });

test("Pi configured provider resolves its own credentials and aborts a live request",
  { timeout: 15000 }, async t => {
    const dir = await mkdtemp(join(tmpdir(), "pi-provider-"));
    const previous = process.env.PI_CODING_AGENT_DIR;
    const key = crypto.randomUUID();
    const api = createServer();
    t.after(async () => {
      if (previous === undefined) delete process.env.PI_CODING_AGENT_DIR;
      else process.env.PI_CODING_AGENT_DIR = previous;
      delete process.env.PI_UNDERCOVER_FIXTURE_KEY;
      api.closeAllConnections();
      api.close();
      await rm(dir, { recursive: true, force: true });
    });
    const origin = await listen(api);
    process.env.PI_CODING_AGENT_DIR = dir;
    process.env.PI_UNDERCOVER_FIXTURE_KEY = key;
    await writeFile(join(dir, "models.json"), JSON.stringify({ providers: {
      fixture: { api: "openai-completions", baseUrl: origin + "/v1",
        apiKey: "$PI_UNDERCOVER_FIXTURE_KEY", models: [{ id: "test/model" }] },
    } }));
    const pi = await createPi("fixture", "test/model");
    t.after(pi.close);
    const controller = new AbortController();
    const request = once(api, "request");
    const result = assert.rejects(pi.decide("开始", controller.signal));
    const [req, res] = await request;
    assert.equal(req.headers.authorization, "Bearer " + key);
    const closed = once(res, "close");
    controller.abort();
    await Promise.all([result, closed]);
  });
