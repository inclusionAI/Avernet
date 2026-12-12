import assert from "node:assert/strict";
import { test, type TestContext } from "node:test";
import { SqliteDatabase } from "../src/db/sqlite-database.js";
import { FlowRunRepository } from "../src/db/repositories/flow-run-repository.js";
import { admitManualRetry } from "../src/recovery/manual-retry.js";

const flowId = "_Flow.1:root~1";
const workflowId = "Workflow";
const recovery = { nodeId: "Node-1", requestId: "Request_1" };
const stateJson = JSON.stringify({ workflowId, retryEpoch: 1 });
const attempt = { workflowId, retryEpoch: 0 };
const receiptId = "cortex-retry-admitted:1:Request_1";

async function fixture(t: TestContext) {
  const db = new SqliteDatabase({ path: ":memory:" });
  await db.connect();
  t.after(() => db.close());
  // Use NOCASE like a case-insensitive production schema, so comparisons relying on defaults fail the tests.
  await db.exec(`CREATE TABLE flow_runs (
      flow_id TEXT PRIMARY KEY COLLATE NOCASE, workflow_id TEXT COLLATE NOCASE, status TEXT COLLATE NOCASE,
      retry_epoch INTEGER, state_json TEXT, params_json TEXT, completed_at INTEGER, gmt_modified INTEGER
    );
    CREATE TABLE node_executions (
      id INTEGER PRIMARY KEY, flow_id TEXT COLLATE NOCASE, workflow_id TEXT COLLATE NOCASE, node_id TEXT COLLATE NOCASE,
      status TEXT COLLATE NOCASE, started_at INTEGER, attempt INTEGER
    );
    CREATE TABLE flow_events (
      event_id TEXT COLLATE NOCASE, flow_id TEXT COLLATE NOCASE, workflow_id TEXT COLLATE NOCASE, node_id TEXT COLLATE NOCASE,
      event_type TEXT COLLATE NOCASE, time INTEGER, data_json TEXT, gmt_create INTEGER, gmt_modified INTEGER
    );`);
  await db.exec("INSERT INTO flow_runs VALUES (?, ?, 'failed', 0, ?, ?, 11, 11)", [
    flowId, workflowId, JSON.stringify(attempt), JSON.stringify({ _clawmind_state: attempt, keep: true }),
  ]);
  const runs = new FlowRunRepository(db);
  return {
    db, runs,
    run: async () => (await db.query("SELECT * FROM flow_runs"))[0],
    events: () => db.query("SELECT event_id, flow_id, workflow_id, node_id, event_type, time, data_json FROM flow_events"),
    addNode: (status: string, startedAt = 5, executionAttempt = 1, ids = { flowId, workflowId, nodeId: recovery.nodeId }) => db.exec(
      "INSERT INTO node_executions (flow_id, workflow_id, node_id, status, started_at, attempt) VALUES (?, ?, ?, ?, ?, ?)",
      [ids.flowId, ids.workflowId, ids.nodeId, status, startedAt, executionAttempt],
    ),
  };
}

test("exact receipt replays only while running at the same epoch and never replaces the checkpoint", async t => {
  const f = await fixture(t);
  await f.addNode("failed");
  const before = Math.floor(Date.now() / 1000);
  assert.equal(await f.runs.resumeRecoveryRetry(flowId, 1, stateJson, recovery), "resumed");
  assert.equal(await f.runs.resumeForRetry(flowId, 1, stateJson), "conflict");
  assert.equal(await f.runs.resumeForRetry(flowId.toLowerCase(), 1), "conflict", "use the stored flow ID on legacy lookups");
  const run = await f.run();
  assert.equal(run.status, "running");
  assert.equal(run.completed_at, null);
  assert.equal(run.retry_epoch, 1);
  assert.equal(run.state_json, stateJson);
  assert.deepEqual(JSON.parse(String(run.params_json)), { _clawmind_state: JSON.parse(stateJson), keep: true });
  const [event] = await f.events();
  assert.ok(Number(event.time) >= before && Number(event.time) <= Math.floor(Date.now() / 1000));
  assert.deepEqual({ ...event }, {
    event_id: receiptId, flow_id: flowId, workflow_id: workflowId, node_id: recovery.nodeId,
    event_type: "node_recovery_retry_admitted", time: event.time, data_json: '{"retryEpoch":1,"requestId":"Request_1"}',
  });

  await f.db.exec("UPDATE flow_runs SET state_json = ?", [JSON.stringify({ workflowId, retryEpoch: 1, progress: true })]);
  const progressed = await f.run();
  assert.equal(await f.runs.resumeRecoveryRetry(flowId, 1, stateJson, recovery), "resumed");
  assert.equal(await f.runs.resumeRecoveryRetry(flowId, 1, stateJson, { ...recovery, requestId: "request_1" }), "conflict");
  assert.equal(await f.runs.resumeRecoveryRetry(flowId, 1, stateJson, { ...recovery, nodeId: "node-1" }), "conflict");
  assert.equal(await f.runs.resumeRecoveryRetry(flowId.toLowerCase(), 1, stateJson, recovery), "not_found");
  assert.deepEqual(await f.run(), progressed);
  assert.equal((await f.events()).length, 1);

  // Even identical event payloads cannot substitute for the opaque, epoch-derived receipt ID.
  await f.db.exec("UPDATE flow_events SET event_id = ?", ["cortex-retry-admitted:2:Request_1"]);
  assert.equal(await f.runs.resumeRecoveryRetry(flowId, 1, stateJson, recovery), "conflict");
  await f.db.exec("UPDATE flow_events SET event_id = ?", [receiptId]);
  await f.db.exec("UPDATE flow_runs SET status = 'waiting'", []);
  assert.equal(await f.runs.resumeRecoveryRetry(flowId, 1, stateJson, recovery), "conflict");
});

test("strict UPDATE requires a settled failed run and the latest exact node execution to be failed", async t => {
  const f = await fixture(t);
  const admit = () => f.runs.resumeRecoveryRetry(flowId, 1, stateJson, recovery);
  assert.equal(await admit(), "conflict", "missing execution");
  await f.addNode("failed", 5, 1, { flowId: flowId.toLowerCase(), workflowId, nodeId: recovery.nodeId });
  await f.addNode("failed", 5, 1, { flowId, workflowId: workflowId.toLowerCase(), nodeId: recovery.nodeId });
  await f.addNode("failed", 5, 1, { flowId, workflowId, nodeId: recovery.nodeId.toLowerCase() });
  assert.equal(await admit(), "conflict", "case-insensitive matching must not qualify an execution");
  await f.addNode("failed", 5, 9);
  await f.addNode("running", 6, 1);
  await f.addNode("failed", 3, 10);
  assert.equal(await admit(), "conflict", "newest by start time wins over attempt number and row ID");
  await f.addNode("Failed", 6, 2);
  assert.equal(await admit(), "conflict", "newest by ID on a time tie, status must match exactly");
  await f.addNode("failed", 6, 3);

  for (const [status, completedAt, epoch] of [
    ["failed", null, 0], ["failed", 0, 0], ["waiting", 11, 0], ["Failed", 11, 0],
    ["cancelled", 11, 0], ["succeeded", 11, 0], ["failed", 11, 1], ["running", null, 1],
  ]) {
    await f.db.exec("UPDATE flow_runs SET status = ?, completed_at = ?, retry_epoch = ?", [status, completedAt, epoch]);
    assert.equal(await admit(), "conflict");
  }
  assert.deepEqual(await f.events(), []);
  await f.db.exec("UPDATE flow_runs SET status = 'failed', completed_at = 11, retry_epoch = 0");
  assert.equal(await admit(), "resumed");
});

test("a journal write failure rolls back both the run transition and next-attempt checkpoint", async t => {
  const f = await fixture(t);
  await f.addNode("failed");
  await f.db.exec(`CREATE TRIGGER reject_receipt BEFORE INSERT ON flow_events
    BEGIN SELECT RAISE(ABORT, 'receipt write failed'); END;`);
  const before = await f.run();
  await assert.rejects(f.runs.resumeRecoveryRetry(flowId, 1, stateJson, recovery), /receipt write failed/);
  assert.deepEqual(await f.run(), before);
  assert.deepEqual(await f.events(), []);
});

test("strict admission preserves its receipt on lost response retry", async t => {
  const f = await fixture(t);
  await f.addNode("failed");
  const request = f.runs.resumeRecoveryRetry.bind(f.runs);
  let calls = 0;
  f.runs.resumeRecoveryRetry = async (...args) => {
    const result = await request(...args);
    if (++calls === 1) throw new Error("synthetic lost response after commit");
    return result;
  };
  const captured = { ...attempt };
  assert.equal(await admitManualRetry(f.runs, flowId, captured, recovery), 1);
  assert.equal(calls, 2);
  assert.equal(captured.retryEpoch, 1);
  assert.equal((await f.events()).length, 1);
});

test("legacy-first denies strict replay, and ordinary legacy replay ignores unrelated receipts", async t => {
  const f = await fixture(t);
  await f.addNode("failed");
  assert.equal(await f.runs.resumeForRetry(flowId, 1, stateJson), "resumed");
  assert.equal(await f.runs.resumeRecoveryRetry(flowId, 1, stateJson, recovery), "conflict");
  const insert = (id: string, flow: string, workflow: string) => f.db.exec(
    `INSERT INTO flow_events (event_id, flow_id, workflow_id, event_type) VALUES (?, ?, ?, 'node_recovery_retry_admitted')`,
    [id, flow, workflow],
  );
  await insert("cortex-retry-admitted:10:OtherRequest", flowId, workflowId);
  await insert(receiptId, flowId.toLowerCase(), workflowId);
  await insert(receiptId, flowId, workflowId.toLowerCase());
  await insert("Cortex-retry-admitted:1:OtherRequest", flowId, workflowId);
  assert.equal(await f.runs.resumeForRetry(flowId, 1, stateJson), "resumed");
});
