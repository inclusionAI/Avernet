import { existsSync, mkdtempSync, mkdirSync, readFileSync, renameSync, rmSync, truncateSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { withWorkflowBackgroundContext } from "@avernet/clawweb-shared/server/services/workflow-background-log";

const home = vi.hoisted(() => ({ path: "" }));
vi.mock("node:os", async importOriginal => ({ ...await importOriginal<typeof import("node:os")>(), homedir: () => home.path }));
let logFile: string;
beforeEach(() => {
  vi.resetModules();
  home.path = mkdtempSync(join(tmpdir(), "recovery-log-"));
  logFile = join(home.path, "logs/clawweb/clawweb-session-recovery.log");
});
afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); rmSync(home.path, { recursive: true, force: true }); });
function events() {
  return readFileSync(logFile, "utf-8").trimEnd().split("\n").map(line => JSON.parse(line.slice(line.indexOf("{"))));
}

it.each(["CREATE_FAILED", "EXECUTION_FAILED"])("writes %s as a single timestamped file record without a console duplicate", async eventName => {
  const { logRepairEvent } = await import("../logging.js");
  const output = vi.spyOn(console, "info").mockImplementation(() => {});
  vi.useFakeTimers();
  const now = new Date(2026, 9, 30, 21, 4, 5, 6);
  vi.setSystemTime(now);
  withWorkflowBackgroundContext({ runId: "unrelated-run", workflowId: "unrelated-workflow", environment: "prod" }, () => {
    logRepairEvent("session-recovery", "session_recovery_task", eventName, {
      environment: "pre", targetEnvironment: "prod", eventId: "diagnosis-1", botId: "default", count: 1,
    });
  });
  const line = readFileSync(logFile, "utf-8");
  expect(line).toMatch(/^2026-10-30 21:04:05\.006 ERROR \[session-recovery\] \{/);
  expect(line.split("\n")).toHaveLength(2);
  expect(events()).toEqual([expect.objectContaining({ job: "session_recovery_task", event: eventName, eventId: "diagnosis-1",
    botId: "default", environment: "pre", targetEnvironment: "prod", count: 1, pid: process.pid, ts: now.toISOString() })]);
  expect(events()[0].instance).toBeTruthy();
  expect(line).not.toContain("unrelated-");
  expect(output).not.toHaveBeenCalled();
});

it("keeps the shared execution monitor on its existing console sink", async () => {
  const { logRepairEvent } = await import("../logging.js");
  const output = vi.spyOn(console, "info").mockImplementation(() => {});
  logRepairEvent("agent-execution-monitor", "agent_execution_monitor", "reconciliation_failed", { taskId: "repair-task" });
  expect(output.mock.calls[0][0]).toMatch(/^\[agent-execution-monitor\] /);
  expect(existsSync(logFile)).toBe(false);
});

it("bounds and redacts error text while excluding exception internals and unknown fields", async () => {
  const { logRepairEvent, repairLogError } = await import("../logging.js");
  const error = Object.assign(new Error("storage failed; password=example\nnext line"), {
    code: "STORAGE_FAILED", sql: "PRIVATE_SQL", params: ["PRIVATE_PARAMETER"],
  });
  logRepairEvent("session-recovery", "session_recovery_task", "CREATE_FAILED", {
    ...repairLogError(error), error, token: "test-token", payload: "PRIVATE_PAYLOAD", count: Number.NaN,
  } as never);
  const line = readFileSync(logFile, "utf-8");
  expect(line).not.toContain("PRIVATE_");
  expect(line).not.toContain("password=example");
  expect(line).not.toContain("test-token");
  expect(events()).toHaveLength(1);
  expect(events()[0]).toMatchObject({ errorCode: "STORAGE_FAILED", reason: "storage failed; password=[REDACTED]\nnext line" });
  expect(events()[0]).not.toHaveProperty("count");
  expect(repairLogError(new Error("x".repeat(4096))).reason!.length).toBeLessThan(1100);
  expect(repairLogError(new TypeError("bad cursor"))).toEqual({ errorCode: "TypeError", reason: "bad cursor" });
});

it("continues at the fixed path after copytruncate and file replacement", async () => {
  const { logRepairEvent } = await import("../logging.js");
  const log = (event: string) => logRepairEvent("session-recovery", "session_recovery_task", event);
  log("before_rotation");
  truncateSync(logFile);
  log("after_copytruncate");
  expect(events().map(event => event.event)).toEqual(["after_copytruncate"]);
  renameSync(logFile, logFile + ".rotated");
  log("after_replacement");
  expect(events().map(event => event.event)).toEqual(["after_replacement"]);
  expect(readFileSync(logFile + ".rotated", "utf-8")).toContain("after_copytruncate");
});

it("reports an unavailable destination once, retries after recovery and never interrupts task execution", async () => {
  const { logRepairEvent } = await import("../logging.js");
  const warning = vi.spyOn(console, "error").mockImplementation(() => { throw new Error("stderr unavailable"); });
  const output = vi.spyOn(console, "info").mockImplementation(() => {});
  writeFileSync(join(home.path, "logs"), "blocks the directory");
  const log = () => logRepairEvent("session-recovery", "session_recovery_task", "EXECUTION_FAILED", { count: 1 });
  expect(log).not.toThrow(); log();
  expect(warning).toHaveBeenCalledTimes(1);
  rmSync(join(home.path, "logs"));
  log();
  expect(events()[0]).toMatchObject({ event: "EXECUTION_FAILED", count: 1 });
  rmSync(logFile); mkdirSync(logFile);
  expect(log).not.toThrow(); log();
  expect(warning).toHaveBeenCalledTimes(2);
  expect(output).not.toHaveBeenCalled();
});


it("persists configuration provenance and MIST names but rejects secret-bearing fields", async () => {
  const { logRepairEvent } = await import("../logging.js");
  logRepairEvent("session-recovery", "session_recovery_configuration", "resolution", {
    configuration: "model_credentials", source: "mist", mistKey: "team.model", ownerId: "owner", taskId: "SR-one",
    status: "resolved", ownerEnabled: false, groupEnabled: true, enabled: true, teamKey: "97", routeSource: "team",
    modelApiKey: "PRIVATE_API_KEY", webhook: "PRIVATE_WEBHOOK", configJson: "PRIVATE_CONFIG",
  } as never);
  expect(events()[0]).toMatchObject({ configuration: "model_credentials", source: "mist", mistKey: "team.model", taskId: "SR-one",
    ownerEnabled: false, groupEnabled: true, enabled: true, teamKey: "97", routeSource: "team" });
  expect(readFileSync(logFile, "utf8")).not.toContain("PRIVATE_");
});

it.each([["failed", "ERROR"], ["succeeded", "INFO"]])("labels tool_settled outcome %s", async (outcome, level) => {
  const { logRepairEvent } = await import("../logging.js");
  logRepairEvent("session-recovery", "session_recovery_tool", "tool_settled", { outcome, operation: "trajectory_read" });
  expect(readFileSync(logFile, "utf8")).toContain(` ${level} [session-recovery] {`);
});

it("retains callback diagnostics while excluding response bodies, headers and raw causes", async () => {
  const { logRepairEvent } = await import("../logging.js");
  logRepairEvent("session-recovery", "session_recovery_reporting", "callback_failed", {
    taskId: "task", eventId: "event", stateVersion: 7, attempt: 2, elapsedMs: 10000, retryAtMs: 123456,
    failureKind: "http", httpStatus: 404, upstreamCode: "MONITORING_RESULT_TARGET_NOT_FOUND", transportCode: "ECONNRESET",
    body: "PRIVATE_BODY", headers: "PRIVATE_HEADERS", cause: "PRIVATE_CAUSE", url: "PRIVATE_URL",
  } as never);
  expect(events()[0]).toMatchObject({ taskId: "task", eventId: "event", stateVersion: 7, attempt: 2,
    elapsedMs: 10000, retryAtMs: 123456, httpStatus: 404, failureKind: "http",
    upstreamCode: "MONITORING_RESULT_TARGET_NOT_FOUND", transportCode: "ECONNRESET" });
  expect(readFileSync(logFile, "utf-8")).not.toContain("PRIVATE_");
});

it('keeps HTTP correlation, pool and admission timings in the existing JSON file format', async () => {
  const { logRepairEvent } = await import('../logging.js');
  logRepairEvent('session-recovery', 'session_recovery_http', 'request_started', {
    source: 'baas', operation: 'GET /api/v1/bots/{bot}/http-info', pool: 'high', requestId: 'http-1', count: 1,
  });
  logRepairEvent('session-recovery', 'session_recovery_http', 'request_finished', {
    source: 'baas', pool: 'high', requestId: 'http-1', elapsedMs: 12, httpStatus: 200, outcome: 'succeeded',
  });
  logRepairEvent('session-recovery', 'session_recovery_quota', 'admitted', {
    botUsed: 1, poolUsed: 3, botLimit: 2, poolLimit: 10, queueWaitMs: 2, creationMs: 15, transactionMs: 8, connectionWaitMs: 1,
  });
  const [started, finished, admitted] = events();
  expect(started).toMatchObject({ source: 'baas', pool: 'high', requestId: 'http-1', count: 1 });
  expect(finished).toMatchObject({ requestId: 'http-1', elapsedMs: 12, httpStatus: 200, outcome: 'succeeded' });
  expect(finished).not.toHaveProperty('count');
  expect(admitted).toMatchObject({ botUsed: 1, poolUsed: 3, botLimit: 2, poolLimit: 10, queueWaitMs: 2, creationMs: 15, transactionMs: 8, connectionWaitMs: 1 });
});


it.each([["failed", "ERROR"], ["FAILED", "ERROR"], ["callback_failed", "ERROR"], ["failed_validation", "INFO"], ["skipped", "INFO"]])(
  "classifies event %s without requiring an outcome override", async (event, level) => {
    const { logRepairEvent } = await import("../logging.js");
    logRepairEvent("session-recovery", "session_recovery_notification", event, { taskId: "SR-one" });
    expect(readFileSync(logFile, "utf8")).toContain(` ${level} [session-recovery] {`);
  });

it("keeps notification identities and business outcomes without persisting message or callback bodies", async () => {
  const { logRepairEvent } = await import("../logging.js");
  logRepairEvent("session-recovery", "session_recovery_notification", "skipped", {
    taskId: "SR-one", channel: "owner_card", notificationKind: "result", handoffReason: "owner_material_needed",
    outTrackId: "sr-owner-handoff:pre:SR-one", ownerRequestId: "request-one", actorId: "owner",
    deliveryKey: "delivery-one", dispatched: false, effect: "unknown", delivery: "unconfirmed", response: "none",
    interventionStatus: "none", automatic: true, nextAtMs: 10, deadlineAtMs: 20, resumes: 1,
    message: "PRIVATE_MESSAGE", cardParamMap: "PRIVATE_CARD", callback: "PRIVATE_CALLBACK",
  } as never);
  expect(events()[0]).toMatchObject({ channel: "owner_card", notificationKind: "result", handoffReason: "owner_material_needed",
    outTrackId: "sr-owner-handoff:pre:SR-one", ownerRequestId: "request-one", actorId: "owner", deliveryKey: "delivery-one",
    dispatched: false, effect: "unknown", delivery: "unconfirmed", interventionStatus: "none", nextAtMs: 10, resumes: 1 });
  expect(readFileSync(logFile, "utf8")).not.toContain("PRIVATE_");
});
