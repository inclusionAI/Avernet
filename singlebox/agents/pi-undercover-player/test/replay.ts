// Play back recorded model outputs through the production Pi session and BCN adapter.
// stdin/stdout carry one task/answer per line. No provider credentials are needed.
import assert from "node:assert/strict";
import { once } from "node:events";
import { createServer } from "node:http";
import { createInterface } from "node:readline";
import { createPi } from "../src/pi.ts";
import { player } from "../src/player.ts";
import { Runtime, type Table } from "../src/runtime.ts";

let replies: string[] = [];
const api = createServer(async (req, res) => {
  let body = "";
  for await (const chunk of req) body += chunk;
  assert.equal(req.url, "/v1/chat/completions");
  assert.equal(JSON.parse(body).tools?.length ?? 0, 0);
  const content = replies.shift();
  assert.notEqual(content, undefined, "Unexpected model request during replay");
  res.writeHead(200, { "Content-Type": "text/event-stream" });
  const chunk = { id: "fixture", model: "replay", object: "chat.completion.chunk", created: 1,
    choices: [{ index: 0, delta: { role: "assistant", content }, finish_reason: "stop" }] };
  res.end("data: " + JSON.stringify(chunk) + "\n\ndata: [DONE]\n\n");
});
api.listen(0, "127.0.0.1");
await once(api, "listening");
const address = api.address();
assert(address && typeof address === "object");
const pi = await createPi("undercover-local", "replay", crypto.randomUUID(), "http://127.0.0.1:" + address.port + "/v1");
const tables = new Map<string, Table>();
try {
  for await (const line of createInterface({ input: process.stdin })) {
    const { session, content, responses } = JSON.parse(line);
    replies = responses;
    const id = crypto.randomUUID();
    const result = Promise.withResolvers<string>();
    let acknowledged = false;
    const runtime = new Runtime(player(pi.decide), frame => {
      const p = frame.payload as Record<string, unknown>;
      if (frame.type === "res") {
        assert.equal(frame.id, id);
        assert.equal(p.run_id, id);
        acknowledged = true;
        return;
      }
      assert(acknowledged);
      assert.equal(p.sessionId, session);
      assert.equal(p.runId, id);
      assert.equal(p.state, "final", String(p.errorCode));
      result.resolve(String(p.content));
    }, tables);
    runtime.receive({ type: "req", id, method: "chat.send", params: {
      session_key: session, bcs_session_id: session, message: { content }, timeout_ms: 10000,
    } });
    const answer = await result.promise;
    assert.equal(replies.length, 0);
    console.log(JSON.stringify(answer));
    runtime.close();
  }
} finally {
  await pi.close();
  api.close();
}
