import { expect, it, vi } from "vitest";
import { BaasRuntimeProvider } from "@avernet/clawweb-shared/server/services/bot-runtime";
import type { BotRuntime, ResolvedBotTarget } from "@avernet/clawweb-shared/server/services/bot-runtime";
import { TeclawModel } from "../agent-tools/teclaw-model.js";
import type { ExecutionTask, RecoveryPlan } from "../execution-contracts.js";
import { recoveryToolResult } from "../tool-result.js";
import { validatePlanTransport } from "../report-validation.js";
import { recoveryTargetSnapshot } from "../runtime-target.js";

function fixture() {
  const logical: ResolvedBotTarget = { environment: "prod", ownerId: "owner", botId: "bot",
    bindingId: "binding", deviceId: "BOT-1", activeEngine: "teclaw", provider: "baas" };
  const device = { ...logical, deviceUuid: "DEVICE-" + "a".repeat(32) };
  const task = { taskId: "task", request: { tc_fault_label: null, target: { env: "prod", entity_id: "owner", bot_id: "bot", engine: "TE" } },
    runtimeTarget: recoveryTargetSnapshot(logical), status: "running", phase: "apply", level: "automatic",
    plan: { digest: "approved", approvedAt: 1 }, execution: { executionId: "execution", leaseExpiresAt: 1000 } } as unknown as ExecutionTask;
  const config = { model_config: { max_output_tokens: 8192 }, other: { nested: true } };
  const request = vi.fn<BotRuntime["request"]>().mockImplementation(async () => ({ status: 200, body: JSON.stringify(config) }));
  const pin = vi.fn(async () => device);
  const backup = vi.fn(async () => "a".repeat(25) + "13800000000" + "b".repeat(28));
  const model = new TeclawModel({ request }, { resolve: async () => logical, resolveTeclawDevice: pin }, backup);
  const dispatched = vi.fn();
  async function approved() {
    const { configRevision } = await model.inspect(task);
    expect(configRevision).toMatch(/^[a-f0-9]{8}(?:-[a-f0-9]{8}){7}$/);
    expect(recoveryToolResult("runtime_inspect", { configRevision })).toEqual({ configRevision });
    return (to = 16384) => model.increase(task, { operation: "model.output_limit", target: configRevision, from: 8192, to },
      async () => task, () => 10000, dispatched);
  }
  return { model, task, device, pin, backup, request, config, dispatched, approved };
}

it("does not supply a selected model and verifies every field after upload", async () => {
  const f = fixture(), apply = await f.approved();
  const updated = { ...f.config, model_config: { max_output_tokens: 16384 } };
  f.request.mockImplementation(async input => input.upload ? { status: 200, body: { success: true } } :
    { status: 200, body: JSON.stringify(f.dispatched.mock.calls.length ? { ...updated, other: {} } : f.config) });
  const receipt = await apply();
  expect(recoveryToolResult("apply_action", receipt)).toMatchObject({ status: "unknown", backupSha256: receipt.backupSha256 });
  expect(receipt.backupSha256.replaceAll("-", "")).toBe(await f.backup.mock.results[0].value);
  expect(f.backup).toHaveBeenCalledWith("task", JSON.stringify(f.config));
  expect(f.request.mock.calls.map(([input]) => input.upload?.content).filter(Boolean)).toEqual([JSON.stringify(updated)]);
});

it.each(["device", "config", "backup", "lease"])("does not dispatch after a %s change", async change => {
  const f = fixture(), apply = await f.approved();
  if (change === "device") f.pin.mockResolvedValue({ ...f.device, deviceUuid: "DEVICE-" + "b".repeat(32) });
  if (change === "config") f.backup.mockImplementation(async () => { f.config.other.nested = false; return "backup"; });
  if (change === "backup") f.backup.mockRejectedValue(new Error("backup unavailable"));
  if (change === "lease") f.task.execution!.leaseExpiresAt = 1;
  await expect(apply()).rejects.toThrow();
  expect(f.dispatched).not.toHaveBeenCalled();
  expect(f.request.mock.calls.every(([input]) => !input.upload)).toBe(true);
});

it.each([{}, { data: {}, model_config: {} }, { model_config: [], selected_model: "a" },
  { model_config: {}, nested: ["***"] }, { model_config: {}, nested: [Number.MAX_SAFE_INTEGER + 1] },
  { model_config: { max_output_tokens: -1 } }])("rejects incomplete or lossy configuration %j", async body => {
  const f = fixture();
  f.request.mockResolvedValue({ status: 200, body: JSON.stringify(body) });
  await expect(f.model.inspect(f.task)).rejects.toMatchObject({ status: 422 });
});

it("refuses an upload that would silently supply a DingTalk reply or combine account settings", async () => {
  const f = fixture(), apply = await f.approved();
  const read = (accounts: object[]) => f.request.mockResolvedValue({ status: 200,
    body: JSON.stringify({ ...f.config, channels: { dingding: { accounts } } }) });
  const account = { client_id: "a", response_message: null };
  read([{ client_id: "a" }]);
  await expect(apply()).rejects.toMatchObject({ code: "unsafe_teclaw_config" });
  read([account, { client_id: "a", response_message: "other" }]);
  await expect(f.model.inspect(f.task)).rejects.toMatchObject({ code: "unsafe_teclaw_config" });
  read([account]);
  await expect(f.model.inspect(f.task)).resolves.toMatchObject({ outputLimit: 8192 });
  expect(f.request.mock.calls.every(([input]) => !input.upload)).toBe(true);
  expect(f.backup).not.toHaveBeenCalled();
});

it("rejects output changes for other engines and full Repair before approval", () => {
  const { task } = fixture();
  const plan = { actions: [{ operationScope: { operation: "model.output_limit", target: Array(8).fill("aaaaaaaa").join("-"), from: 8192, to: 16384 } }] } as RecoveryPlan;
  expect(() => validatePlanTransport(task, plan)).not.toThrow();
  const fullRepair = { ...task, request: { ...task.request, description: "repair", inputDigest: "digest" } };
  Reflect.deleteProperty(fullRepair.request, "tc_fault_label");
  expect(() => validatePlanTransport(fullRepair, plan)).toThrow();
  task.request.target.engine = "OC";
  expect(() => validatePlanTransport(task, plan)).toThrow();
});

it("detects a lossy decimal before writing through the real BaaS HTTP response path", async () => {
  const f = fixture();
  const provider = new BaasRuntimeProvider({ commandTenant: "test",
    environments: { prod: { baseUrl: "https://baas.example.test", apiKey: "test-key" } } } as any);
  const fetchMock = vi.fn()
    .mockResolvedValueOnce(Response.json({ code: 0, data: { http_url: "https://proxy.example.test/api/v1/file/read", token: "fixture" } }))
    .mockResolvedValueOnce(new Response('{"model_config":{},"other":0.1234567890123456789}'));
  vi.stubGlobal("fetch", fetchMock);
  try {
    f.request.mockImplementation(input => provider.request({ ...input, target: f.device }));
    await expect(f.model.inspect(f.task)).rejects.toMatchObject({ code: "unsafe_teclaw_config" });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(fetchMock.mock.calls[0][0]).toContain("device_uuid=" + f.device.deviceUuid);
    expect(fetchMock.mock.calls[0][0]).not.toContain("device_affinity");
    expect(f.backup).not.toHaveBeenCalled();
  } finally { vi.unstubAllGlobals(); }
});
