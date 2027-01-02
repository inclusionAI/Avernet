import express from "express";
import { once } from "node:events";
import { expect, it, vi } from "vitest";
import { createRepairRouter } from "../repair-v2.js";
import { parseRepair, resolveRepair, repairTaskId } from "../../services/repair/repair-v2/intake.js";
import { recoveryLogWindow } from "../../services/repair/repair-v2/ticket.js";
import { parseRequest } from "../../services/repair/session-recovery/validation.js";
import type { RepairTask } from "../../services/repair/repair-v2/contracts.js";
import { RepairTaskService } from "../../services/repair/repair-v2/task-service.js";
import { RuntimeTaskError } from "../../services/repair/common/runtime-error.js";
import { issueAgentExecutionTicket } from "../../services/repair/common/agent-execution.js";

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
  expect(request).toMatchObject({ session_key: "", target: { engine: "OC" }, event_id: input.event_id, description: input.description });
  expect(request).not.toHaveProperty("ticket");
  expect(request).not.toHaveProperty("execution_level");
  expect(() => parseRequest(request)).toThrow();
  expect(recoveryLogWindow({ ...request, fault_at_ms: 4200000 }, 100000000)).toEqual({ from: 3300, to: 5100 });
  expect(recoveryLogWindow(request, 100000000)).toEqual({ from: 13600, to: 100000 });
});

it("maps flat service targets to the existing runtime identity without changing personal targets", async () => {
  const instance_id = "DEVICE-" + "b".repeat(32);
  const resolve = vi.fn().mockResolvedValue({ ...live, botType: "service" });
  const parse = (fields: object) => parseRepair({ ...input, target: { ...input.target, ...fields } }, "pre");
  for (const [fields, identity] of [
    [{ stage: "online" }, { stage: "online" }],
    [{ stage: "verify", release_version: "V12" }, { stage: "verify", version: "V12" }],
    [{ stage: "draft", release_version: "V12" }, { stage: "draft" }],
    [{ stage: "online", instance_id, release_version: "V12" }, { stage: "online", deviceUuid: instance_id, version: "V12" }],
  ] as const) {
    const { request } = await resolveRepair(parse(fields), { resolve }, monitoring, vi.fn());
    expect(resolve).toHaveBeenLastCalledWith(expect.objectContaining({ runtimeIdentity: identity }));
    expect(request.target.runtime_identity).toEqual(identity);
  }
  const parsed = parse({ stage: "online", instance_id });
  expect(parsed.inputDigest).toBe(parse({ instance_id, stage: "online" }).inputDigest);
  expect(parsed.inputDigest).not.toBe(parse({ stage: "online" }).inputDigest);
  expect(parsed.inputDigest).not.toBe(parse({ stage: "online", instance_id, release_version: "V12" }).inputDigest);
  await expect(resolveRepair(parsed, targets, monitoring, vi.fn())).rejects.toMatchObject({ status: 422 });
});

it.each(["draft", undefined])("uses the submitted version for idempotency with stage %s", async (stage) => {
  const parse = (release_version: string) =>
    parseRepair({ ...input, target: { ...input.target, stage, release_version } }, "pre");
  const first = parse("V7");
  expect(first.inputDigest).toBe(parse("V7").inputDigest);
  expect(first.inputDigest).not.toBe(parse("V8").inputDigest);
  const resolve = vi.fn().mockResolvedValue({ ...live, botType: "service" });
  const repairIncident = vi.fn().mockResolvedValue({
    target: { ...input.target, engine: "OC", runtime_identity: { STAGE: "draft" } },
  });
  const { request } = await resolveRepair(first, { resolve }, { repairIncident }, vi.fn());
  expect(request.target.runtime_identity).toEqual({ stage: "draft" });
});

it("rejects nested, unmapped and malformed service locators", async () => {
  for (const fields of [
    { runtime_identity: { STAGE: "online" } }, { STAGE: "online" }, { stage: "online", version: "V1" },
    { stage: "prod" }, { stage: null }, { stage: "online", instance_id: "wrong" },
    { stage: "online", release_version: "12" }, { release_version: "V12" },
  ]) {
    const body = { ...input, target: { ...input.target, ...fields } };
    const submit = async () => resolveRepair(parseRepair(body, "pre"), targets, monitoring, vi.fn());
    await expect(submit()).rejects.toMatchObject({ status: 422 });
  }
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
  for (const fields of [
    { stage: "verify" }, { stage: "online", release_version: "V4" }, { instance_id: "DEVICE-" + "b".repeat(32) },
  ]) {
    const stale = parseRepair({ ...input, target: { ...input.target, ...fields } }, "pre");
    await expect(resolveRepair(stale, { resolve }, { repairIncident }, lookup)).rejects.toMatchObject({ status: 409 });
  }
  const partial = parseRepair({ ...input, target: { ...input.target, instance_id: device } }, "pre");
  const matched = await resolveRepair(partial, { resolve }, { repairIncident }, lookup);
  expect(matched.request.target.runtime_identity).toEqual({ stage: "online", deviceUuid: device, version: "V5" });
});

async function listen(resolveSessionUrl?: () => string) {
  const parsed = parseRepair(input, "pre");
  const { request } = await resolveRepair(parsed, targets, monitoring, vi.fn());
  const taskId = repairTaskId(parsed.key);
  const stored = { request, taskId, controlPlaneEnvironment: "pre", timeline: [], version: 7,
    resultVersion: 3, status: "running", phase: "assess" } as unknown as RepairTask;
  const find = vi.fn().mockResolvedValue(stored);
  const findByKey = vi.fn().mockResolvedValue(null);
  const actor = { userId: "owner", isAdmin: false };
  const resolveActor = vi.fn().mockResolvedValue(actor);
  const agent = { verify: vi.fn().mockResolvedValue(stored), bootstrap: vi.fn().mockResolvedValue({ taskId }),
    report: vi.fn().mockResolvedValue({ ok: true }) };
  const tasks = new RepairTaskService(...[
    { find }, agent, {}, targets, "pre", monitoring, vi.fn(), 1000, { findByKey },
  ] as unknown as ConstructorParameters<typeof RepairTaskService>);
  const submit = vi.spyOn(tasks, "submit").mockResolvedValue({ task_id: taskId });
  const app = express().use("/api/insight/v1", createRepairRouter({
    plane: "pre", publicBaseUrl: "https://example.invalid", tasks, agent, resolveSessionUrl,
  } as unknown as Parameters<typeof createRepairRouter>[0], resolveActor));
  const server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  const url = "http://127.0.0.1:" + (server.address() as { port: number }).port + "/api/insight/v1/internal/monitoring/repairs";
  const post = (body = JSON.stringify(input), headers: Record<string, string> = {}) => fetch(url, {
    method: "POST", headers: { "content-type": "application/json", ...headers }, body,
  });
  const close = () => {
    server.closeAllConnections();
    server.close();
  };
  return { submit, find, findByKey, agent, actor, resolveActor, stored, taskId, post, url, close };
}

it("resolves the original session only for an authorized detail with a bound conversation", async () => {
  const sessionUrl = "https://chat.example.invalid/workspace/chat?session=original";
  const resolve = vi.fn(() => sessionUrl);
  const { stored, taskId, resolveActor, url, close } = await listen(resolve);
  try {
    const detail = url.replace("/internal/monitoring", "") + "/" + taskId;
    expect(await (await fetch(detail)).json()).not.toHaveProperty("sessionUrl");
    stored.request.session_key = "agent:main:session:original:user:other";
    resolveActor.mockResolvedValueOnce({ userId: "other", isAdmin: false });
    expect((await fetch(detail)).status).toBe(403);
    expect(resolve).not.toHaveBeenCalled();
    expect(await (await fetch(detail)).json()).toHaveProperty("sessionUrl", sessionUrl);
    expect(resolve).toHaveBeenCalledWith({
      botId: "bot", ownerId: "owner", sessionKey: stored.request.session_key, env: "prod",
    });
    expect(await (await fetch(url + "/" + taskId)).json()).not.toHaveProperty("sessionUrl");
  } finally {
    close();
  }
});

it("lets an administrator submit and poll without an allowlist", async () => {
  const { submit, findByKey, taskId, post, url, close, resolveActor } = await listen();
  try {
    resolveActor.mockResolvedValue({ userId: "admin", isAdmin: true });
    const response = await post();
    expect(response.status).toBe(202);
    expect(await response.json()).toEqual({ task_id: taskId, status: "accepted" });
    expect(taskId).toMatch(/^RR-[a-f0-9]{48}$/);
    expect(submit).toHaveBeenCalledWith(input, expect.any(AbortSignal));
    const result = await fetch(url + "/" + taskId);
    expect(result.status).toBe(200);
    const view = await result.json();
    expect(view).toMatchObject({ event_id: input.event_id, task_id: taskId, version: 3, outcome: "processing" });
    expect(view).not.toHaveProperty("request");
    expect(findByKey).not.toHaveBeenCalled();
    submit.mockRejectedValueOnce(new RuntimeTaskError(409, "repair_event_conflict", "同一事件内容冲突"));
    expect((await post(JSON.stringify({ ...input, description: "different" }))).status).toBe(409);
  } finally { close(); }
});

it("requires a verified user before dispatch or lookup, even for an idempotent request", async () => {
  const { submit, find, findByKey, resolveActor, taskId, url, post, close } = await listen();
  try {
    resolveActor.mockResolvedValue(null);
    const headers = { "x-user-id": "owner", "x-is-admin": "true" };
    expect((await post(undefined, headers)).status).toBe(401);
    expect((await fetch(url + "/" + taskId, { headers })).status).toBe(401);
    expect(find).not.toHaveBeenCalled();
    expect(findByKey).not.toHaveBeenCalled();
    expect(submit).not.toHaveBeenCalled();
  } finally { close(); }
});

it("admits exact allowlisted callers only for dispatch and the ticket view, and honors revocation", async () => {
  const { submit, findByKey, resolveActor, taskId, url, post, close } = await listen();
  try {
    const caller = { userId: "123456", isAdmin: false };
    resolveActor.mockResolvedValue(caller);
    const config_json = JSON.stringify({ user_ids: [caller.userId] });
    findByKey.mockResolvedValue({ enabled: 1, config_json });
    expect((await post()).status).toBe(202);
    expect(findByKey).toHaveBeenCalledWith("runtime_repair_api_allowlist");
    const result = url + "/" + taskId;
    const read = await fetch(result);
    expect(read.status).toBe(200);
    expect(await read.json()).not.toHaveProperty("request");
    const detail = result.replace("/internal/monitoring", "");
    expect((await fetch(detail)).status).toBe(403);
    for (const path of ["/decision", "/owner-requests/todo/confirm", "/terminate"]) {
      expect((await fetch(detail + path, { method: "POST", headers: { "content-type": "application/json" }, body: "{}" })).status).toBe(403);
    }
    expect(caller.isAdmin).toBe(false);
    for (const row of [
      null, { enabled: 0, config_json }, { enabled: 1, config_json: "{" },
      { enabled: 1, config_json: '{"user_ids":"123456"}' },
      { enabled: 1, config_json: '{"user_ids":["123456"],"unknown":true}' },
      { enabled: 1, config_json: '{"user_ids":["123456",123456]}' },
      { enabled: 1, config_json: '{"user_ids":["1234567"]}' },
    ]) {
      findByKey.mockResolvedValue(row);
      expect((await post()).status).toBe(403);
      const denied = await fetch(result);
      expect(denied.status).toBe(403);
      expect(await denied.text()).not.toContain(input.description);
    }
    expect(submit).toHaveBeenCalledOnce();
  } finally { close(); }
});

it("keeps owner reads independent of allowlist availability without allowing owner dispatch", async () => {
  const { submit, findByKey, taskId, url, post, close } = await listen();
  try {
    expect((await post()).status).toBe(403);
    findByKey.mockRejectedValue(new Error("configuration unavailable"));
    expect((await fetch(url + "/" + taskId)).status).toBe(200);
    expect((await post()).status).toBe(503);
    expect(submit).not.toHaveBeenCalled();
  } finally { close(); }
});

it("rejects unsupported encoding, oversized requests and malformed JSON before dispatch", async () => {
  const { submit, post, close } = await listen();
  try {
    expect((await post(undefined, { "content-encoding": "unsupported" })).status).toBe(415);
    expect((await post(undefined, { "content-type": "application/json; charset=iso-8859-1" })).status).toBe(415);
    expect((await post(JSON.stringify({ description: "x".repeat(128 * 1024) }))).status).toBe(413);
    expect((await post("{")).status).toBe(422);
    expect(submit).not.toHaveBeenCalled();
  } finally { close(); }
});

it("requires execution authorization independently of the web actor and ignores recovery hints", async () => {
  const { resolveActor, stored, taskId, agent, url, close } = await listen();
  try {
    const worker = url + "/" + taskId + "/executions/exec-test";
    expect((await fetch(worker + "/bootstrap")).status).toBe(401);
    expect(agent.verify).not.toHaveBeenCalled();
    const { ticket } = issueAgentExecutionTicket();
    const headers = { authorization: "Bearer " + ticket, "content-type": "application/json" };
    expect((await fetch(worker + "/bootstrap?assessment_hint=1", { headers })).status).toBe(200);
    expect(agent.verify).toHaveBeenCalledWith(taskId, "exec-test", ticket, true, true);
    expect(agent.bootstrap).toHaveBeenCalledWith(stored);
    expect((await fetch(worker + "/report", { headers, method: "POST", body: "[]" })).status).toBe(422);
    expect(agent.report).not.toHaveBeenCalled();
    expect(resolveActor).not.toHaveBeenCalled();
  } finally { close(); }
});

it("returns a read-only detail for a non-owner administrator", async () => {
  const { resolveActor, taskId, url, close } = await listen();
  const detail = url.replace("/internal/monitoring/repairs", "/repairs/") + taskId;
  try {
    resolveActor.mockResolvedValueOnce({ userId: "admin", isAdmin: true });
    expect(await (await fetch(detail)).json()).toMatchObject({ canOperate: false });
    expect(await (await fetch(detail)).json()).toMatchObject({ canOperate: true });
  } finally { close(); }
});

it("propagates the legacy retired 410 classification through the route error mapping", async () => {
  // `listen()` wires a real RepairTaskService; loadTask() classifies the legacy
  // `REPAIR-<uuid>` shape as 410 shape-based (no store lookup) on its own, so the
  // public detail route must surface that 410 through the error mapping.
  const { url, close } = await listen();
  try {
    const detail = url.replace("/internal/monitoring", "") + "/REPAIR-1a2b3c4d-5e6f-4a1b-8c2d-3e4f5a6b7c8d";
    const replied = await fetch(detail);
    expect(replied.status).toBe(410);
    expect(await replied.json()).toMatchObject({ error: "repair_legacy_task_gone" });
  } finally { close(); }
});
