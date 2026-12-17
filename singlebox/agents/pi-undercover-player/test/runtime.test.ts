import test from "node:test";
import assert from "node:assert/strict";
import { setTimeout as sleep } from "node:timers/promises";
import { Runtime } from "../src/runtime.ts";
import type { Play } from "../src/player.ts";

const session = "group:abcd1234";
function task(id = "a", extra: object = {}) {
  return { type: "req", method: "chat.send", id, params: {
    session_key: session, bcs_session_id: session,
    message: { content: [{ type: "text", text: "private text" }] }, ...extra,
  } };
}
function abort(key = session, id = "a") {
  return { type: "req", method: "chat.abort", id: "cancel", params: { session_key: key, run_id: id } };
}
function setup(play: Play) {
  const sent: Record<string, unknown>[] = [];
  const runtime = new Runtime(play, frame => sent.push(frame));
  return { runtime, sent, events: () => sent.filter(f => f.type === "event").map(f => f.payload) };
}

test("canonical session is mandatory, injection is silent and history reveals nothing", () => {
  const { runtime, sent } = setup(async () => assert.fail("no inference"));
  runtime.receive(task("a", { bcs_session_id: null }));
  runtime.receive(task("b", { session_key: "other" }));
  runtime.receive({ ...task(), method: "chat.inject" });
  runtime.receive({ ...task(), method: "chat.history" });
  assert.deepEqual(sent.map(x => x.ok), [false, false, true, true]);
  assert.deepEqual(sent[3].payload, { session_key: session, messages: [] });
});

test("ACK before inference completes, one execution per idempotency key", async () => {
  let count = 0;
  const { runtime, sent, events } = setup(async () => {
    count++;
    return { answer: "hello" };
  });
  const key = { idempotency_key: "same" };
  runtime.receive(task("a", key));
  runtime.receive(task("b", key));
  assert.deepEqual(sent.map(x => x.payload), [{ run_id: "same" }, { run_id: "same" }]);
  await sleep(0);
  runtime.receive(task("c", key));
  runtime.receive(task("d", { ...key, message: { content: "different" } }));
  assert.equal(sent.at(-1)?.ok, false);
  assert.equal(count, 1);
  const first = events()[0] as Record<string, unknown>;
  assert.equal(events().length, 1);
  assert.deepEqual(first, { state: "final", runId: "same", sessionId: session, seq: 1,
    ts: first.ts, stopReason: "complete", content: "hello" });
});

for (const failure of [false, true]) {
  test("abort suppresses late " + (failure ? "error" : "final"), async () => {
    const gate = Promise.withResolvers<void>();
    let cancelled = false;
    const { runtime, sent, events } = setup(async (_, __, signal) => {
      signal.addEventListener("abort", () => { cancelled = true; });
      await gate.promise;
      if (failure) throw Error("private failure");
      return { answer: "late" };
    });
    runtime.receive(task());
    runtime.receive(abort("other"));
    assert.equal(sent.at(-1)?.ok, false);
    assert.equal(cancelled, false);
    runtime.receive(abort());
    assert(cancelled);
    assert.deepEqual(sent.at(-1)?.payload, { aborted: true, aborted_run_ids: ["a"] });
    runtime.receive(abort());
    assert.deepEqual(sent.at(-1)?.payload, { aborted: true, aborted_run_ids: [] });
    gate.resolve();
    await sleep(0);
    assert.equal(events().length, 1);
    assert.equal((events()[0] as { state: string }).state, "aborted");
    assert.doesNotMatch(JSON.stringify(sent), /private|late/);
  });
}

test("timeout releases an unresponsive task, close suppresses all remaining results", async () => {
  const { runtime, events } = setup(async () => {
    await sleep(30);
    return { answer: "late" };
  });
  runtime.receive(task("a", { timeout_ms: 1 }));
  runtime.receive(task("b"));
  await sleep(10);
  runtime.close();
  await sleep(35);
  assert.equal(events().length, 1);
  assert.equal((events()[0] as { errorCode: string }).errorCode, "TIMEOUT");
});

test("private seats stay with the full session and errors never echo input", async () => {
  const seen: (number | undefined)[] = [];
  const { runtime, sent } = setup(async (_, previous) => {
    seen.push(previous?.number);
    if (previous) throw Error(previous.word);
    return { answer: "hello", seat: { number: 2, word: "private" } };
  });
  runtime.receive(task());
  await sleep(0);
  const b = "group:abcd1235";
  runtime.receive(task("b", { session_key: b, bcs_session_id: b }));
  runtime.receive(task("c"));
  await sleep(0);
  assert.deepEqual(seen, [undefined, undefined, 2]);
  assert.doesNotMatch(JSON.stringify(sent), /private/);
});
