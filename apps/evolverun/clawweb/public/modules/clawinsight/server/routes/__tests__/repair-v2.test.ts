import express from "express";
import { once } from "node:events";
import { expect, it, vi } from "vitest";
import { createSessionRecoveryRouter } from "../session-recovery.js";
import { createRepairRouter } from "../repair-v2.js";
import { parseRepair, resolveRepair, repairTaskId } from "../../services/repair/repair-v2/intake.js";
import { recoveryLogWindow } from "../../services/repair/repair-v2/ticket.js";
import { parseRequest } from "../../services/repair/session-recovery/validation.js";
import type { RecoveryStoredTask } from "../../services/repair/session-recovery/task-contracts.js";

const input = { event_id: "event-1", description: "无法查询", target: { bot_id: "bot", entity_id: "owner", env: "prod" } };
const live = { environment: "prod" as const, ownerId: "owner", botId: "bot", activeEngine: "openclaw",
  provider: "baas", deviceId: "device", bindingId: "binding", botType: "personal" };
const targets = { resolve: async () => live };
const monitoring = { repairIncident: async () => undefined };

it("rejects execution, target and routing overrides and leaves ordinary recovery strict", async () => {
  for (const key of ["caller", "ticketId", "execution_level", "callbackUrl", "command", "session_key", "appId"]) {
    expect(() => parseRepair({ ...input, [key]: "override" }, "pre")).toThrow();
  }
  expect(() => parseRepair({ ...input, target: { ...input.target, engine: "TE" } }, "pre")).toThrow();
  const lookup = vi.fn();
  const { request } = await resolveRepair(parseRepair(input, "pre"), targets, monitoring, lookup);
  expect(lookup).not.toHaveBeenCalled();
  expect(request).toMatchObject({ session_key: "", target: { engine: "OC" }, execution_level: "approval" });
  const { ticket: _ticket, ...ordinary } = request;
  expect(() => parseRequest(ordinary)).toThrow();
  expect(recoveryLogWindow({ ...request, fault_at_ms: 4200000 }, 100000000)).toEqual({ from: 3300, to: 5100 });
  expect(recoveryLogWindow(ordinary, 100000000)).toEqual({ from: 13600, to: 100000 });
});

it("resolves a scoped conversation and rejects missing or inconsistent locators", async () => {
  const parsed = parseRepair({ ...input, trace_id: "trace", session_id: "sid" }, "prod");
  const lookup = vi.fn().mockResolvedValue({ sessionKey: "agent:main:abc", sessionId: "sid" });
  const { request } = await resolveRepair(parsed, targets, monitoring, lookup);
  expect(request).toMatchObject({ session_key: "agent:main:abc", session_id: "sid", trace_id: "trace" });
  for (const result of [undefined, { sessionKey: "agent:main:other", sessionId: "wrong" }]) {
    lookup.mockResolvedValueOnce(result);
    await expect(resolveRepair(parsed, targets, monitoring, lookup)).rejects.toMatchObject({ status: 409 });
  }
});

it("uses the trusted monitoring locator and checks identity, stage and version", async () => {
  const device = "DEVICE-" + "a".repeat(32);
  const resolve = vi.fn().mockResolvedValue({ ...live, botType: "service" });
  const repairIncident = vi.fn().mockResolvedValue({ target: { ...input.target, engine: "OC",
    runtime_identity: { STAGE: "online", CLIENT_ID: device, VERSION: "V5" } }, sessionKey: "agent:main:a" });
  const lookup = vi.fn();
  const { request } = await resolveRepair(parseRepair(input, "pre"), { resolve }, { repairIncident }, lookup);
  expect(request.target.runtime_identity).toEqual({ stage: "online", deviceUuid: device, version: "V5" });
  expect(lookup).not.toHaveBeenCalled();
  await expect(resolveRepair(parseRepair(input, "pre"), { resolve }, monitoring, lookup)).rejects.toMatchObject({ status: 422 });
  const extra = parseRepair({ ...input, session_id: "sid" }, "pre");
  lookup.mockResolvedValueOnce({ sessionKey: "agent:main:other", sessionId: "sid" });
  await expect(resolveRepair(extra, { resolve }, { repairIncident }, lookup)).rejects.toMatchObject({ status: 409 });
  lookup.mockResolvedValueOnce({ sessionKey: "agent:main:a", sessionId: "sid" });
  await expect(resolveRepair(extra, { resolve }, { repairIncident }, lookup)).resolves.toMatchObject({ request: { session_id: "sid" } });
  repairIncident.mockResolvedValueOnce(null);
  await expect(resolveRepair(extra, { resolve }, { repairIncident }, lookup)).rejects.toMatchObject({ status: 409 });
  const stale = parseRepair({ ...input, target: { ...input.target, runtime_identity: { STAGE: "online", VERSION: "V4" } } }, "pre");
  await expect(resolveRepair(stale, { resolve }, { repairIncident }, lookup)).rejects.toMatchObject({ status: 409 });
});

it("accepts internal requests once, handles retry after target changes and scopes reads by control plane", async () => {
  let saved: RecoveryStoredTask | null = null;
  const submit = vi.fn(async (parsed: ReturnType<typeof parseRepair>) => {
    const { request } = await resolveRepair(parsed, targets, monitoring, vi.fn());
    const taskId = repairTaskId(parsed.key);
    saved = { request, taskId, controlPlaneEnvironment: "pre", timeline: [], version: 1, status: "running", phase: "assess" } as unknown as RecoveryStoredTask;
    return { task_id: taskId };
  });
  const detail = vi.fn(async () => saved!);
  const app = express().use(createRepairRouter({ publicBaseUrl: "https://example.invalid",
    plane: "pre", find: async () => saved, submit }, detail));
  const server = app.listen(0, "127.0.0.1");
  try {
    await once(server, "listening");
    const url = "http://127.0.0.1:" + (server.address() as { port: number }).port;
    const post = (body = input) => fetch(url, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
    const response = await post();
    expect(response.status).toBe(202);
    const ack = await response.json();
    expect(ack).toEqual({ task_id: expect.stringMatching(/^SR-/), status: "accepted" });
    expect(await (await post()).json()).toEqual(ack);
    expect((await post({ ...input, description: "different" })).status).toBe(409);
    expect(submit).toHaveBeenCalledTimes(1);
    const result = await (await fetch(url + "/" + ack.task_id)).json();
    expect(result).toMatchObject({ event_id: "event-1", outcome: "processing" });
    expect(result).not.toHaveProperty("request");
    expect(detail).toHaveBeenCalledOnce();
    Object.assign(saved!, { controlPlaneEnvironment: "prod" });
    expect((await fetch(url + "/" + ack.task_id)).status).toBe(404);
  } finally { server.close(); }
});

it("rejects unsupported repair encodings before lookup or dispatch", async () => {
  const find = vi.fn(), submit = vi.fn();
  const app = express().use(createSessionRecoveryRouter({
    service: { create: vi.fn() }, repair: { plane: "pre", publicBaseUrl: "https://example.invalid", find, submit },
  }));
  const server = app.listen(0, "127.0.0.1");
  try {
    await once(server, "listening");
    const url = "http://127.0.0.1:" + (server.address() as { port: number }).port + "/internal/monitoring/repairs";
    const post = (headers: Record<string, string>) => fetch(url, { method: "POST", headers, body: JSON.stringify(input) });
    const encoding = await post({ "content-type": "application/json", "content-encoding": "unsupported" });
    const charset = await post({ "content-type": "application/json; charset=iso-8859-1" });
    expect([encoding.status, charset.status]).toEqual([415, 415]);
    expect(find).not.toHaveBeenCalled();
    expect(submit).not.toHaveBeenCalled();
  } finally { server.close(); }
});
