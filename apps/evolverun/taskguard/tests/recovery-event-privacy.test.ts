import assert from "node:assert/strict";
import test, { after, before } from "node:test";
import { SchemaMigrator } from "../src/db/migrator.js";
import { FlowEventRepository } from "../src/db/repositories/event-repository.js";
import { RunLogRepository } from "../src/db/repositories/run-log-repository.js";
import { SqliteDatabase } from "../src/db/sqlite-database.js";
import { RunArchiveBuilder } from "../src/run-archive/builder.js";

const flowId = "privacy-test-flow";
const workflowId = "privacy-test-workflow";
const db = new SqliteDatabase({ path: ":memory:" });
const events = new FlowEventRepository(db);

const reserved = [
  ["launch-by-type", "run_recovery_launch_registered", 900],
  ["grant-by-type", "Run_Recovery_Retry_Granted", 800],
  ["CoRtEx-LaUnCh-OrIgIn:V1:by-id", "node_failed", 700],
  ["CoRtEx-ReTrY-GrAnTeD:V1:by-id", "node_failed", 400],
] as const;
const visible = [
  ["cortex-retry-admitted:1:receipt", "node_recovery_retry_admitted", 600, null],
  ["cortex-retry-granted:v10:ordinary", "node_failed", 500, "ordinary failure"],
  ["earlier-failure", "node_failed", 300, "earlier ordinary failure"],
  ["ordinary-event", "run_recovery_retry_granted_extra", 200, null],
] as const;
const visibleIds = visible.map(([id]) => id);

before(async () => {
  await db.connect();
  await new SchemaMigrator(db, "sqlite").migrate();
  await db.exec("INSERT INTO flow_runs (flow_id, workflow_id, status, started_at) VALUES (?, ?, 'failed', 100)", [flowId, workflowId]);
  const insert = `INSERT INTO flow_events (event_id, event_type, time, data_json, error_text, flow_id, workflow_id)
                  VALUES (?, ?, ?, ?, ?, ?, ?)`;
  // Write the journal rows directly: the reader must hide them by either field, regardless of the writer.
  for (const [id, type, time] of reserved) {
    await db.exec(insert, [id, type, time, '{"digest":"private-journal-data"}', "private-journal-detail", flowId, workflowId]);
  }
  for (const [id, type, time, error] of visible) {
    await db.exec(insert, [id, type, time, null, error, flowId, workflowId]);
  }
  await db.exec(insert, ["unrelated-flow", "node_failed", 550, null, null, "other-flow", "other-workflow"]);
});

after(() => db.close());

test("event readers exclude both recovery namespaces before LIMIT and OFFSET", async () => {
  for (const offset of [0, 2]) {
    const expected = visibleIds.slice(offset, offset + 2);
    const byFlow = await events.findByFlowId(flowId, { limit: 2, offset });
    const byWorkflow = await events.findByWorkflowAndTimeRange(workflowId, 0, 1000, { limit: 2, offset });
    assert.deepEqual(byFlow.map(row => row.event_id), expected);
    assert.deepEqual(byWorkflow.map(row => row.event_id), expected);
  }
  assert.equal((await db.query("SELECT event_id FROM flow_events WHERE flow_id = ?", [flowId])).length,
    reserved.length + visible.length, "ordinary reads must not remove journal rows");
});

test("explicit event-type lookup still hides reserved types and IDs", async () => {
  for (const type of [reserved[0][1], reserved[1][1]]) {
    assert.deepEqual(await events.findByWorkflowAndTimeRange(workflowId, 0, 1000, { eventType: type }), []);
  }
  for (const [offset, id] of [visibleIds[1], visibleIds[2]].entries()) {
    const rows = await events.findByWorkflowAndTimeRange(workflowId, 0, 1000, { eventType: "node_failed", limit: 1, offset });
    assert.deepEqual(rows.map(row => row.event_id), [id]);
  }
});

test("a direct-SQL archive omits journal rows and their derived failure details", async () => {
  const archive = await new RunArchiveBuilder(db, new RunLogRepository(db)).buildArchive(flowId);
  assert.deepEqual(archive.flowEvents.map(row => row.event_id), [...visibleIds].reverse());
  assert.deepEqual(archive.failureSummary.errorTimeline.map(entry => entry.detail), ["earlier ordinary failure", "ordinary failure"]);
  assert.doesNotMatch(JSON.stringify(archive), /private-journal/);
});
