import { describe, expect, it } from "vitest";
import { noRecoveryReadFacts, validateNoRecoveryEvidence } from "../no-recovery-evidence.js";
import type { NoRecoveryReadFact } from "../no-recovery-evidence.js";
import type { RecoveryStoredTask } from "../task-contracts.js";
import { noRecoveryClassification } from "../validation.js";

type Call = Parameters<typeof noRecoveryReadFacts>[0][number];
const read = (id: string, request: Record<string, unknown>, result: Record<string, unknown>): Call => ({
  callId: id, toolName: "trajectory_read", status: "succeeded", isWrite: false, request, result,
});
function trajectory(id: string, end: number, traceId = "original", readAt = 300): Call[] {
  return [read(`${id}-index`, { trace_id: traceId }, { recorded_at_ms: readAt - 1, trace: { traceId },
    observations: [{ traceId, observationId: id, type: "TOOL", startTimeMs: end - 1, endTimeMs: end }] }),
  read(id, { trace_id: traceId, observation_id: id, field: "output" }, {
    recorded_at_ms: readAt, found: true, content: '{"exit_code":0,"output":"verified result"}',
  })];
}
function task(facts: NoRecoveryReadFact[], diagnosed = 200): RecoveryStoredTask {
  return { request: { target: { engine: "TE" }, session_key: "agent:bot:cron:run-original:user:owner", trace_id: "original", diagnosed_at_ms: diagnosed },
    noRecoveryReadFacts: facts } as RecoveryStoredTask;
}
const validate = (value: RecoveryStoredTask, reason: string, ...ids: string[]) => {
  const classification = noRecoveryClassification(reason)!;
  return validateNoRecoveryEvidence(value, classification.noRecoveryReason, new Set(ids), classification.selfRecoveryTiming);
};

describe("classification checks use the original event instead of current health", () => {
  it("keeps recovery timing independent and treats equality as recovered by diagnosis completion", () => {
    const value = task(noRecoveryReadFacts(trajectory("success", 200)));
    expect(() => validateNoRecoveryEvidence(value, "self_recovered", new Set(["success"]), "before_diagnosis")).not.toThrow();
    expect(() => validateNoRecoveryEvidence(value, "self_recovered", new Set(["success"]), "after_diagnosis_before_check")).toThrow("诊断完成时间");
  });
  it("does not use unknown timing to accept an index without recovery output, including ordinary sessions", () => {
    const value = task(noRecoveryReadFacts(trajectory("success", 150).slice(0, 1)));
    value.request.session_key = "agent:bot:main";
    expect(() => validateNoRecoveryEvidence(value, "self_recovered", new Set(["success-index"]), "unknown")).toThrow("实际执行输出");
  });
  it("does not accept a later Cron run, even when an original index was also read", () => {
    const facts = noRecoveryReadFacts([...trajectory("failure", 150), ...trajectory("success", 250, "next-run")]);
    for (const reason of ["self_recovered_before_diagnosis", "self_recovered_time_unknown"] as const) {
      expect(() => validate(task(facts), reason, "failure-index", "success")).toThrow("原Cron故障轮次");
    }
    expect(() => validate(task(facts), "self_recovered_after_diagnosis_before_check", "success")).toThrow("原Cron故障轮次");
  });
  it("does not let a reused Cron conversation key override a conflicting run identity", () => {
    const value = task([]);
    const run = { traceId: "next-run", sessionKey: value.request.session_key, finishedAtMs: 250, output: "later result" };
    const call: Call = { callId: "runs", toolName: "runtime_inspect", status: "succeeded", isWrite: false, request: {},
      result: { recorded_at_ms: 300, body: { data: { runs: [run] } } } };
    value.noRecoveryReadFacts = noRecoveryReadFacts([call]);
    expect(() => validate(value, "self_recovered_after_diagnosis_before_check", "runs")).toThrow("原Cron故障轮次");
    value.request.target.engine = "OC"; value.request.session_key = "agent:bot:cron:job:run:original-session";
    call.result = { recorded_at_ms: 300, body: { entries: [{ sessionId: "later-session", sessionKey: value.request.session_key,
      finishedAtMs: 250, output: "later result" }] } };
    value.noRecoveryReadFacts = noRecoveryReadFacts([call]);
    expect(() => validate(value, "self_recovered_time_unknown", "runs")).toThrow("原Cron故障轮次");
  });
  it("retains event bounds from the supported whole-trace output receipt", () => {
    const value = task(noRecoveryReadFacts([read("trace-output", { trace_id: "original", field: "output" }, {
      recorded_at_ms: 300, trace: { traceId: "original", startTimeMs: 110, endTimeMs: 180 }, found: true, content: "business result",
    })]));
    expect(() => validate(value, "self_recovered_before_diagnosis", "trace-output")).not.toThrow();
    expect(() => validate(value, "self_recovered_after_diagnosis_before_check", "trace-output")).toThrow("诊断完成时间");
  });
  it("distinguishes the actual diagnosis completion from the earlier fault checkpoint", () => {
    const facts = noRecoveryReadFacts(trajectory("success", 180));
    const value = task(facts); value.request.fault_at_ms = 100;
    expect(() => validate(value, "self_recovered_before_diagnosis", "success")).not.toThrow();
    expect(() => validate(value, "self_recovered_after_diagnosis_before_check", "success")).toThrow("诊断完成时间");
    expect(() => validate(value, "self_recovered_during_check", "success")).toThrow("诊断完成时间");
  });
  it("accepts the diagnosis-after interval but rejects calling it diagnosis-before", () => {
    const value = task(noRecoveryReadFacts(trajectory("success", 250)));
    expect(() => validate(value, "self_recovered_after_diagnosis_before_check", "success")).not.toThrow();
    expect(() => validate(value, "self_recovered_before_diagnosis", "success")).toThrow("诊断完成后");
  });
  it("does not replace missing diagnosis or event times with fault, read or task creation times", () => {
    const value = task(noRecoveryReadFacts(trajectory("success", 180)));
    delete value.request.diagnosed_at_ms; value.request.fault_at_ms = 100;
    expect(() => validate(value, "self_recovered_before_diagnosis", "success")).toThrow("缺少诊断完成时间");
    expect(() => validate(value, "self_recovered_time_unknown", "success")).not.toThrow();
    const noEventTime = noRecoveryReadFacts([read("output", { trace_id: "original", observation_id: "unknown", field: "output" }, {
      recorded_at_ms: 300, found: true, content: '{"exit_code":0}',
    })]);
    expect(() => validate(task(noEventTime), "self_recovered_before_diagnosis", "output")).toThrow("原始事件时间");
    expect(() => validate(task(noEventTime), "self_recovered_time_unknown", "output")).not.toThrow();
  });
  it("keeps the Task-wide lower bound across AIS retries and excludes empty reads", () => {
    const empty = read("empty", { trace_id: "original" }, { recorded_at_ms: 100, observations: [] });
    const early = read("early", { trace_id: "original" }, { recorded_at_ms: 230, trace: { traceId: "original" },
      observations: [{ traceId: "original", observationId: "failure", startTimeMs: 210, endTimeMs: 220 }] });
    expect(() => validate(task(noRecoveryReadFacts([empty, early, ...trajectory("success", 250, "original", 300)])),
      "self_recovered_during_check", "success")).not.toThrow();
    expect(() => validate(task(noRecoveryReadFacts([empty, ...trajectory("success", 250, "original", 300)])),
      "self_recovered_during_check", "success")).toThrow("跨阶段和AIS重试");
  });
  it("does not count input text, empty output, index or engine-health reads as recovery output", () => {
    const calls = [...trajectory("success", 180), read("null", { trace_id: "original", field: "output" }, { content: "null", recorded_at_ms: 300 }),
      read("input", { trace_id: "original", field: "input" }, { content: "user request", recorded_at_ms: 300 })];
    const facts = noRecoveryReadFacts(calls);
    expect(facts.map(fact => fact.callId)).not.toContain("null");
    expect(() => validate(task(facts), "self_recovered_time_unknown", "input", "success-index")).toThrow("原Cron故障轮次");
  });
  it("rejects a structured failure at the diagnosed event without inferring unrelated failures", () => {
    const calls = trajectory("failure", 150);
    calls[1].result = { recorded_at_ms: 300, found: true, content: '{"exit_code":2,"output":"bad arguments"}' };
    const value = task(noRecoveryReadFacts(calls)); value.request.fault_at_ms = 150;
    expect(() => validate(value, "diagnosis_unfounded", "failure")).toThrow("明确失败");
    value.request.fault_at_ms = 160;
    expect(() => validate(value, "diagnosis_unfounded", "failure")).not.toThrow();
    expect(() => validate(value, "policy_allowed_nonblocking", "failure")).not.toThrow();
  });
  it("merges full and sliced reads without treating missing failure metadata as success", () => {
    const calls = trajectory("failure", 150);
    calls[1].result = { recorded_at_ms: 300, found: true, content: '{"status":"error","output":"missing data"}' };
    calls.push(read("slice", { trace_id: "original", observation_id: "failure", field: "output", content_offset: 1 }, {
      recorded_at_ms: 310, found: true, content: '"status":', next_content_offset: 10,
    }));
    const value = task(noRecoveryReadFacts(calls)); value.request.fault_at_ms = 150;
    expect(() => validate(value, "policy_excluded", "failure", "slice")).not.toThrow();
    expect(() => validate(value, "diagnosis_unfounded", "slice")).toThrow("明确失败");
    expect(() => validate(value, "self_recovered_time_unknown", "slice")).toThrow("原Cron故障轮次");
    calls.push(...trajectory("recovered", 250));
    value.noRecoveryReadFacts = noRecoveryReadFacts(calls);
    expect(() => validate(value, "self_recovered_after_diagnosis_before_check", "slice", "recovered")).not.toThrow();
  });
  it("scopes OC Cron output to its frozen physical transcript", () => {
    const calls: Call[] = ["original-session", "later-session"].map((session_id, index) => ({
      callId: `session-${index}`, toolName: "session_read", status: "succeeded", isWrite: false, request: {},
      result: { session_id, recorded_at_ms: 300, messages: [{ line_no: 1, record: { timestamp: 180,
        message: { role: "toolResult", content: [{ type: "text", text: '{"status":"error"}' }] } } }] },
    }));
    const value = task(noRecoveryReadFacts(calls));
    value.request.target.engine = "OC"; value.request.session_key = "agent:bot:cron:job:run:original-session";
    delete value.request.trace_id; value.request.fault_at_ms = 180;
    expect(() => validate(value, "self_recovered_time_unknown", "session-1")).toThrow("原Cron故障轮次");
    expect(() => validate(value, "diagnosis_unfounded", "session-0")).toThrow("明确失败");
  });
  it("does not infer recovery from failure-only transcripts or reject earlier recovery because a page also contains later output", () => {
    const call: Call = { callId: "session", toolName: "session_read", status: "succeeded", isWrite: false, request: {},
      result: { session_id: "original-session", recorded_at_ms: 300, messages: [{ record: { timestamp: 250,
        message: { role: "toolResult", isError: true, content: [{ type: "text", text: "failure" }] } } }] } };
    const value = task([]); value.request.target.engine = "OC";
    value.request.session_key = "agent:bot:cron:job:run:original-session";
    value.noRecoveryReadFacts = noRecoveryReadFacts([call]);
    expect(() => validate(value, "self_recovered_time_unknown", "session")).toThrow("原Cron故障轮次");
    call.result = { session_id: "original-session", recorded_at_ms: 300, messages: [180, 250].map(timestamp => ({
      record: { timestamp, message: { role: "assistant", content: [{ type: "text", text: "business result" }] } },
    })) };
    value.noRecoveryReadFacts = noRecoveryReadFacts([call]);
    expect(() => validate(value, "self_recovered_before_diagnosis", "session")).not.toThrow();
    expect(() => validate(value, "self_recovered_after_diagnosis_before_check", "session")).not.toThrow();
  });
  it("accepts an identity-linked original run receipt, not an unscoped run list or failed output", () => {
    const runs = [
      { traceId: "original", finishedAtMs: 180, status: "ok", output: "original business result" },
      { traceId: "next-run", finishedAtMs: 250, status: "ok", output: "next business result" },
    ];
    const call: Call = { callId: "runs", toolName: "runtime_inspect", status: "succeeded", isWrite: false, request: {},
      result: { recorded_at_ms: 300, body: { data: { runs } } } };
    expect(() => validate(task(noRecoveryReadFacts([call])), "self_recovered_before_diagnosis", "runs")).not.toThrow();
    runs[0].status = "error";
    expect(() => validate(task(noRecoveryReadFacts([call])), "self_recovered_time_unknown", "runs")).toThrow("原Cron故障轮次");
  });

});
