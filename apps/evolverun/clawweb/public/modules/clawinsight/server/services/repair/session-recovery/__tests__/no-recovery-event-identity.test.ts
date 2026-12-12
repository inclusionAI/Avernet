import { describe, expect, it } from "vitest";
import { noRecoveryReadFacts, validateNoRecoveryEvidence } from "../no-recovery-evidence.js";
import type { RecoveryStoredTask } from "../task-contracts.js";

type Call = Parameters<typeof noRecoveryReadFacts>[0][number];
function read(callId: string, records: unknown[], sessionId = "original"): Call {
  return { callId, toolName: "session_read", status: "succeeded", isWrite: false, request: {},
    result: { session_id: sessionId, recorded_at_ms: 500, messages: records.map((record, index) => ({ line_no: index + 1, record })) } };
}
function receipt(id: string, at: number, outer: number, failed: boolean) {
  return { id, type: "message", timestamp: new Date(outer).toISOString(), message: {
    role: "toolResult", toolCallId: `tool-${id}`, timestamp: at,
    content: [{ type: "text", text: JSON.stringify({ status: failed ? "error" : "ok", output: failed ? "missing input" : "business data" }) }],
  } };
}
function task(calls: Call[]): RecoveryStoredTask {
  return { request: { target: { engine: "OC" }, session_key: "agent:main:session:logical:user:owner",
    session_id: "original", fault_at_ms: 193, diagnosed_at_ms: 300 }, noRecoveryReadFacts: noRecoveryReadFacts(calls) } as RecoveryStoredTask;
}
const validate = (value: RecoveryStoredTask, ...ids: string[]) => validateNoRecoveryEvidence(value, "diagnosis_unfounded", new Set(ids));

describe("original failure identity across clocks, reads and engine metadata", () => {
  it("uses the native event clock and retains the distinct envelope clock", () => {
    const call = read("failure", [receipt("failed", 193, 233, true)]);
    expect(noRecoveryReadFacts([call])[0].failureTimesMs).toContain(193);
    expect(() => validate(task([call]), "failure")).toThrow("明确失败");
  });
  it("does not hide an identified failure by omitting that read from citations", () => {
    const calls = [read("failure", [receipt("failed", 193, 233, true)]), read("later", [receipt("success", 250, 260, false)])];
    expect(() => validate(task(calls), "later")).toThrow("明确失败");
  });
  it("keeps OC session identity even when an unrelated trace locator is present", () => {
    const value = task([read("failure", [receipt("failed", 193, 233, true)])]);
    value.request.trace_id = "diagnostic-trace";
    expect(() => validate(value, "failure")).toThrow("明确失败");
  });
  it("does not associate a different session, a nearby event, or a final reply with the failure", () => {
    const calls = [read("failure", [receipt("failed", 193, 233, true)])];
    for (const fault of [192, 194, 250]) {
      const value = task(calls); value.request.fault_at_ms = fault;
      expect(() => validate(value, "failure")).not.toThrow();
    }
    expect(() => validate(task([read("other", [receipt("failed", 193, 233, true)], "other")]), "other")).not.toThrow();
  });
  it("does not choose between different native events sharing a timestamp", () => {
    const calls = [read("scene", [receipt("failed", 193, 233, true), receipt("success", 193, 234, false)])];
    expect(() => validate(task(calls), "scene")).not.toThrow();
  });
  it("does not accept a conflicting ordinary-session output as autonomous recovery", () => {
    const value = task([read("other", [receipt("success", 250, 260, false)], "other")]);
    expect(() => validateNoRecoveryEvidence(value, "self_recovered", new Set(["other"]), "unknown")).toThrow("原任务");
  });
  it("uses native result time rather than the later transcript envelope for recovery timing", () => {
    const value = task([read("recovered", [receipt("success", 250, 350, false)])]);
    expect(() => validateNoRecoveryEvidence(value, "self_recovered", new Set(["recovered"]), "before_diagnosis")).not.toThrow();
  });
  it("uses the original physical session already bound by a successful read", () => {
    const value = task([read("recovered", [receipt("success", 250, 260, false)])]);
    delete value.request.session_id;
    value.timeline = [{ kind: "operation", payload: { result: { session_id: "original" } } }] as RecoveryStoredTask["timeline"];
    expect(() => validateNoRecoveryEvidence(value, "self_recovered", new Set(["recovered"]), "unknown")).not.toThrow();
    value.noRecoveryReadFacts = noRecoveryReadFacts([read("other", [receipt("success", 250, 260, false)], "other")]);
    expect(() => validateNoRecoveryEvidence(value, "self_recovered", new Set(["other"]), "unknown")).toThrow("原任务");
  });
  it("does not make optional diagnostic IDs mandatory for scoped ordinary TE content", () => {
    const call: Call = { callId: "trace", toolName: "trajectory_read", status: "succeeded", isWrite: false,
      request: { trace_id: "observed", field: "output" }, result: { recorded_at_ms: 500,
        trace: { traceId: "observed", sessionId: "business" }, found: true, content: "business deliverable" } };
    const value = task([]); value.request.target.engine = "TE"; value.request.session_key = "business";
    delete value.request.session_id;
    value.noRecoveryReadFacts = noRecoveryReadFacts([call]);
    expect(() => validateNoRecoveryEvidence(value, "self_recovered", new Set(["trace"]), "unknown")).not.toThrow();
    value.request.session_key = "agent:bot:cron:shared:user:owner";
    value.request.session_id = "business";
    expect(() => validateNoRecoveryEvidence(value, "self_recovered", new Set(["trace"]), "unknown")).toThrow("原Cron故障轮次");
  });
  it("rejects an explicit different Cron-run key even without a sessionId field", () => {
    const value = task([]);
    value.noRecoveryReadFacts = noRecoveryReadFacts([{ callId: "runs", toolName: "runtime_inspect", isWrite: false,
      status: "succeeded", request: {}, result: { recorded_at_ms: 500, body: { entries: [{
        sessionKey: "agent:main:cron:job:run:other", output: "later result", finishedAtMs: 250,
      }] } } }]);
    expect(() => validateNoRecoveryEvidence(value, "self_recovered", new Set(["runs"]), "unknown")).toThrow("原任务");
  });
});
