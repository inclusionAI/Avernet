import { afterEach, expect, it, vi } from "vitest";
import express from "express";
import { once } from "node:events";
import Database from "better-sqlite3";
import { SqliteDatabase, runMigrations } from "@avernet/clawweb-shared/server/db";
import { createClawevolveModule } from "../../create-module.js";

let server: ReturnType<express.Application["listen"]>;
let db: SqliteDatabase;
afterEach(async () => { if (server) await new Promise<void>(resolve => server.close(() => resolve())); await db?.close(); });

it("Singlebox advertises unavailable integrations, rejects direct access, and preserves native routes", async () => {
  db = new SqliteDatabase(new Database(":memory:"));
  await runMigrations(db, "sqlite");
  const dispatch = vi.fn();
  const module = createClawevolveModule({ db, dispatch, version: "openversion" });
  const app = express(); app.use(express.json()); app.use("/api/evolve", module.publicRouter);
  server = app.listen(0); await once(server, "listening");
  const base = `http://127.0.0.1:${(server.address() as { port: number }).port}/api/evolve`;
  const capabilities = await fetch(`${base}/capabilities`);
  expect(await capabilities.json()).toEqual({ skillManagement: false, stageCustomization: false });
  for (const path of ["skill-assets", "skill-events", "stage-skills", "stage-developments", "stage-catalog", "spaces", "skill-assets/x/task-defaults", "STAGE-CATALOG", "Stage-Skills", "Skill-Assets"]) {
    const response = await fetch(`${base}/${path}`, { headers: { "X-User-Id": "owner" } });
    expect(response.status, path).toBe(404);
    expect(await response.json()).toMatchObject({ code: "EVOLVE_CAPABILITY_UNAVAILABLE" });
  }
  expect((await fetch(`${base}/model-options`)).status).toBe(200);
  expect((await fetch(`${base}/task-definitions`)).status).toBe(200);
  expect(dispatch).not.toHaveBeenCalled();
});

it.each([
  { separate: false, sessionKey: "s", unavailable: false },
  { separate: true, sessionKey: "s", unavailable: false },
  { separate: true, sessionKey: "", unavailable: false },
  { separate: true, sessionKey: "s", unavailable: true },
])("run archive keeps flow data (separate: $separate, key: $sessionKey, unavailable: $unavailable)", async ({ separate, sessionKey, unavailable }) => {
  db = new SqliteDatabase(new Database(":memory:"));
  const logs = separate ? new SqliteDatabase(new Database(":memory:")) : db;
  try {
    await db.exec("CREATE TABLE flow_events (flow_id TEXT, time INTEGER)");
    await db.exec("INSERT INTO flow_events VALUES ('run', 1)");
    await logs.exec("CREATE TABLE aw_langfuse_traces AS SELECT 't' trace_id, 's' session_id, 's' real_session_id, 1 gmt_trace, '' name, '' input, '' output, '' metadata, 0 latency, 0 total_cost, '' user_id");
    await logs.exec("CREATE TABLE aw_langfuse_observation AS SELECT 'o' observation_id, 't' trace_id, '' parent_observation_id, '' type, '' name, 1 start_time, 2 end_time, '' input, '' output, '' model, '' status_message, 0 usage_input_tokens, 0 usage_output_tokens, 0 usage_total_tokens, 0 latency");
    const getLogDb = vi.fn(() => {
      if (unavailable) throw new Error("Log reader unavailable");
      return logs;
    });
    const module = createClawevolveModule({
      db, getLogDb: separate ? getLogDb : undefined,
      workflowRuntime: {
        flowRunRepo: { findFullByFlowId: async () => ({}), updateAnalysisStatus: async () => true },
        nodeExecRepo: { findByFlowId: async () => [{ embedded_session_key: sessionKey }] },
        nodeStepTraceRepo: { findByFlowId: async () => [] },
      },
    });
    server = express().use(module.internalRouter).listen(0, "127.0.0.1");
    await once(server, "listening");
    const address = server.address();
    if (!address || typeof address === "string") throw new Error("Expected a TCP server");
    const response = await fetch(`http://127.0.0.1:${address.port}/run-archive?flowId=run`);
    expect(response.status).toBe(200);
    const hasLogs = sessionKey && !unavailable;
    expect(await response.json()).toMatchObject({
      flowEvents: [{ flow_id: "run" }],
      langfuseTraces: hasLogs ? [{ trace_id: "t" }] : [],
      langfuseObservations: hasLogs ? [{ observation_id: "o" }] : [],
    });
    expect(getLogDb).toHaveBeenCalledTimes(separate && sessionKey ? 1 : 0);
  } finally {
    if (separate) await logs.close();
  }
});
