// @vitest-environment node
import express from "express";
import { once } from "node:events";
import { randomUUID } from "node:crypto";
import { issueAgentExecutionTicket } from "../../services/repair/common/agent-execution.js";
import { SessionRecoveryError } from "../../services/repair/session-recovery/errors.js";
import { expect, it, vi } from "vitest";
import { createSessionRecoveryRouter } from "../session-recovery.js";
import { logRepairEvent } from "../../services/repair/common/logging.js";
vi.mock("../../services/repair/common/logging.js", async importOriginal => ({
  ...await importOriginal<typeof import("../../services/repair/common/logging.js")>(), logRepairEvent: vi.fn(),
}));

it("logs a redacted creation failure while keeping the HTTP response generic", async () => {
  const fixtureValue = ["recovery", "fixture", "private", "credential", "123456"].join("-");
  const log = vi.mocked(logRepairEvent).mockClear();
  const service = { create: vi.fn().mockRejectedValue(new Error(`OSS PutObject failed: Authorization: Bearer ${fixtureValue}`)) };
  const app = express(); app.use(createSessionRecoveryRouter({ service: service as never }));
  const server = await new Promise<ReturnType<typeof app.listen>>(resolve => { const opened = app.listen(0, "127.0.0.1", () => resolve(opened)); });
  try {
    const response = await fetch(`http://127.0.0.1:${(server.address() as { port: number }).port}/internal/monitoring/session-recoveries`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ event_id: "event-fixture" }),
    });
    expect(response.status).toBe(503);
    const body = await response.json();
    expect(body.error).toBe("recovery_unavailable");
    expect(JSON.stringify(body)).not.toContain("OSS PutObject");
    expect(log).toHaveBeenCalledOnce();
    const record = log.mock.calls[0][3]!;
    expect(record).toMatchObject({ operation: "POST /internal/monitoring/session-recoveries" });
    expect(record.reason).toContain("OSS PutObject failed");
    expect(record.reason).not.toContain(fixtureValue);
  } finally { server.closeAllConnections(); await new Promise<void>(resolve => server.close(() => resolve())); log.mockClear(); }
});

it("counts an unavailable recovery service at the creation entry point", async () => {
  const output = vi.mocked(logRepairEvent).mockClear();
  const error = vi.spyOn(console, "error").mockImplementation(() => {});
  const app = express(); app.use(createSessionRecoveryRouter());
  const server = await new Promise<ReturnType<typeof app.listen>>(resolve => { const opened = app.listen(0, "127.0.0.1", () => resolve(opened)); });
  try {
    const request = { event_id: "event-fixture", tc_fault_label: null, delivery_key: "delivery-1", diagnosis: "任务受阻",
      target: { entity_id: "owner", bot_id: "default", env: "prod", engine: "OC" }, session_key: "agent:main:session:original" };
    const response = await fetch(`http://127.0.0.1:${(server.address() as { port: number }).port}/internal/monitoring/session-recoveries`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request),
    });
    expect(response.status).toBe(503);
    for (const body of [{}, { ...request, execution_level: "debug" }, { ...request, execution_level: "invalid" }]) {
      const rejected = await fetch(`http://127.0.0.1:${(server.address() as { port: number }).port}/internal/monitoring/session-recoveries`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      });
      expect(rejected.status).toBe(503); // Keep the existing unavailable-service HTTP contract.
    }
    const events = output.mock.calls.map(([_scope, job, event, fields]) => ({ job, event, ...fields }));
    expect(events.filter(event => event.event === "CREATE_FAILED")).toEqual([expect.objectContaining({ errorCode: "recovery_not_ready", ownerId: "owner", pool: "unknown", count: 1 })]);
  } finally {
    server.closeAllConnections(); await new Promise<void>(resolve => server.close(() => resolve()));
    output.mockClear(); error.mockRestore();
  }
});

it("limits failed bootstrap authentication before verification without charging completed reads or heartbeats", async () => {
  const agent = {
    verify: vi.fn().mockResolvedValue({}),
    bootstrap: vi.fn().mockResolvedValue({ task: { phase: "assess" } }),
    heartbeat: vi.fn().mockResolvedValue({ state: "running" }),
  };
  const app = express();
  app.set("trust proxy", true);
  app.use(createSessionRecoveryRouter({ service: {} as never, agent: agent as never }));
  const server = app.listen(0, "127.0.0.1");
  try {
    await once(server, "listening");
    const root = `http://127.0.0.1:${(server.address() as { port: number }).port}/internal/monitoring/session-recoveries`;
    const base = `${root}/task/executions/exec-${randomUUID()}`;
    const other = `${root}/other/executions/exec-${randomUUID()}`;
    const headers = { Authorization: `Bearer ${issueAgentExecutionTicket().ticket}` };
    const read = async (path: string, requestHeaders: Record<string, string>) => {
      const response = await fetch(base + path, { headers: requestHeaders });
      await response.text();
      return response.status;
    };
    for (let i = 0; i < 120; i++) expect(await read("/bootstrap", {})).toBe(401);
    expect((await fetch(other + "/bootstrap")).status).toBe(429);
    for (let i = 0; i < 121; i++) expect(await read("/bootstrap", headers)).toBe(200);
    agent.verify.mockRejectedValue(new SessionRecoveryError(401, "recovery_execution_conflict", "expired"));
    for (let i = 0; i < 120; i++) {
      expect(await read("/bootstrap", { ...headers, "X-Forwarded-For": `192.0.2.${i + 1}` })).toBe(401);
    }
    const limited = await fetch(base + "/bootstrap?assessment_hint=1", { headers });
    expect(limited.status).toBe(429);
    expect(limited.headers.get("retry-after")).toBeTruthy();
    expect(limited.headers.get("cache-control")).toContain("no-store");
    expect(await limited.json()).toMatchObject({ error: "recovery_bootstrap_rate_limited" });
    expect(agent.verify).toHaveBeenCalledTimes(241);
    expect(agent.bootstrap).toHaveBeenCalledTimes(121);
    // A different execution behind the same proxy still needs its final control read.
    agent.verify.mockResolvedValue({});
    agent.bootstrap.mockResolvedValue({ task: { execution: { state: "ended" } } });
    const otherHeaders = { Authorization: `Bearer ${issueAgentExecutionTicket().ticket}` };
    await Promise.all(Array.from({ length: 8 }, async () => {
      const response = await fetch(other + "/bootstrap", { headers: otherHeaders });
      expect(response.status).toBe(200);
      expect(await response.json()).toMatchObject({ task: { execution: { state: "ended" } } });
    }));
    expect(await read("/bootstrap", headers)).toBe(429);
    const heartbeat = await fetch(base + "/heartbeat", { method: "POST", headers });
    expect(heartbeat.status).toBe(200);
    expect(await heartbeat.json()).toEqual({ state: "running" });
  } finally {
    server.closeAllConnections();
    await new Promise<void>(resolve => server.close(() => resolve()));
  }
});

it("bounds rejected bootstrap reads across execution IDs while established clients still authenticate on closeout", async () => {
  const exec = `exec-${randomUUID()}`;
  const ticket = issueAgentExecutionTicket().ticket;
  const headers = { Authorization: `Bearer ${ticket}` };
  const agent = {
    verify: vi.fn(async (taskId: string, executionId: string, value: string) => {
      if (taskId === "current" && executionId === exec && value === ticket) return {};
      throw new SessionRecoveryError(401, "recovery_execution_conflict", "invalid");
    }),
    bootstrap: vi.fn().mockResolvedValue({ task: { phase: "assess" } }),
  };
  const app = express().use(createSessionRecoveryRouter({ service: {} as never, agent: agent as never }));
  const server = app.listen(0, "127.0.0.1");
  try {
    await once(server, "listening");
    const root = `http://127.0.0.1:${(server.address() as { port: number }).port}/internal/monitoring/session-recoveries`;
    const read = async (id: string, auth = headers, task = "current") => {
      const response = await fetch(`${root}/${task}/executions/${id}/bootstrap`, { headers: auth });
      await response.text();
      return response.status;
    };
    expect(await read(exec)).toBe(200);
    const invalid = { Authorization: `Bearer ${issueAgentExecutionTicket().ticket}` };
    for (let i = 0; i < 600; i++) expect(await read(`exec-${randomUUID()}`, invalid)).toBe(401);
    expect(await read(`exec-${randomUUID()}`, invalid)).toBe(429);
    expect(await read(exec, invalid)).toBe(429);
    expect(await read(exec, headers, "different")).toBe(429);
    expect(agent.verify).toHaveBeenCalledTimes(601);
    agent.bootstrap.mockResolvedValue({ task: { execution: { state: "ended" } } });
    expect(await read(exec)).toBe(200);
    expect(agent.verify).toHaveBeenCalledTimes(602);
    agent.verify.mockRejectedValue(new SessionRecoveryError(401, "recovery_execution_conflict", "revoked"));
    expect(await read(exec)).toBe(401);
    expect(await read(exec)).toBe(429);
    expect(agent.bootstrap).toHaveBeenCalledTimes(2);
  } finally {
    server.closeAllConnections();
    await new Promise<void>(resolve => server.close(() => resolve()));
  }
});


it("keeps recovery routes isolated and passes assessment hints only on bootstrap", async () => {
  const task = { taskId: "SR-task" };
  const agent = { verify: vi.fn().mockResolvedValue(task), bootstrap: vi.fn().mockResolvedValue({ task }),
    report: vi.fn().mockResolvedValue({ ok: true }) };
  const app = express().use(createSessionRecoveryRouter({ service: {} as never, agent: agent as never }));
  const server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  try {
    const origin = "http://127.0.0.1:" + (server.address() as { port: number }).port;
    const path = "/SR-task/executions/exec-test";
    const base = origin + "/internal/monitoring/session-recoveries" + path;
    const { ticket } = issueAgentExecutionTicket();
    const headers = { authorization: "Bearer " + ticket, "Content-Type": "application/json" };
    expect((await fetch(origin + "/internal/monitoring/repairs" + path + "/bootstrap", { headers })).status).toBe(404);
    expect((await fetch(origin + "/monitoring/session-recoveries/SR-task/reconcile-write", { method: "POST" })).status).toBe(404);
    expect(agent.verify).not.toHaveBeenCalled();
    expect((await fetch(base + "/bootstrap?assessment_hint=1", { headers })).status).toBe(200);
    expect(agent.verify).toHaveBeenCalledWith("SR-task", "exec-test", ticket, true, true);
    expect(agent.bootstrap).toHaveBeenLastCalledWith(task, true, false);
    expect((await fetch(base + "/bootstrap", { headers })).status).toBe(200);
    expect(agent.bootstrap).toHaveBeenLastCalledWith(task, false, false);
    expect((await fetch(base + "/bootstrap?assessment_hint=1&plan_candidates=1", { headers })).status).toBe(200);
    expect(agent.bootstrap).toHaveBeenLastCalledWith(task, true, true);
    expect((await fetch(base + "/report", { method: "POST", headers, body: "{}" })).status).toBe(200);
    expect(agent.verify).toHaveBeenLastCalledWith("SR-task", "exec-test", ticket, false, false);
    expect(agent.report).toHaveBeenCalledWith(task, {});
  } finally {
    server.closeAllConnections();
    await new Promise<void>(resolve => server.close(() => resolve()));
  }
});
