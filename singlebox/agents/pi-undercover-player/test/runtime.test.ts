import test from "node:test";
import assert from "node:assert/strict";
import { setTimeout as sleep } from "node:timers/promises";
import { Runtime, type Table } from "../src/runtime.ts";
import { player, type Play } from "../src/player.ts";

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

function turn(id: string, round: number, vote: boolean, pk = false, word = "雨伞") {
  const stage = "第 " + round + " 轮" + (pk ? "PK " : "");
  const rule = vote
    ? stage + "投票。不超过 10 字。\n你是 2 号，词是【" + word + "】。\n可以投：1号、3号；不能投自己。"
    : "你是 2 号，你的词是【" + word + "】。" + stage + "发言。不超过 25 字。";
  const node = vote ? "vote_2" : "speak_2";
  const content = "[State Machine Task]\nnode_id: " + node + "\n\n[Input]\n" + JSON.stringify({ round }) +
    "\n\n[Upstream Outputs]\n(none)\n\n[Instruction]\n" + rule;
  return task(id, { message: { content } });
}

test("newer stages cancel in-flight inference and reject old tasks with fresh IDs", async () => {
  const gate = Promise.withResolvers<string>();
  const calls: AbortSignal[] = [];
  const { runtime, events } = setup(player(async (_, signal) => {
    calls.push(signal);
    return calls.length === 1 ? gate.promise : "我投3号";
  }));
  runtime.receive(turn("s", 1, false));
  runtime.receive(turn("v", 1, true));
  assert(calls[0].aborted);
  gate.resolve("这句来迟了");
  await sleep(0);
  runtime.receive(turn("late", 1, false));
  await sleep(0);
  assert.equal(calls.length, 2);
  assert.deepEqual(events().map(e => {
    const p = e as Record<string, unknown>;
    return [p.runId, p.errorCode ?? p.state];
  }), [["s", "aborted"], ["v", "final"], ["late", "STALE_TASK"]]);
});

test("progress survives reconnect, allows same-stage retries and distinguishes PK from regular play", async () => {
  const tables = new Map<string, Table>();
  const results: unknown[] = [];
  const play = player(async prompt => prompt.includes("可以投") ? "我投1号" : "门口常备");
  const open = () => new Runtime(play, frame => {
    if (frame.type === "event") {
      const p = frame.payload as Record<string, unknown>;
      results.push(p.errorCode ?? p.content);
    }
  }, tables);
  const first = open();
  first.receive(turn("v", 1, true));
  await sleep(0);
  first.close();
  const second = open();
  for (const request of [
    turn("repeat", 1, true), turn("pk", 1, false, true), turn("old", 1, true),
    turn("pk-vote", 1, true, true), turn("bad", 3, false, false, "铅笔"),
    turn("new", 2, false), turn("old-pk", 1, true, true),
  ]) {
    second.receive(request);
    await sleep(0);
  }
  assert.deepEqual(results, ["我投1号", "我投1号", "门口常备", "STALE_TASK",
    "我投1号", "PLAYER_ERROR", "门口常备", "STALE_TASK"]);
});

test("session.delete erases only the named seat, receipts and pending work", async () => {
  const gate = Promise.withResolvers<void>();
  const pending: AbortSignal[] = [];
  const { runtime, sent, events } = setup(async (text, previous, signal) => {
    if (previous) {
      pending.push(signal);
      await gate.promise;
    }
    return { answer: previous ? "known" : "new", seat: { number: 2, word: text } };
  });
  const b = "group:abcd1235";
  const other = { session_key: b, bcs_session_id: b };
  runtime.receive(task("a"));
  runtime.receive(task("b", other));
  await sleep(0);
  runtime.receive(task("wait-a"));
  runtime.receive(task("wait-b", other));
  const forget = (group: string, key: string) => runtime.receive({
    type: "req", id: "forget", method: "session.delete", params: { bcs_group_id: group, bcs_session_id: key },
  });
  forget("other", session);
  forget("group", "group");
  assert.deepEqual(sent.slice(-2).map(r => r.ok), [false, false]);
  assert(!pending[0].aborted);
  forget("group", session);
  assert.equal(sent.at(-1)?.ok, true);
  assert.deepEqual(pending.map(s => s.aborted), [true, false]);
  gate.resolve();
  await sleep(0);
  runtime.receive(task("a"));
  await sleep(0);
  assert.deepEqual(events().map(e => (e as { content: string }).content),
    ["new", "new", undefined, "known", "new"]);
});
