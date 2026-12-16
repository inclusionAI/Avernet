// @vitest-environment node
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import Database from "better-sqlite3";
import express from "express";
import type { Server } from "node:http";
import { SqliteDatabase } from "@avernet/clawweb-shared/server/db";
import { FlowRunRepository } from "../../../repositories/flow-run-repository.js";
import { createInternalRunsRouter } from "../runs.js";

/** The trusted-engine registration route owns startup idempotence: the raw
 * flow_runs INSERT is its idempotence point. These contract tests replay a
 * registered native flow instead of failing the duplicate insert with 500,
 * and reject a competing root identity as 409, matching the documented
 * transaction contract ("a duplicate native flow reconciles the existing row;
 * a competing root is rejected"). Replay identity is the immutable
 * registration identity — workflow and lineage; the origin routing tuple is
 * mutable state (updateSessionInfo rewrites it), so an original message
 * re-delivered after a session rewrite drifts on origin and still reconciles. */
const flowRunsDdl = `CREATE TABLE flow_runs (
  flow_id TEXT PRIMARY KEY, workflow_id TEXT, workflow_title TEXT, status TEXT NOT NULL,
  state_json TEXT, params_json TEXT, input_json TEXT, node_count INTEGER, triggered_by TEXT,
  identity_key TEXT, current_phase TEXT, started_at INTEGER, credentials_json TEXT,
  origin_session_key TEXT, origin_session_id TEXT, origin_bot_id TEXT, user_id TEXT,
  plugin_version TEXT, engine TEXT, workflow_version INTEGER, workflow_deploy_number INTEGER,
  env TEXT, tag TEXT, parent_flow_id TEXT, root_flow_id TEXT, gmt_create INTEGER, gmt_modified INTEGER
)`;

interface LaunchFixture { db: SqliteDatabase; raw: Database.Database; server?: Server; base?: string }

function launchFixture(options: { omitTagColumn?: boolean } = {}): LaunchFixture {
  const raw = new Database(":memory:");
  raw.exec(options.omitTagColumn ? flowRunsDdl.replace(", tag TEXT", "") : flowRunsDdl);
  raw.exec(`CREATE TABLE workflow_repair_release_records (record_kind TEXT, record_id TEXT, body_json TEXT)`);
  return { db: new SqliteDatabase(raw), raw };
}

async function mount(fixture: LaunchFixture, repo?: FlowRunRepository) {
  const app = express();
  app.use(express.json());
  app.use("/runs", createInternalRunsRouter(repo ?? new FlowRunRepository(fixture.db)));
  const server = await new Promise<Server>(resolve => {
    const started = app.listen(0, "127.0.0.1", () => resolve(started));
  });
  fixture.server = server;
  fixture.base = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
}

async function postRun(fixture: LaunchFixture, body: Record<string, unknown>) {
  const response = await fetch(`${fixture.base}/runs`, {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
  });
  return { status: response.status, body: await response.json() as Record<string, unknown> };
}

const launchBody = (flowId: string, workflowId: string) => ({
  flow_id: flowId, workflow_id: workflowId, status: "running",
});

const close = (fixture: LaunchFixture) => {
  fixture.server?.close();
  fixture.raw.close();
};

describe("trusted engine launch registration", () => {
  const fixture = launchFixture();
  beforeAll(async () => { await mount(fixture); });
  afterAll(() => { close(fixture); });

  it("registers a first launch as created", async () => {
    const response = await postRun(fixture, launchBody("flow-a", "demo"));
    expect(response.status).toBe(201);
    expect(response.body.success).toBe(true);
  });

  it("reconciles an identical replay of a registered native flow instead of answering 500", async () => {
    const replay = await postRun(fixture, launchBody("flow-a", "demo"));
    expect(replay.status).toBe(200);
    expect(replay.body.success).toBe(true);
    const data = replay.body.data as { flow_id: string; workflow_id: string };
    expect(data.flow_id).toBe("flow-a");
    expect(data.workflow_id).toBe("demo");
    const count = fixture.raw.prepare("SELECT COUNT(*) AS n FROM flow_runs WHERE flow_id = 'flow-a'").get() as { n: number };
    expect(count.n).toBe(1);
  });

  it("rejects a competing root identity on the same flow id as a conflict", async () => {
    const competing = await postRun(fixture, launchBody("flow-a", "other-workflow"));
    expect(competing.status).toBe(409);
  });

  it("reconciles the original registration re-delivered after the session columns were rewritten", async () => {
    const repo = new FlowRunRepository(fixture.db);
    const original = { ...launchBody("flow-drift", "demo"), origin_session_id: "original-session" };
    expect((await postRun(fixture, original)).status).toBe(201);
    // Chat delivery rewrites the mutable routing columns after registration.
    expect(await repo.updateSessionInfo("flow-drift", { originSessionId: "rewritten-session" })).toBe(true);
    // The at-least-once re-delivery of the original message still reconciles:
    // origin is mutable state, never replay identity.
    const replay = await postRun(fixture, original);
    expect(replay.status).toBe(200);
    expect(replay.body.success).toBe(true);
    // Reconciliation reads the row back as it exists now.
    expect((replay.body.data as { origin_session_id: string | null }).origin_session_id).toBe("rewritten-session");
    const count = fixture.raw.prepare("SELECT COUNT(*) AS n FROM flow_runs WHERE flow_id = 'flow-drift'").get() as { n: number };
    expect(count.n).toBe(1);
  });

  it("answers an uncertain read-back with a retryable error instead of a 200 without data", async () => {
    const fixture = launchFixture();
    try {
      const repo = new FlowRunRepository(fixture.db);
      await mount(fixture, repo);
      expect((await postRun(fixture, launchBody("flow-read", "demo"))).status).toBe(201);
      // Fault injection: the replay read-back collapses to "no row" (transient
      // read failure) at the repository's single read-back seam. The registration
      // is idempotent, so the caller retries instead of receiving a bare failure.
      repo.findFullByFlowIdForResponse = async () => null;
      const replay = await postRun(fixture, launchBody("flow-read", "demo"));
      expect(replay.status).toBe(503);
      expect(replay.body).toMatchObject({ success: false, message: "Registered flow run could not be read back" });
    } finally {
      close(fixture);
    }
  });

  it("rejects a lineage mismatch on the same flow id as a conflict", async () => {
    const mismatch = await postRun(fixture, { ...launchBody("flow-a", "demo"), parent_flow_id: "flow-z" });
    expect(mismatch.status).toBe(409);
  });

  it("keeps the raw insert failure answerable with the generic 500 failure", async () => {
    const failing = await postRun(fixture, launchBody("flow-b", "demo"));
    expect(failing.status).toBe(201);
    fixture.raw.exec("ALTER TABLE flow_runs DROP COLUMN env");
    const drifted = await postRun(fixture, launchBody("flow-c", "demo"));
    expect(drifted.status).toBe(500);
    expect((drifted.body as { message: string }).message).toBe("Failed to insert flow run");
  });
});

describe("FlowRunRepository.insertEngineLaunch", () => {
  it("preserves the boolean insert contract and classifies replays precisely", async () => {
    const fixture = launchFixture();
    try {
      const repository = new FlowRunRepository(fixture.db);
      const run = { flowId: "flow-r", workflowId: "demo", status: "running", startedAt: 1_800_000_000 };
      expect((await repository.insertEngineLaunch(run)).status).toBe("created");
      // At-least-once deliveries reconcile to the existing row and hand the
      // route the reconciled full row, so the route needs no second read-back.
      const reconciled = await repository.insertEngineLaunch(run);
      expect(reconciled.status).toBe("existing");
      expect((reconciled as { row: { flow_id: string } }).row.flow_id).toBe("flow-r");
      // An origin drift from the mutable routing columns reconciles on the
      // immutable identity instead of conflicting.
      expect((await repository.insertEngineLaunch({ ...run, originSessionId: "drifted-session" })).status).toBe("existing");
      // The legacy boolean API must not resurrect a rejected duplicate.
      expect(await repository.insert(run)).toBe(false);
      // A competing root identity is a conflict, not a silent overwrite.
      expect((await repository.insertEngineLaunch({ ...run, workflowId: "competing" })).status).toBe("conflict");
      // A replay that claims a different lineage is rejected too.
      expect((await repository.insertEngineLaunch({ ...run, parentFlowId: "flow-z" })).status).toBe("conflict");
    } finally {
      close(fixture);
    }
  });

  it("reports a duplicate whose row cannot be read back as uncertain, not as a write failure", async () => {
    const fixture = launchFixture();
    try {
      const repository = new FlowRunRepository(fixture.db);
      const run = { flowId: "flow-u", workflowId: "demo", status: "running", startedAt: 1_800_000_000 };
      expect((await repository.insertEngineLaunch(run)).status).toBe("created");
      // The duplicate proves the row exists; a read that observes nothing is a
      // transient failure and must stay retryable, never degrade to a 500.
      (repository as unknown as { findFullByFlowIdForResponse: () => Promise<null> })
        .findFullByFlowIdForResponse = async () => null;
      expect((await repository.insertEngineLaunch(run)).status).toBe("readback-unavailable");
    } finally {
      close(fixture);
    }
  });

  it("classifies a MySQL ER_DUP_ENTRY from the flow_runs insert as a replay", async () => {    // MySQL drivers surface the duplicate as ER_DUP_ENTRY on the INSERT
    // statement; the repository must reconcile on the stored identity without
    // depending on SQLite-specific error codes.
    const duplicate = Object.assign(new Error("Duplicate entry 'flow-m' for key 'flow_runs.PRIMARY'"), { code: 'ER_DUP_ENTRY', errno: 1062 });
    const tx = {
      dialect: { now: () => 1_800_000_000 },
      exec: async () => { throw duplicate; },
    };
    const db = {
      dbType: 'mysql' as const,
      transaction: async (run: (tx: typeof tx) => Promise<unknown>) => run(tx),
      exec: async () => { throw new Error('unused outside transactions'); },
      query: async () => [{ flow_id: 'flow-m', workflow_id: 'demo', parent_flow_id: null, root_flow_id: null,
        origin_bot_id: null, origin_session_id: null, origin_session_key: null }],
    };
    const repository = new FlowRunRepository(db as never);
    const outcome = await repository.insertEngineLaunch({ flowId: 'flow-m', workflowId: 'demo', status: 'running', startedAt: 1_800_000_000 });
    expect(outcome.status).toBe('existing');
    expect(await repository.insert({ flowId: 'flow-m', workflowId: 'demo', status: 'running', startedAt: 1_800_000_000 })).toBe(false);
  });
});
