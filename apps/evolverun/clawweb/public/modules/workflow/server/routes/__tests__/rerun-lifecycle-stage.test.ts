import type { RunRecoveryHttpOptions } from '../run-baas-routes.js';
// @vitest-environment node
import { createSecretKey, randomUUID } from "node:crypto";
import { beforeAll, afterAll, describe, it, expect, vi, beforeEach } from "vitest";
import express from "express";
import Database from "better-sqlite3";
import type { Server } from "node:http";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import type { RunViewScope } from "@avernet/clawweb-shared/server/services/run-view-permissions";
import { sqliteDialect } from "@avernet/clawweb-shared/server/db/dialect";
import { FlowRunRepository } from "../../repositories/flow-run-repository.js";
import { FlowEventRepository } from "../../repositories/event-repository.js";
import { NodeExecutionRepository } from "../../repositories/node-execution-repository.js";
import { createRunRecoveryActions, RunRecoveryError, type RunRecoveryPrincipal } from "../../services/run-recovery-action.js";
import { insertRunRecoveryLaunchEvidence } from "../../repositories/run-recovery-launch-evidence.js";
import { captureRecoveryLaunchOrigin, recoveryLaunchOriginDigest } from "../../services/run-recovery-provenance.js";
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
  const permissions = {
    hasExecutePermission: vi.fn(async (_workflow: string, _actor: string, _bot?: string) => true),
    resolveRunViewScope: vi.fn<(_workflow: string, _actor: string) => Promise<RunViewScope>>(),
  };
  const principal = vi.fn<() => Promise<RunRecoveryPrincipal | null>>();
  const actions = createRunRecoveryActions({
    flowRunRepo, nodeExecRepo: nodeRepo, sendIntervention: send, supportsFencedRetry: () => true,
    facadeRepo: { findByWorkflowId: async workflowId => [
      { id: 1, command: "test-facade", workflow_id: workflowId, pack_id: null, remark: null, gmt_create: 0, gmt_modified: 0 },
    ] },
  });
  const resolveOpenClaw = vi.fn(async () => send);
  const journalKey = createSecretKey(Buffer.alloc(32, 7));
  const journalRepo = new FlowRunRepository(db, { captureLaunchOrigin: false, launchEvidenceKey: journalKey });
  const journalRead = vi.spyOn(journalRepo, "findFullByFlowIdStrict");
  const enqueue = vi.fn<NonNullable<RunRecoveryHttpOptions['retryByRun']>['enqueue']>();
  const supportsOwner = vi.fn<(originBotId: string) => boolean>();
  const readStatus = vi.fn<NonNullable<RunRecoveryHttpOptions['readRetryStatus']>>();
  const verifiedOpenClaw = createRunRecoveryActions({ flowRunRepo: journalRepo, nodeExecRepo: nodeRepo,
    deliveryMode: "openclaw-message", resolveSender: resolveOpenClaw });
  const openclaw = createRunRecoveryActions({ flowRunRepo, nodeExecRepo: nodeRepo,
    deliveryMode: "openclaw-message", resolveSender: resolveOpenClaw });
  let server: Server;
  let baseUrl: string;

  beforeAll(async () => {
    raw.exec(`CREATE TABLE flow_runs (
      id INTEGER PRIMARY KEY, flow_id TEXT UNIQUE, workflow_id TEXT, workflow_title TEXT, status TEXT,
      node_count INTEGER, succeeded_count INTEGER, failed_count INTEGER, total_duration_ms INTEGER, total_token_usage INTEGER,
      started_at INTEGER, completed_at INTEGER, identity_key TEXT, current_phase TEXT, user_id TEXT, plugin_version TEXT,
      engine TEXT, workflow_version TEXT, workflow_deploy_number INTEGER, gmt_create TEXT, gmt_modified TEXT, evolution_analysis_status TEXT,
      params_json TEXT, input_json TEXT, credentials_json TEXT, origin_session_key TEXT, origin_session_id TEXT,
      origin_bot_id TEXT, state_json TEXT, env TEXT, tag TEXT, triggered_by TEXT, parent_flow_id TEXT, root_flow_id TEXT, retry_epoch INTEGER NOT NULL DEFAULT 0
    ); CREATE TABLE flow_events (
      id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT, flow_id TEXT, workflow_id TEXT,
      node_id TEXT, event_type TEXT, attempt INTEGER, time INTEGER, data_json TEXT,
      error_text TEXT, gmt_create INTEGER, gmt_modified INTEGER
    ); CREATE TABLE workflow_repair_release_records (record_id TEXT, record_kind TEXT);
    CREATE TABLE node_executions (
      id INTEGER PRIMARY KEY AUTOINCREMENT, flow_id TEXT, workflow_id TEXT, node_id TEXT, executor_type TEXT,
      status TEXT, attempt INTEGER, input_json TEXT, error_text TEXT, duration_ms INTEGER, token_usage_json TEXT,
      node_title TEXT, triggered_by TEXT, branch_id TEXT, progress_message TEXT, session_key TEXT, session_id TEXT,
      system_context_json TEXT, embedded_session_key TEXT, started_at INTEGER, completed_at INTEGER,
      gmt_create INTEGER, gmt_modified INTEGER
    );`);
    const app = express();
    app.use(express.json());
    const markSecured: express.RequestHandler = (_req, res, next) => { res.locals.runRecoverySecured = true; next(); };
    const create = (configured: boolean, impl = actions, retryByRun?: RunRecoveryHttpOptions["retryByRun"], readRetryStatus?: RunRecoveryHttpOptions["readRetryStatus"]) => createRunsRouter(
      flowRunRepo, nodeRepo, eventRepo, null, null, null, permissions as never, null, null, null, null,
      configured ? { runRecovery: { actions: impl, principal, retryByRun, readRetryStatus } } : {},
    );
    app.use("/api/runs", runRecoverySecurity([TRUSTED_ORIGIN]), create(true));
    app.use("/openclaw", markSecured, create(true, openclaw));
    app.use("/fresh", markSecured, create(true, createRunRecoveryActions({ flowRunRepo: journalRepo, nodeExecRepo: nodeRepo,
      deliveryMode: "openclaw-message", retryInNewSession: true, resolveSender: resolveOpenClaw })));
    app.use("/journaled", markSecured, create(true, verifiedOpenClaw));
    app.use("/mailbox", markSecured, create(true, verifiedOpenClaw, { enqueue, supportsOwner }, readStatus));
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
    permissions.resolveRunViewScope.mockResolvedValue({ bots: [{ botId: "test-bot", ownerId: "owner" }] });
    send.mockImplementation(async ({ messageId, sessionId }) => ({ ok: true, messageId, sessionId: sessionId ?? NEW_SESSION }));
    resolveOpenClaw.mockResolvedValue(send);
    enqueue.mockResolvedValue("queued");
    supportsOwner.mockReturnValue(true);
    readStatus.mockResolvedValue("expired");
    journalRead.mockImplementation(FlowRunRepository.prototype.findFullByFlowIdStrict.bind(journalRepo));
    raw.exec("DELETE FROM flow_runs; DELETE FROM flow_events; DELETE FROM node_executions; DELETE FROM workflow_repair_release_records;");
  });

  function insertRun(fields: Partial<{
    status: string; inputJson: string | null; paramsJson: string | null; credentialsJson: string | null;
    botId: string | null; sessionId: string | null; sessionKey: string | null; env: string | null; tag: string | null; stateJson: string | null;
    triggeredBy: string | null;
  }> = {}) {
    const values = {
      status: "failed", inputJson: JSON.stringify({ command: "/workflow run test-workflow" }), paramsJson: null,
      credentialsJson: null, botId: "test-bot:owner", sessionId: ORIGINAL_SESSION, sessionKey: ORIGINAL_SESSION_KEY, env: null, tag: null, triggeredBy: null,
      stateJson: JSON.stringify({ workflowId: "test-workflow", originBotId: "test-bot:owner", originSessionId: ORIGINAL_SESSION, originSessionKey: ORIGINAL_SESSION_KEY }), ...fields,
    };
    raw.prepare(`INSERT INTO flow_runs (flow_id, workflow_id, status, input_json, params_json, credentials_json,
      origin_bot_id, origin_session_key, origin_session_id, env, tag, state_json, triggered_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`)
      .run("flow-1", "test-workflow", values.status, values.inputJson, values.paramsJson, values.credentialsJson,
        values.botId, values.sessionKey, values.sessionId, values.env, values.tag, values.stateJson, values.triggeredBy);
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

  it("requires run view for both fresh sends and keeps failed-node retry off the legacy intervention route", async () => {
    insertRun();
    insertNode();
    permissions.resolveRunViewScope.mockResolvedValue("deny");
    expect((await request("rerun", {}, "fresh")).status).toBe(403);
    const body = { nodeId: "node-1", expectedEpoch: 0 };
    const fresh = { ...body, retryDelivery: "new-session-message" };
    expect((await request("retry", fresh, "fresh")).status).toBe(403);
    expect((await request("retry", body, "fresh")).status).toBe(503);
    expect((await request("retry", fresh, "openclaw")).status).toBe(503);
    permissions.resolveRunViewScope.mockResolvedValue("all");
    raw.exec("INSERT INTO workflow_repair_release_records VALUES ('flow-1', 'trial_run')");
    expect(await request("retry", fresh, "fresh")).toEqual({ status: 409, body: { error: "not_eligible" } });
    expect(await request("rerun", {}, "fresh")).toEqual({ status: 409, body: { error: "not_eligible" } });
    const actions = async () => (await (await fetch(`${baseUrl}/fresh/flow-1/interventions`)).json()).availableInterventions;
    expect(await actions()).not.toContain("retry");
    const legacy = await fetch(`${baseUrl}/fresh/flow-1/intervene`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action: "retry", nodeId: "node-1" }),
    });
    expect(legacy.status).toBe(409);
    raw.exec("UPDATE flow_runs SET status = 'blocked'");
    expect(await actions()).toContain("retry");
    expect(resolveOpenClaw).not.toHaveBeenCalled();
    expect(send).not.toHaveBeenCalled();
  });

  const webRequest = { requestId: `web-retry-${randomUUID()}`, expectedEpoch: 0, nodeId: "node-1" };

  it.each([['historical non-chat', null], ['BCS-origin metadata', 'group:retry-fixture']] as const)(
    "queues a %s retry without requiring launch evidence or BaaS", async (_kind, sessionKey) => {
    insertRun({ sessionId: null, sessionKey, triggeredBy: "facade:test", paramsJson: '{"taskId":"fixture"}',
      stateJson: JSON.stringify({ workflowId: 'test-workflow', originBotId: 'test-bot:owner', originSessionKey: sessionKey }) });
    insertNode();
    const detail = await fetch(`${baseUrl}/mailbox/flow-1`).then(response => response.json());
    expect(detail).toMatchObject({ retryDelivery: "run-id-mailbox" });
    expect(detail).not.toHaveProperty("retrySourceBlocker");
    expect(journalRead).not.toHaveBeenCalled();
    expect(await request("retry", webRequest, "mailbox")).toEqual({ status: 202, body: {
      ok: true, outcome: "queued", flowId: "flow-1", nodeId: "node-1", requestId: webRequest.requestId,
    } });
    expect(enqueue).toHaveBeenCalledExactlyOnceWith({ ...webRequest, flowId: "flow-1", workflowId: "test-workflow",
      originBotId: "test-bot:owner", actorId: "owner" });
    expect(resolveOpenClaw).not.toHaveBeenCalled();
    expect(send).not.toHaveBeenCalled();
  });

  it("requires verified view as well as execute and never downgrades a mailbox request to chat", async () => {
    insertRun();
    insertNode();
    permissions.resolveRunViewScope.mockResolvedValue("deny");
    expect(await request("retry", webRequest, "mailbox")).toEqual({ status: 403, body: { error: "forbidden" } });
    expect(await fetch(`${baseUrl}/mailbox/flow-1`).then(response => response.json())).not.toHaveProperty("retryDelivery");
    permissions.resolveRunViewScope.mockResolvedValue("all");
    permissions.hasExecutePermission.mockResolvedValue(false);
    expect((await request("retry", webRequest, "mailbox")).status).toBe(403);
    expect(await request("retry", webRequest, "journaled")).toEqual({ status: 503, body: { error: "retry_protocol_unavailable" } });
    permissions.hasExecutePermission.mockResolvedValue(true);
    expect(await request("retry", { expectedEpoch: 0, nodeId: "node-1" }, "mailbox")).toEqual({
      status: 503, body: { error: "retry_protocol_unavailable" },
    });
    expect(enqueue).not.toHaveBeenCalled();
    expect(send).not.toHaveBeenCalled();
  });

  it("does not queue for a Bot without a scoped worker on this host", async () => {
    insertRun();
    insertNode();
    supportsOwner.mockReturnValue(false);
    const detail = await fetch(`${baseUrl}/mailbox/flow-1`).then(response => response.json());
    expect(detail).not.toHaveProperty('retryDelivery');
    expect(detail).toMatchObject({ retrySourceBlocker: 'unverified_launch' });
    expect(await request('retry', webRequest, 'mailbox')).toEqual({ status: 503, body: { error: 'retry_protocol_unavailable' } });
    expect(await request('retry', { nodeId: 'node-1', expectedEpoch: 0 }, 'mailbox')).toEqual({ status: 422, body: { error: 'invalid_source' } });
    expect(enqueue).not.toHaveBeenCalled();
    expect(send).not.toHaveBeenCalled();
  });

  it("returns private request status only to a verified operator with Run access", async () => {
    insertRun();
    const suffix = `/flow-1/retry/${webRequest.requestId}`;
    const response = await fetch(`${baseUrl}/mailbox${suffix}`);
    expect(response.status).toBe(200);
    expect(response.headers.get('cache-control')).toBe('private, no-store');
    expect(await response.json()).toEqual({ flowId: 'flow-1', requestId: webRequest.requestId, status: 'expired' });
    expect(readStatus).toHaveBeenCalledExactlyOnceWith({ flowId: 'flow-1', requestId: webRequest.requestId, actorId: 'owner',
      workflowId: 'test-workflow', originBotId: 'test-bot:owner' });
    permissions.resolveRunViewScope.mockResolvedValue('deny');
    expect((await fetch(`${baseUrl}/mailbox${suffix}`)).status).toBe(403);
    expect((await fetch(`${baseUrl}/api/runs${suffix}`, { headers: { Origin: 'https://untrusted.example' } })).status).toBe(403);
    expect(readStatus).toHaveBeenCalledTimes(1);
    expect(enqueue).not.toHaveBeenCalled();
    expect(send).not.toHaveBeenCalled();
  });

  it("does not report a stale or conflicting mailbox submission as queued", async () => {
    insertRun();
    insertNode();
    enqueue.mockResolvedValue("conflict");
    expect(await request("retry", webRequest, "mailbox")).toEqual({ status: 409, body: { error: "not_eligible" } });
    expect(send).not.toHaveBeenCalled();
  });

  it("explains a historical run without a journal before retry, and still rejects its POST", async () => {
    insertRun({ triggeredBy: "workflow", inputJson: '{"message":null,"fileCount":0}', paramsJson: '{"taskId":"fixture"}' });
    insertNode();
    const detail = await fetch(`${baseUrl}/journaled/flow-1`);
    expect(detail.status).toBe(200);
    expect(detail.headers.get("cache-control")).toBe("private, no-store");
    const body = await detail.json();
    expect(body).toMatchObject({ retrySourceBlocker: "unverified_launch", nodes: [{ node_id: "node-1", status: "failed" }] });
    expect(body.run).not.toHaveProperty("recovery_launch_origin_digest");
    expect(await request("retry", { nodeId: "node-1", expectedEpoch: 0 }, "journaled"))
      .toEqual({ status: 422, body: { error: "invalid_source" } });
    expect(resolveOpenClaw).not.toHaveBeenCalled();
    expect(send).not.toHaveBeenCalled();
  });

  it("does not block a corroborated managed route with authenticated launch evidence", async () => {
    insertRun();
    insertNode();
    const origin = captureRecoveryLaunchOrigin({ originBotId: "test-bot:owner", originSessionKey: ORIGINAL_SESSION_KEY,
      originSessionId: ORIGINAL_SESSION });
    const run = await flowRunRepo.findFullByFlowId("flow-1");
    expect(run).not.toBeNull();
    expect(origin).not.toBeNull();
    await insertRunRecoveryLaunchEvidence(db, run!, recoveryLaunchOriginDigest(origin!), journalKey);
    const detail = await fetch(`${baseUrl}/journaled/flow-1`);
    expect(detail.status).toBe(200);
    expect(await detail.json()).not.toHaveProperty("retrySourceBlocker");
    expect(journalRead).toHaveBeenCalledOnce();
    expect(resolveOpenClaw).not.toHaveBeenCalled();
    expect(send).not.toHaveBeenCalled();
  });

  it("does not inspect the recovery journal or show diagnostics without execute permission", async () => {
    insertRun();
    insertNode();
    permissions.hasExecutePermission.mockResolvedValue(false);
    const detail = await fetch(`${baseUrl}/journaled/flow-1`, { headers: { "x-user-id": "owner" } });
    expect(detail.status).toBe(200);
    expect(await detail.json()).not.toHaveProperty("retrySourceBlocker");
    expect(journalRead).not.toHaveBeenCalled();
    expect(resolveOpenClaw).not.toHaveBeenCalled();
  });

  it("does not show diagnostics to an executor without view access under the verified identity", async () => {
    insertRun();
    insertNode();
    permissions.resolveRunViewScope.mockResolvedValue({ bots: [{ botId: "test-bot", ownerId: "another-owner" }] });
    const detail = await fetch(`${baseUrl}/journaled/flow-1`, { headers: { "x-user-id": "another-owner" } });
    expect(detail.status).toBe(200);
    expect(await detail.json()).not.toHaveProperty("retrySourceBlocker");
    expect(permissions.resolveRunViewScope).toHaveBeenCalledWith("test-workflow", "owner");
    expect(journalRead).not.toHaveBeenCalled();
  });

  it.each([
    { label: "modern fanout", fields: { stateJson: JSON.stringify({ fanoutOrigin: { parentFlowId: "flow-parent" } }) } },
    { label: "legacy fanout", fields: { stateJson: JSON.stringify({ _fanoutIdentity: { parentFlowId: "flow-parent" }, _fanoutRevision: 1 }) } },
    { label: "legacy params snapshot", fields: { paramsJson: JSON.stringify({ _clawmind_state: { _fanoutRevision: 1 } }) } },
    { label: "only parent lineage", parent: "flow-parent" },
    { label: "only root lineage", root: "flow-root" },
  ])("does not check a child retry source without a subworkflow reader ($label)", async ({ fields, parent, root }) => {
    insertRun(fields);
    raw.prepare("UPDATE flow_runs SET parent_flow_id = ?, root_flow_id = ?").run(parent ?? null, root ?? null);
    insertNode();
    const detail = await fetch(`${baseUrl}/journaled/flow-1`);
    expect(detail.status).toBe(200);
    expect(await detail.json()).not.toHaveProperty("retrySourceBlocker");
    expect(journalRead).not.toHaveBeenCalled();
  });

  it("keeps detail readable and reports temporary unavailability when the journal read fails", async () => {
    insertRun();
    insertNode();
    journalRead.mockRejectedValueOnce(new Error("private storage details"));
    const detail = await fetch(`${baseUrl}/journaled/flow-1`);
    expect(detail.status).toBe(200);
    const body = await detail.json();
    expect(body.retrySourceBlocker).toBe("source_check_unavailable");
    expect(JSON.stringify(body)).not.toContain("private storage details");
    expect(resolveOpenClaw).not.toHaveBeenCalled();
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

  it.each([
    ["retry", ORIGINAL_SESSION_KEY, "/workflow retry --flowId flow-1 --node node-1"],
    ["rerun", null, "/workflow run test-workflow"],
  ] as const)("OpenClaw single %s reports only a send receipt", async (mode, sessionId, message) => {
    insertRun(); insertNode();
    const { status, body } = await request(mode, mode === "retry" ? { nodeId: "node-1", expectedEpoch: 0 } : {}, "openclaw");
    expect(status).toBe(200);
    expect(body).toEqual({ ok: true, outcome: "sent", flowId: "flow-1", requestId: expect.stringMatching(UUID),
      messageId: body.requestId, sessionId: sessionId ?? NEW_SESSION,
      ...(mode === "retry" ? { nodeId: "node-1" } : { newFlowId: null }) });
    expect(send).toHaveBeenCalledExactlyOnceWith({ botId: "test-bot:owner", lifecycleStage: undefined,
      sessionId, message, messageId: body.requestId, retryTransientErrors: false, requireExplicitAcknowledgement: true });
  });

  it.each(["retry", "rerun"] as const)("returns a redacted 409 for fresh %s only on the host's explicit pre-send refusal", async mode => {
    insertRun({ credentialsJson: JSON.stringify({ BOT_ID: "test-bot", OWNER_ID: "owner" }) }); insertNode();
    raw.exec("UPDATE flow_runs SET engine = 'openclaw'");
    const body = mode === "retry" ? { nodeId: "node-1", expectedEpoch: 0, retryDelivery: "new-session-message" } : {};
    const error = Object.assign(new RunRecoveryError("bot_run_unverified"), { message: "private Bot response" });
    const refusal = { status: 409, body: { error: "bot_run_unverified" } };
    resolveOpenClaw.mockRejectedValueOnce(error);
    expect(await request(mode, body, "fresh")).toEqual(refusal);
    expect(send).not.toHaveBeenCalled();

    // The resolver's final native check still precedes transport submission.
    resolveOpenClaw.mockResolvedValueOnce(vi.fn().mockRejectedValue(error));
    expect(await request(mode, body, "fresh")).toEqual(refusal);
    expect(send).not.toHaveBeenCalled();
    expect(raw.prepare("SELECT count(*) AS n FROM flow_events").get()).toEqual({ n: 0 });

    // An untrusted transport exception with the same code cannot prove non-delivery.
    send.mockRejectedValueOnce(Object.assign(new Error("private response"), { code: "bot_run_unverified" }));
    expect(await request(mode, body, "fresh")).toEqual({ status: 502, body: { error: "dispatch_uncertain", requestId: expect.stringMatching(UUID) } });
    expect(send).toHaveBeenCalledOnce();
  });

  it("does not send OpenClaw retry when the host cannot verify the original session", async () => {
    insertRun(); insertNode();
    resolveOpenClaw.mockRejectedValueOnce(new RunRecoveryError("original_session_unavailable"));
    expect(await request("retry", { nodeId: "node-1", expectedEpoch: 0 }, "openclaw"))
      .toEqual({ status: 409, body: { error: "original_session_unavailable" } });
    expect(send).not.toHaveBeenCalled();
  });

  it.each(["rerun", "retry"] as const)("does not report sent for OpenClaw %s with the wrong session in the receipt", async mode => {
    insertRun(); insertNode();
    send.mockImplementationOnce(async ({ messageId }) => ({ ok: true, messageId,
      sessionId: mode === "rerun" ? ORIGINAL_SESSION_KEY : NEW_SESSION }));
    expect(await request(mode, mode === "retry" ? { nodeId: "node-1", expectedEpoch: 0 } : {}, "openclaw"))
      .toEqual({ status: 502, body: { error: "dispatch_uncertain", requestId: expect.stringMatching(UUID) } });
    expect(send).toHaveBeenCalledOnce();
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
