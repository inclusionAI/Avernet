// @vitest-environment node
import { afterAll, beforeAll, describe, expect, it, vi } from "vitest";
import { initDatabase, type IDatabase } from "../db.js";
import { FlowEventRepository, type FlowEventRow } from "./event-repository.js";

let db: IDatabase;
let repository: FlowEventRepository;
const ids = (events: FlowEventRow[]) => events.map(event => event.event_id);
const rows = [
  ["opaque-launch", "flow", "wf", "RUN_RECOVERY_LAUNCH_REGISTERED", 80],
  ["opaque-grant", "flow", "wf", "run_recovery_retry_granted", 70],
  ["CORTEX-LAUNCH-ORIGIN:V1:mislabeled", "flow", "wf", "node_started", 60],
  ["cortex-retry-admitted:2:request", "flow", "wf", "node_recovery_retry_admitted", 50, '{"retryEpoch":2}'],
  ["cortex-retry-GRANTED:v1:mislabeled", "flow", "wf", "node_failed", 40],
  ["cortex-retry-granted:v1", "flow", "wf", "node_failed", 30],
  ["older", "flow", "wf", "node_started", 20],
  ["outside-workflow", "other-flow", "other-wf", "node_started", 75],
];

beforeAll(async () => {
  vi.stubEnv("DATABASE_MODE", "sqlite");
  vi.stubEnv("SQLITE_PATH", ":memory:");
  db = await initDatabase();
  expect(db.dbType).toBe("sqlite");
  repository = new FlowEventRepository(db);
  await db.exec(`CREATE TABLE flow_events (event_id TEXT NOT NULL, flow_id TEXT NOT NULL,
    workflow_id TEXT NOT NULL, node_id TEXT, event_type TEXT NOT NULL, attempt INTEGER,
    time INTEGER NOT NULL, data_json TEXT, error_text TEXT, gmt_create INTEGER, gmt_modified INTEGER)`);
  for (const [id, flowId, workflowId, type, time, data = null] of rows) {
    await db.exec("INSERT INTO flow_events (event_id, flow_id, workflow_id, event_type, time, data_json) VALUES (?, ?, ?, ?, ?, ?)",
      [id, flowId, workflowId, type, time, data]);
  }
});

afterAll(async () => {
  await db?.close();
  vi.unstubAllEnvs();
});

describe("Evolvetrace recovery journal visibility", () => {
  it("filters reserved types and ID prefixes before flow pagination while keeping admission history", async () => {
    const page = await repository.findByFlowId("flow", { limit: 2 });
    expect(ids(page)).toEqual(["cortex-retry-admitted:2:request", "cortex-retry-granted:v1"]);
    expect(page[0].data_json).toBe('{"retryEpoch":2}');
    expect(ids(await repository.findByFlowId("flow", { limit: 2, offset: 2 }))).toEqual(["older"]);
  });

  it("filters the same events before workflow time-range pagination", async () => {
    expect(ids(await repository.findByWorkflowAndTimeRange("wf", 30, 80, { limit: 1 })))
      .toEqual(["cortex-retry-admitted:2:request"]);
    expect(ids(await repository.findByWorkflowAndTimeRange("wf", 30, 80, { limit: 2, offset: 1 })))
      .toEqual(["cortex-retry-granted:v1"]);
  });

  it("rejects ordinary inserts in either reserved namespace without blocking ordinary events", async () => {
    const flow = { flowId: "write-flow", workflowId: "write-wf", time: 40 };
    for (const [id, type] of [
      ["opaque-write-launch", "run_recovery_launch_registered"],
      ["opaque-write-grant", "RUN_RECOVERY_RETRY_GRANTED"],
      ["cortex-LAUNCH-origin:v1:write", "node_started"],
      ["CORTEX-RETRY-GRANTED:V1:write", "node_failed"],
    ]) {
      expect(await repository.insert({ ...flow, id, type })).toBe(false);
    }
    expect(await repository.insert({ ...flow, id: "ordinary-write", type: "node_failed", data: { ordinary: true } }))
      .toBe(true);
    // Inspect storage, not the filtered read, to verify that rejection did not write a row.
    expect(await db.query("SELECT event_id, data_json FROM flow_events WHERE flow_id = ?", [flow.flowId]))
      .toEqual([{ event_id: "ordinary-write", data_json: '{"ordinary":true}' }]);
  });
});
