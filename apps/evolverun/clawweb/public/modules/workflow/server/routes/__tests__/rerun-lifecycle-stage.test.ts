// @vitest-environment node
import { randomUUID } from "node:crypto";
import { beforeAll, afterAll, describe, it, expect, vi, beforeEach } from "vitest";
import express from "express";
import Database from "better-sqlite3";
import type { Server } from "node:http";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import { sqliteDialect } from "@avernet/clawweb-shared/server/db/dialect";
import { FlowRunRepository } from "../../repositories/flow-run-repository.js";
import { FlowEventRepository } from "../../repositories/event-repository.js";
import { NodeExecutionRepository } from "../../repositories/node-execution-repository.js";
import { createRunRecoveryActions, type RunRecoveryPrincipal } from "../../services/run-recovery-action.js";
import { createRunsRouter } from "../runs.js";
import { runRecoverySecurity } from "../run-recovery-security.js";

const ORIGINAL_SESSION = "74313981-7237-45c3-a949-a899b959afc2";
const ORIGINAL_SESSION_KEY = `agent:main:session:${ORIGINAL_SESSION}:user:owner`;
const NEW_SESSION = "new-session";
const TRUSTED_ORIGIN = "https://recovery.example.test";
const UUID = /^[0-9a-f-]{36}$/;

describe("operator recovery routes", () => {
  const raw = new Database(":memory:");
  const db: IDatabase = {
    dbType: "sqlite", dialect: sqliteDialect,
    query: async <T>(sql: string, parameters: unknown[] = []) => raw.prepare(sql).all(...parameters) as T[],
    exec: async (sql, parameters = []) => ({ affectedRows: raw.prepare(sql).run(...parameters).changes }),
    transaction: async (fn) => fn(db),
    close: async () => raw.close(),
  };
  const flowRunRepo = new FlowRunRepository(db);
  const eventRepo = new FlowEventRepository(db);
  const nodeRepo = new NodeExecutionRepository(db);
  const send = vi.fn<Parameters<typeof createRunRecoveryActions>[0]["sendIntervention"]>();
  const permissions = { hasExecutePermission: vi.fn(async (_workflow: string, _actor: string, _bot?: string) => true) };
  const principal = vi.fn<() => Promise<RunRecoveryPrincipal | null>>();
  const actions = createRunRecoveryActions({
    flowRunRepo, nodeExecRepo: nodeRepo, sendIntervention: send, supportsFencedRetry: () => true,
    facadeRepo: { findByWorkflowId: async workflowId => [
      { id: 1, command: "test-facade", workflow_id: workflowId, pack_id: null, remark: null, gmt_create: 0, gmt_modified: 0 },
    ] },
  });
  let server: Server;
  let baseUrl: string;

  beforeAll(async () => {
    raw.exec(`CREATE TABLE flow_runs (
      id INTEGER PRIMARY KEY, flow_id TEXT UNIQUE, workflow_id TEXT, workflow_title TEXT, status TEXT,
      params_json TEXT, input_json TEXT, credentials_json TEXT, origin_session_key TEXT, origin_session_id TEXT,
      origin_bot_id TEXT, state_json TEXT, env TEXT, tag TEXT, triggered_by TEXT, retry_epoch INTEGER NOT NULL DEFAULT 0
    ); CREATE TABLE flow_events (
      id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT, flow_id TEXT, workflow_id TEXT,
      node_id TEXT, event_type TEXT, attempt INTEGER, time INTEGER, data_json TEXT,
      error_text TEXT, gmt_create INTEGER, gmt_modified INTEGER
    ); CREATE TABLE node_executions (
      id INTEGER PRIMARY KEY AUTOINCREMENT, flow_id TEXT, workflow_id TEXT, node_id TEXT, executor_type TEXT,
      status TEXT, attempt INTEGER, input_json TEXT, error_text TEXT, duration_ms INTEGER, token_usage_json TEXT,
      node_title TEXT, triggered_by TEXT, branch_id TEXT, progress_message TEXT, session_key TEXT, session_id TEXT,
      system_context_json TEXT, embedded_session_key TEXT, started_at INTEGER, completed_at INTEGER,
      gmt_create INTEGER, gmt_modified INTEGER
    );`);
    const app = express();
    app.use(express.json());
    const markSecured: express.RequestHandler = (_req, res, next) => { res.locals.runRecoverySecured = true; next(); };
    const create = (configured: boolean) => createRunsRouter(
      flowRunRepo, nodeRepo, eventRepo, null, null, null, permissions as never, null, null, null, null,
      configured ? { runRecovery: { actions, principal } } : {},
    );
    app.use("/api/runs", runRecoverySecurity([TRUSTED_ORIGIN]), create(true));
    app.use("/unsecured", create(true));
    app.use("/unconfigured", markSecured, create(false));
    await new Promise<void>(resolve => { server = app.listen(0, "127.0.0.1", resolve); });
    baseUrl = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
  });

  afterAll(async () => {
    await new Promise<void>((resolve, reject) => server.close(error => error ? reject(error) : resolve()));
    raw.close();
  });

  beforeEach(() => {
    vi.resetAllMocks();
    principal.mockResolvedValue({ actorId: "owner" });
    permissions.hasExecutePermission.mockResolvedValue(true);
    send.mockImplementation(async ({ messageId, sessionId }) => ({ ok: true, messageId, sessionId: sessionId ?? NEW_SESSION }));
    raw.exec("DELETE FROM flow_runs; DELETE FROM flow_events; DELETE FROM node_executions;");
  });

  function insertRun(fields: Partial<{
    status: string; inputJson: string | null; paramsJson: string | null; credentialsJson: string | null;
    botId: string | null; sessionId: string | null; env: string | null; tag: string | null; stateJson: string | null;
    triggeredBy: string | null;
  }> = {}) {
    const values = {
      status: "failed", inputJson: JSON.stringify({ command: "/workflow run test-workflow" }), paramsJson: null,
      credentialsJson: null, botId: "test-bot:owner", sessionId: ORIGINAL_SESSION, env: null, tag: null, triggeredBy: null,
      stateJson: JSON.stringify({ workflowId: "test-workflow", originBotId: "test-bot:owner", originSessionId: ORIGINAL_SESSION, originSessionKey: ORIGINAL_SESSION_KEY }), ...fields,
    };
    raw.prepare(`INSERT INTO flow_runs (flow_id, workflow_id, status, input_json, params_json, credentials_json,
      origin_bot_id, origin_session_key, origin_session_id, env, tag, state_json, triggered_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`)
      .run("flow-1", "test-workflow", values.status, values.inputJson, values.paramsJson, values.credentialsJson,
        values.botId, ORIGINAL_SESSION_KEY, values.sessionId, values.env, values.tag, values.stateJson, values.triggeredBy);
  }

  function insertNode({ nodeId = "node-1", status = "failed", attempt = 2, time = 11 } = {}) {
    raw.prepare(`INSERT INTO node_executions (flow_id, workflow_id, node_id, status, attempt, started_at)
      VALUES ('flow-1', 'test-workflow', ?, ?, ?, ?)`).run(nodeId, status, attempt, time);
  }

  async function request(mode: "retry" | "rerun", body?: unknown, mount = "api/runs", flowId = "flow-1", origin = TRUSTED_ORIGIN) {
    const res = await fetch(`${baseUrl}/${mount}/${flowId}/${mode}`, {
      method: "POST", headers: { "Content-Type": "application/json", "x-user-id": "spoofed", "x-run-recovery-csrf": "1", Origin: origin },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    return { status: res.status, body: await res.json() };
  }

  async function capabilities(path = "api/runs/flow-1/recovery-capabilities", headers: Record<string, string> = {}) {
    const res = await fetch(`${baseUrl}/${path}`, { headers: { "x-user-id": "owner", ...headers } });
    return { status: res.status, cache: res.headers.get("cache-control"), body: await res.json() };
  }

  it("reports both actions and only the latest eligible failed nodes without dispatching or writing an audit event", async () => {
    insertRun({ credentialsJson: JSON.stringify({ TOKEN: 'test-token' }) });
    insertNode({ nodeId: "stale", attempt: 9 });
    insertNode({ nodeId: "stale", status: "succeeded", attempt: 1 });
    insertNode({ nodeId: "retry-a", time: 12 });
    insertNode({ nodeId: "retry-b", time: 11 });
    insertNode({ nodeId: "invalid node id" });
    raw.exec("UPDATE flow_runs SET retry_epoch = 2");
    expect(await capabilities()).toEqual({ status: 200, cache: "no-store", body: {
      flowId: "flow-1", rerun: { allowed: true }, retry: { allowed: true, expectedEpoch: 2, failedNodeIds: ["retry-a", "retry-b"] },
    } });
    expect(permissions.hasExecutePermission).toHaveBeenCalledExactlyOnceWith("test-workflow", "owner", "test-bot");
    expect(send).not.toHaveBeenCalled();
    expect(raw.prepare("SELECT COUNT(*) AS count FROM flow_events").get()).toEqual({ count: 0 });
    expect(await request("retry", { nodeId: "retry-a", expectedEpoch: 1 })).toMatchObject({ status: 409 });
    expect(send).not.toHaveBeenCalled();
  });

  it("returns an independent, safe reason per action", async () => {
    insertRun({ inputJson: null });
    insertNode();
    expect((await capabilities()).body).toEqual({ flowId: "flow-1", rerun: { allowed: false, reason: "invalid_source" },
      retry: { allowed: true, failedNodeIds: ["node-1"], expectedEpoch: 0 } });
    raw.exec("UPDATE flow_runs SET input_json = '{\"message\":\"ready\"}', status = 'running'");
    expect((await capabilities()).body).toEqual({ flowId: "flow-1", rerun: { allowed: true }, retry: { allowed: false, reason: "not_eligible" } });
    expect(send).not.toHaveBeenCalled();
  });

  it("requires the same origin, verified identity and ownership grants as POST", async () => {
    insertRun();
    expect(await capabilities("unsecured/flow-1/recovery-capabilities")).toMatchObject({ status: 403, cache: "no-store" });
    expect(await capabilities("unconfigured/flow-1/recovery-capabilities")).toMatchObject({ status: 503, cache: "no-store" });
    expect(await capabilities(undefined, { Origin: "https://other.example.test" })).toMatchObject({ status: 403, body: { code: "RECOVERY_ORIGIN_REJECTED" } });
    expect(principal).not.toHaveBeenCalled();
    principal.mockResolvedValueOnce(null).mockResolvedValueOnce({ actorId: "not-owner" });
    expect(await capabilities()).toMatchObject({ status: 401 });
    expect(await capabilities()).toMatchObject({ status: 403 });
    permissions.hasExecutePermission.mockResolvedValue(false);
    expect(await capabilities()).toMatchObject({ status: 403 });
    expect(await capabilities("api/runs/flow-1/recovery-capabilities?expectedEpoch=0")).toMatchObject({ status: 400 });
    expect(await capabilities("api/runs/%20bad/recovery-capabilities")).toMatchObject({ status: 400 });
    expect(await capabilities("api/runs/missing/recovery-capabilities")).toMatchObject({ status: 404 });
    principal.mockResolvedValueOnce({ actorId: "admin", isAdmin: true });
    expect(await capabilities()).toMatchObject({ status: 200, body: { rerun: { allowed: true } } });
    expect(send).not.toHaveBeenCalled();
  });

  it("replays a confirmed facade directly, audits the verified actor, and never claims a new run exists", async () => {
    const sentinel = randomUUID();
    insertRun({ status: "completed", inputJson: JSON.stringify({ command: "/test-facade 2088242692000193" }),
      credentialsJson: JSON.stringify({ BOT_TYPE: "service", STAGE: "verify", ["TOKEN"]: sentinel }) });
    const { status, body } = await request("rerun");
    expect(status).toBe(200);
    expect(body).toEqual({ ok: true, flowId: "flow-1", requestId: expect.stringMatching(UUID),
      messageId: body.requestId, sessionId: NEW_SESSION, newFlowId: null });
    expect(send).toHaveBeenCalledExactlyOnceWith({
      botId: "test-bot:owner", sessionId: null, lifecycleStage: "verify", messageId: body.requestId,
      message: "/test-facade 2088242692000193", retryTransientErrors: false, requireExplicitAcknowledgement: true,
    });
    const audit = raw.prepare("SELECT event_type, data_json FROM flow_events").get() as { event_type: string; data_json: string };
    expect(audit.event_type).toBe("rerun_triggered");
    expect(JSON.parse(audit.data_json)).toMatchObject({ operatorId: "owner", requestId: body.requestId });
    expect(JSON.parse(audit.data_json)).not.toHaveProperty("command");
    expect(JSON.stringify({ body, audit })).not.toContain(sentinel);
    expect(JSON.stringify({ body, audit })).not.toContain("spoofed");
  });

  it("reconstructs a TaskGuard facade display using its recorded params and message", async () => {
    insertRun({ triggeredBy: "facade:test-facade", paramsJson: '{"account":"alpha","region":"42"}',
      inputJson: '{"command":"/test-facade alpha 42","message":"check this fixture","fileCount":0,"hasMessage":true}' });
    expect((await request("rerun")).status).toBe(200);
    expect(send.mock.calls[0][0]).toMatchObject({ sessionId: null,
      message: '/workflow run test-workflow --account alpha --region 42 "check this fixture"' });
  });

  it("rejects recorded Bot provenance alone as evidence of an empty launch", async () => {
    insertRun({ inputJson: null, paramsJson: '{"_clawmind_state":{"workflowId":"test-workflow"}}' });
    expect(await request("rerun")).toEqual({ status: 422, body: { error: "invalid_source" } });
    expect(send).not.toHaveBeenCalled();
  });

  it.each(["draft", "verify", "online"])("preserves recorded lifecycle stage %s independently of instance markers", async STAGE => {
    insertRun({ credentialsJson: JSON.stringify({ STAGE }), env: "test", tag: 'regression "A"',
      inputJson: JSON.stringify({ command: '/workflow run test-workflow --tag release-2 --run-env prod --run-tag old' }) });
    expect((await request("rerun")).status).toBe(200);
    expect(send.mock.calls[0][0]).toMatchObject({ lifecycleStage: STAGE,
      message: '/workflow run test-workflow --tag release-2 --run-env="test" --run-tag="regression \\"A\\""' });
  });

  it("recovers scheduled launch params rather than sending a bare facade/help query", async () => {
    insertRun({ inputJson: JSON.stringify({ command: null, message: "please  inspect 'TC'" }),
      paramsJson: JSON.stringify({ enable_yuque_sync: "true", account: "00100", path: 'folder\\file "A"' }),
      credentialsJson: JSON.stringify({ BOT_TYPE: "personal", TOKEN: "private" }) });
    expect((await request("rerun")).status).toBe(200);
    expect(send.mock.calls[0][0]).toMatchObject({ lifecycleStage: undefined,
      message: '/workflow run test-workflow --enable_yuque_sync true --account 00100 --path "folder\\\\file \\"A\\"" "please  inspect \'TC\'"' });
  });

  it.each(["{malformed", '{"STAGE":"retired","TOKEN":"private"}'])("rejects invalid recorded Bot stage or credentials", async credentialsJson => {
    insertRun({ credentialsJson });
    expect(await request("rerun")).toEqual({ status: 422, body: { error: "invalid_source" } });
    expect(send).not.toHaveBeenCalled();
  });

  it("only retries a failed node on the original Bot and original BaaS session", async () => {
    insertRun({ credentialsJson: JSON.stringify({ STAGE: "draft" }) });
    insertNode({ status: "running", time: 10 });
    insertNode({ time: 10 }); // Same-time tie: latest callback ID wins.
    const { status, body } = await request("retry", { nodeId: "node-1", expectedEpoch: 0 });
    expect(status).toBe(200);
    expect(body).toEqual({ ok: true, flowId: "flow-1", nodeId: "node-1", messageId: body.requestId,
      requestId: expect.stringMatching(UUID), sessionId: ORIGINAL_SESSION_KEY });
    expect(send).toHaveBeenCalledExactlyOnceWith({
      botId: "test-bot:owner", sessionId: ORIGINAL_SESSION_KEY, lifecycleStage: "draft", messageId: body.requestId,
      message: `/workflow retry --node node-1 --flowId flow-1 --recovery-epoch 0 --reason cortex-recovery:${body.requestId}`,
      retryTransientErrors: false, requireExplicitAcknowledgement: true,
    });
  });

  it("rejects historical failed attempts, including when manual retry reset the attempt count", async () => {
    insertRun();
    insertNode({ attempt: 4 });
    insertNode({ status: "succeeded", attempt: 1 });
    expect(await request("retry", { nodeId: "node-1", expectedEpoch: 0 })).toEqual({ status: 409, body: { error: "not_eligible" } });
    expect(send).not.toHaveBeenCalled();
  });

  it.each([null, "", `agent:main:dashboard:${ORIGINAL_SESSION}`])("does not replace a missing/invalid session (%s)", async sessionId => {
    insertRun({ sessionId });
    insertNode();
    expect(await request("retry", { nodeId: "node-1", expectedEpoch: 0 })).toEqual({ status: 422, body: { error: "invalid_source" } });
    expect(send).not.toHaveBeenCalled();
  });

  it("rejects a legacy session patch that changed the launch route", async () => {
    insertRun();
    insertNode();
    raw.prepare("UPDATE flow_runs SET origin_session_id = ?").run("someone-elses-session");
    expect(await request("retry", { nodeId: "node-1", expectedEpoch: 0 })).toEqual({ status: 422, body: { error: "invalid_source" } });
    raw.prepare("UPDATE flow_runs SET origin_bot_id = ?").run("another-bot:owner");
    expect(await request("rerun")).toEqual({ status: 422, body: { error: "invalid_source" } });
    expect(send).not.toHaveBeenCalled();
  });

  it("rejects the old impression when the same node failed in a newer generation", async () => {
    insertRun();
    insertNode();
    raw.exec("UPDATE flow_runs SET retry_epoch = 1 WHERE flow_id = 'flow-1'");
    insertNode({ attempt: 1, time: 12 });
    expect(await request("retry", { nodeId: "node-1", expectedEpoch: 0 })).toEqual({ status: 409, body: { error: "not_eligible" } });
    expect(send).not.toHaveBeenCalled();
    expect((await request("retry", { nodeId: "node-1", expectedEpoch: 1 })).status).toBe(200);
    expect(send.mock.calls[0][0].message).toContain("--recovery-epoch 1");
  });

  it("rejects active runs and retry bodies without exactly a node and a valid epoch", async () => {
    insertRun({ status: "running" });
    insertNode();
    expect(await request("retry", { nodeId: "node-1", expectedEpoch: 0 })).toEqual({ status: 409, body: { error: "not_eligible" } });
    for (const body of [{ nodeId: "node-1" }, { nodeId: "node-1", expectedEpoch: 0, botId: "other:owner" },
      { nodeId: ["node-1"], expectedEpoch: 0 }, { nodeId: "a --flowId other", expectedEpoch: 0 },
      ...[-1, null, "0", 0.5, Number.MAX_SAFE_INTEGER].map(expectedEpoch => ({ nodeId: "node-1", expectedEpoch }))]) {
      expect(await request("retry", body)).toEqual({ status: 400, body: { error: "bad_request" } });
    }
    expect(send).not.toHaveBeenCalled();
  });

  it("fails closed without secured middleware, verified identity, or workflow execute permission", async () => {
    insertRun();
    expect((await request("rerun", undefined, "unsecured")).status).toBe(403);
    expect((await request("rerun", undefined, "api/runs", "flow-1", "https://unknown.example.test")).status).toBe(403);
    expect((await request("rerun", undefined, "unconfigured")).status).toBe(503);
    principal.mockResolvedValueOnce(null).mockResolvedValueOnce({ actorId: "stranger" });
    expect((await request("rerun")).status).toBe(401);
    expect((await request("rerun")).status).toBe(403);
    permissions.hasExecutePermission.mockResolvedValue(false);
    expect((await request("rerun")).status).toBe(403);
    expect(permissions.hasExecutePermission).toHaveBeenCalledExactlyOnceWith("test-workflow", "owner", "test-bot");
    expect(send).not.toHaveBeenCalled();
  });

  it("does not leak provider errors or infer acceptance after ambiguous transport", async () => {
    insertRun();
    send.mockRejectedValueOnce(new Error("private provider detail"));
    expect(await request("rerun")).toEqual({ status: 502, body: { error: "dispatch_uncertain", requestId: expect.stringMatching(UUID) } });
    expect(send).toHaveBeenCalledTimes(1);
    send.mockResolvedValueOnce({ ok: false, failureKind: "rejected" });
    expect(await request("rerun")).toEqual({ status: 502, body: { error: "dispatch_rejected", requestId: expect.stringMatching(UUID) } });
    expect(raw.prepare("SELECT COUNT(*) AS count FROM flow_events").get()).toEqual({ count: 0 });
  });
});
