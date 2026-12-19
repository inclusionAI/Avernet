import { parseLegacyRecoveryAllowlist } from '../../repair/session-recovery/legacy-configuration.js';
import { beforeEach, describe, expect, it, vi } from "vitest";
import { DIAGNOSIS_VERSION, DIAGNOSIS_V3_VERSION, DIAGNOSIS_V4_VERSION, type DiagnosisEvent, type MonitoringTarget } from "../contracts.js";
import { createMonitoringRecoveryTrigger } from "../session-recovery-trigger.js";
import { SessionRecoveryError } from "../../repair/session-recovery/errors.js";

import { runtimeIdentity } from "./runtime-identity-fixture.js";
import { logRepairEvent } from "../../repair/common/logging.js";
vi.mock("../../repair/common/logging.js", async importOriginal => ({
  ...await importOriginal<typeof import("../../repair/common/logging.js")>(), logRepairEvent: vi.fn(),
}));
const bot = { bot_id: "default", entity_id: "001234", env: "prod" };
const event: DiagnosisEvent = {
  schemaVersion: DIAGNOSIS_V4_VERSION, runtimeIdentity: { ...runtimeIdentity, OWNER_ID: bot.entity_id }, eventId: "event-1", diagnosisId: "event-1", botId: "default",
  entityId: "001234", env: "prod", engine: "OC", sessionKey: "agent:main:session:original",
  sessionId: "physical-session", traceId: null, occurredAt: null, diagnosedAt: "2026-10-15T00:00:00.000Z",
  decision: "ALERT", tcFaultLabel: "TC.MCP.PERMISSION", confidence: 0.2,
  businessProblemCategory: null, businessProblemSubtype: null,
  businessDiagnosis: "用户需要读取文档，但尚未取得正文。", systemDiagnosis: "文档访问被拒绝。",
  handlerName: "NOT_COMPLETED", humanIntervention: false,
};
function setup() {
  const config = { find: vi.fn(async (t: MonitoringTarget) => t.botId === bot.bot_id && t.entityId === bot.entity_id && t.env === bot.env
    ? { ...t, diagnosisEnabled: true, recoveryEnabled: true, configJson: '{}', version: 1 } : null) };
  const service = { create: vi.fn().mockResolvedValue({ event_id: event.eventId, delivery_key: "receipt", status: "accepted" }) };
  return { config, service, trigger: createMonitoringRecoveryTrigger({ config, service }) };
}
beforeEach(() => { vi.restoreAllMocks(); });

describe("monitoring automatic recovery", () => {
  it.each(["OC", "TE"] as const)("maps %s diagnostics to the existing approval flow without inferring a location", async engine => {
    const { config, service, trigger } = setup();
    await trigger.trigger({ ...event, engine });
    expect(config.find).not.toHaveBeenCalled(); // Admission belongs to the recovery service.
    const [request, actor] = service.create.mock.calls[0];
    expect(request).toEqual({
      event_id: event.eventId, tc_fault_label: event.tcFaultLabel, target: { ...bot, engine, ...(engine === "OC" ? { runtime_identity: {
        stage: "online", deviceUuid: runtimeIdentity.CLIENT_ID, version: "V16",
      } } : {}) },
      session_key: event.sessionKey, session_id: event.sessionId, delivery_key: expect.any(String),
      diagnosed_at_ms: Date.parse(event.diagnosedAt),
      diagnosis: `业务诊断：${event.businessDiagnosis}\n系统诊断：${event.systemDiagnosis}`,
    });
    expect(actor).toEqual({ userId: "001234", isAdmin: false });
    expect(request).not.toHaveProperty("error_location");
    expect(request).not.toHaveProperty("execution_level");
  });

  it("keeps the diagnostic trace ID distinct from the session identifiers", async () => {
    const { service, trigger } = setup();
    const occurredAt = "2026-10-14T23:41:15.000Z";
    await trigger.trigger({ ...event, engine: "TE", traceId: "failing-turn", occurredAt });
    expect(service.create).toHaveBeenCalledWith(expect.objectContaining({
      trace_id: "failing-turn", session_key: event.sessionKey, session_id: event.sessionId,
      fault_at_ms: Date.parse(occurredAt), diagnosed_at_ms: Date.parse(event.diagnosedAt),
    }), expect.any(Object));
  });

  it("passes the observed OpenClaw fault time even when the diagnostic has no trace ID", async () => {
    const { service, trigger } = setup();
    const occurredAt = "2026-10-14T23:41:15.000Z";
    await trigger.trigger({ ...event, occurredAt });
    const [request] = service.create.mock.calls[0];
    expect(request.fault_at_ms).toBe(Date.parse(occurredAt));
    expect(request).not.toHaveProperty("trace_id");
  });

  it.each([
    { decision: "PASS" }, { decision: "UNRESOLVED" },
    { handlerName: "COMPLETED" }, { handlerName: null },
    { decision: "PASS", handlerName: "COMPLETED", tcFaultLabel: null, confidence: null },
    { tcFaultLabel: "TC.FAKE.CODE" },
    { tcFaultLabel: null }, { schemaVersion: DIAGNOSIS_VERSION }, { schemaVersion: DIAGNOSIS_V3_VERSION },
  ])("does not trigger for an ineligible diagnostic %j", async patch => {
    const { config, service, trigger } = setup();
    await trigger.trigger({ ...event, ...patch } as DiagnosisEvent);
    expect(config.find).not.toHaveBeenCalled();
    expect(service.create).not.toHaveBeenCalled();
  });

  it.each([false, true])("skips completed tasks with a TC label even on retry (correction=%s)", async humanIntervention => {
    const { service, trigger } = setup();
    const completed = { ...event, decision: "PASS" as const, handlerName: "COMPLETED" as const, humanIntervention };
    const output = vi.mocked(logRepairEvent).mockClear();
    await trigger.trigger(completed);
    await trigger.trigger(completed);
    expect(service.create).not.toHaveBeenCalled();
    expect(output).toHaveBeenCalledWith("session-recovery", "session_recovery_trigger", "skipped",
      expect.objectContaining({ eventId: event.eventId, policyVersion: "recovery-eligibility/v4", reason: "task_completed" }));
  });

  it.each([
    { decision: "PASS", tcFaultLabel: null, confidence: null },
    { decision: "PASS", tcFaultLabel: null, confidence: null, humanIntervention: true },
    { humanIntervention: true },
  ])("passes incomplete diagnostics through the real recovery request parser %j", async patch => {
    const { config, service, trigger } = setup();
    const eligible = { ...event, ...patch } as DiagnosisEvent;
    await trigger.trigger(eligible);
    expect(service.create).toHaveBeenCalledTimes(1);
    expect(service.create.mock.calls[0][0].tc_fault_label).toBe(eligible.tcFaultLabel);
    const first = service.create.mock.calls[0];
    await trigger.trigger(eligible);
    expect(service.create.mock.calls[1]).toEqual(first); // Stable downstream idempotency input.
    service.create.mockRejectedValueOnce(new SessionRecoveryError(403, "recovery_disabled", "disabled"));
    await trigger.trigger(eligible);
    await trigger.trigger({ ...eligible, runtimeIdentity: null });
    expect(service.create).toHaveBeenCalledTimes(3); // Disabled admission is acknowledged; missing identity is skipped.
  });

  it("accepts the unchanged legacy host argument and delegates admission to the service", async () => {
    const config = { findByKey: vi.fn().mockRejectedValue(new Error("must not read in trigger")) };
    const service = { create: vi.fn().mockRejectedValue(new SessionRecoveryError(403, "recovery_disabled", "disabled")) };
    const trigger = createMonitoringRecoveryTrigger({ config, service });
    await expect(trigger.trigger(event)).resolves.toBeUndefined();
    expect(service.create).toHaveBeenCalledOnce();
    expect(config.findByKey).not.toHaveBeenCalled();
  });

  it.each([
    "invalid", "null", '{"allowed_bots":true}', '{"allowed_bots":[],"enabled":true}',
    JSON.stringify({ allowed_bots: [{ ...bot, env: "*" }] }),
    JSON.stringify({ allowed_bots: [{ ...bot, entity_id: "001234 " }] }),
    JSON.stringify({ allowed_bots: [bot, bot] }),
  ])("fails closed on invalid enabled configuration: %s", async config_json => {
    expect(() => parseLegacyRecoveryAllowlist(JSON.parse(config_json))).toThrow();
  });

  it("preserves retryable configuration and task storage errors instead of acknowledging them", async () => {
    const { config, service, trigger } = setup();
    service.create.mockRejectedValueOnce(new SessionRecoveryError(503, "recovery_configuration_unavailable", "configuration DB unavailable"));
    await expect(trigger.trigger(event)).rejects.toMatchObject({ code: "NOT_READY" });
    service.create.mockRejectedValueOnce(new Error("task storage unavailable"));
    await expect(trigger.trigger(event)).rejects.toMatchObject({ code: "NOT_READY" });
    await trigger.trigger(event);
    expect(service.create).toHaveBeenCalledTimes(3);
    expect(service.create.mock.calls[0]).toEqual(service.create.mock.calls[2]);
  });

  it("does not retry an explicitly rejected recovery request as a temporary storage failure", async () => {
    const { service, trigger } = setup();
    service.create.mockRejectedValueOnce(new SessionRecoveryError(409, "conflict", "request changed"));
    await expect(trigger.trigger(event)).rejects.toMatchObject({ code: "EVENT_CONFLICT" });
  });

  it("does not substitute a physical Session ID or Trace ID when the real session key is missing", async () => {
    const warning = vi.spyOn(console, "warn").mockImplementation(() => undefined);
    const { service, trigger } = setup();
    await trigger.trigger({ ...event, sessionKey: null, traceId: "trace" });
    expect(service.create).not.toHaveBeenCalled();
    expect(logRepairEvent).toHaveBeenCalledWith("session-recovery", "session_recovery_trigger", "skipped", expect.objectContaining({ eventId: event.eventId, reason: "invalid_recovery_input" }));
  });

  it("preserves v4 diagnostics without a physical Session ID", async () => {
    const { service, trigger } = setup();
    await trigger.trigger({ ...event, sessionId: null });
    expect(service.create.mock.calls[0][0]).not.toHaveProperty("session_id");
  });

  it("returns a retryable error when admission cannot be checked because the recovery service is unavailable", async () => {
    const output = vi.mocked(logRepairEvent).mockClear();
    const { config } = setup();
    const trigger = createMonitoringRecoveryTrigger({ config, service: null });
    await expect(trigger.trigger(event)).rejects.toMatchObject({ code: "NOT_READY" });
    const events = output.mock.calls.map(([_scope, job, event, fields]) => ({ job, event, ...fields }));
    expect(events.filter(event => event.event === "CREATE_FAILED")).toEqual([expect.objectContaining({
      eventId: event.eventId, botId: "default", ownerId: event.entityId, pool: "unknown", errorCode: "recovery_not_ready", count: 1 })]);
  });
});


it("uses the real recovery parser to normalize v4 locators without forwarding credentials", async () => {
  const warning = vi.spyOn(console, "warn").mockImplementation(() => undefined);
  const { service, trigger } = setup();
  await trigger.trigger({ ...event, schemaVersion: DIAGNOSIS_V4_VERSION,
    runtimeIdentity: { ...runtimeIdentity, OWNER_ID: event.entityId } });
  expect(service.create).toHaveBeenCalledTimes(1);
  const [request, actor] = service.create.mock.calls[0];
  expect(request.target).toEqual({ ...bot, engine: "OC", runtime_identity: {
    stage: "online", deviceUuid: runtimeIdentity.CLIENT_ID, version: "V16",
  } });
  expect(actor).toEqual({ userId: event.entityId, isAdmin: false });
  expect(request.target.runtime_identity).not.toHaveProperty("TOKEN");
  expect(request.target.runtime_identity).not.toHaveProperty("EXTENSION");
  expect(warning).not.toHaveBeenCalled();
});

it("does not downgrade missing or mismatched v4 identity to old recovery", async () => {
  const warning = vi.spyOn(console, "warn").mockImplementation(() => undefined);
  const { service, trigger } = setup();
  for (const identity of [null, { ...runtimeIdentity, BOT_ID: "wrong" }, { ...runtimeIdentity, OWNER_ID: "" }]) {
    await trigger.trigger({ ...event, schemaVersion: DIAGNOSIS_V4_VERSION, runtimeIdentity: identity });
  }
  expect(service.create).not.toHaveBeenCalled();
  expect(vi.mocked(logRepairEvent).mock.calls.filter(([, job, name, fields]) => job === "session_recovery_trigger"
    && name === "skipped" && fields?.reason === "runtime_identity_unavailable_or_mismatched")).toHaveLength(3);
  expect(warning).not.toHaveBeenCalled();
});

it.each([{}, { STAGE: "" }])("creates recovery for a v4 personal Bot without a service stage: %j", async fields => {
  const warning = vi.spyOn(console, "warn").mockImplementation(() => undefined);
  const { service, trigger } = setup();
  const { STAGE: _stage, ...identity } = runtimeIdentity;
  await trigger.trigger({ ...event, schemaVersion: DIAGNOSIS_V4_VERSION,
    runtimeIdentity: { ...identity, BOT_TYPE: "personal", OWNER_ID: event.entityId, ...fields } });
  expect(service.create).toHaveBeenCalledTimes(1);
  expect(service.create.mock.calls[0][0].target).toEqual({ ...bot, engine: "OC" });
  expect(warning).not.toHaveBeenCalled();
});

// Cron/session interpretation belongs to the unmodified recovery parser.
it("preserves the physical Cron session ID and defers inconsistent locators to recovery validation", async () => {
  const warning = vi.spyOn(console, "warn").mockImplementation(() => undefined);
  const { service, trigger } = setup();
  const cron = { ...event, sessionKey: "agent:main:cron:daily-job:run:cron-run-1", sessionId: "cron-run-1" };
  await trigger.trigger(cron);
  expect(service.create).toHaveBeenCalledTimes(1);
  expect(service.create.mock.calls[0][0]).toMatchObject({ session_key: cron.sessionKey, session_id: cron.sessionId });
  await trigger.trigger({ ...cron, sessionId: "different-run" });
  expect(service.create).toHaveBeenCalledTimes(1);
  expect(logRepairEvent).toHaveBeenCalledWith("session-recovery", "session_recovery_trigger", "skipped", expect.objectContaining({ reason: "invalid_recovery_input" }));
});

it.each([
  [429, 'recovery_quota_exceeded', 'RECOVERY_QUOTA_EXCEEDED'],
  [503, 'recovery_quota_busy', 'RECOVERY_BUSY'],
])('preserves quota rejection semantics (%s) instead of reporting invalid diagnostics', async (status, code, expected) => {
  const { service, trigger } = setup();
  service.create.mockRejectedValue(new SessionRecoveryError(status as number, code as string, 'capacity unavailable'));
  await expect(trigger.trigger(event)).rejects.toMatchObject({ code: expected });
  expect(service.create).toHaveBeenCalledOnce();
});


it('passes the original request cancellation signal to recovery creation', async () => {
  const { service, trigger } = setup(), controller = new AbortController();
  await trigger.trigger(event, controller.signal);
  expect(service.create.mock.calls[0][2]).toBe(controller.signal);
  controller.abort();
  expect(service.create.mock.calls[0][2].aborted).toBe(true);
});
