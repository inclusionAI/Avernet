import { describe, expect, it } from "vitest";
import { noRecoveryReadFacts, validateNoRecoveryEvidence } from "../no-recovery-evidence.js";
import { noRecoveryClassification } from "../validation.js";
import type { RecoveryStoredTask } from "../task-contracts.js";

type Call = Parameters<typeof noRecoveryReadFacts>[0][number];
function record(at: number, role: string, content: unknown) {
  return { uuid: `native-${at}`, type: role, timestamp: new Date(at).toISOString(), message: { role, content } };
}
function read(id: string, at: number, records: unknown[]): Call {
  return { callId: id, toolName: "session_read", status: "succeeded", isWrite: false, request: {},
    result: { session_id: "original", recorded_at_ms: at, messages: records.map(record => ({ record })) } };
}
function task(calls: Call[]): RecoveryStoredTask {
  return { request: { target: { engine: "CC" }, session_key: "agent:main:session:original:user:owner", session_id: "original", diagnosed_at_ms: 200 },
    noRecoveryReadFacts: noRecoveryReadFacts(calls) } as RecoveryStoredTask;
}
const validate = (calls: Call[], reason: string, ...ids: string[]) => {
  const classification = noRecoveryClassification(reason)!;
  return validateNoRecoveryEvidence(task(calls), classification.noRecoveryReason, new Set(ids), classification.selfRecoveryTiming);
};
const receipt = (content: unknown, failed = false) => ({ type: "tool_result", tool_use_id: "original-call", content, is_error: failed });

describe("original-session output evidence across CC and OC message encodings", () => {
  it.each([
    ["self_recovered_before_diagnosis", 180],
    ["self_recovered_after_diagnosis_before_check", 250],
    ["self_recovered_during_check", 250],
  ] as const)("accepts CC tool_result for %s without requiring an assistant reply", (reason, recoveredAt) => {
    const calls: Call[] = reason === "self_recovered_during_check" ? [read("first", 230, [record(220, "user", [receipt("failed", true)])])] : [];
    calls.push(read("recovered", 300, [record(recoveredAt, "user", [receipt([{ type: "text", text: "original tool completed" }])])]));
    expect(() => validate(calls, reason, "recovered")).not.toThrow();
  });
  it("does not treat CC tool requests, thinking or later user text as recovery output", () => {
    const call = read("scene", 300, [record(180, "user", [receipt("original result")]),
      record(250, "assistant", [{ type: "tool_use", id: "next-call", name: "Read", input: { path: "example" } }]),
      record(260, "assistant", [{ type: "thinking", thinking: "considering next action" }]),
      record(280, "user", [{ type: "text", text: "next request" }])]);
    expect(noRecoveryReadFacts([call])[0]).toMatchObject({ eventStartAtMs: 180, eventEndAtMs: 180, hasOutput: true });
    expect(() => validate([call], "self_recovered_after_diagnosis_before_check", "scene")).toThrow("诊断完成时间");
    expect(() => validate([call], "self_recovered_before_diagnosis", "scene")).not.toThrow();
  });
  it.each(["content", "flag"])("keeps CC failure %s separate from recovery proof", kind => {
    const block = kind === "flag" ? receipt("failed", true) : receipt([{ type: "text", text: '{"exit_code":1}' }]);
    const call = read("failed", 300, [record(180, "user", [block])]);
    const value = task([call]); value.request.fault_at_ms = 180;
    expect(noRecoveryReadFacts([call])[0]).toMatchObject({ failedOutput: true, failureTimesMs: [180] });
    expect(() => validateNoRecoveryEvidence(value, "diagnosis_unfounded", new Set(["failed"]))).toThrow("明确失败");
    expect(() => validate([call], "self_recovered_before_diagnosis", "failed")).toThrow("实际执行输出");
  });
  it.each([undefined, null, "", "  ", [], [{ type: "text", text: "" }], [{ type: "text", text: "  " }]].map(content => ({ content })))(
    "does not use empty content $content as an output timestamp", ({ content }) => {
      for (const [role, body] of [["assistant", content], ["toolResult", content], ["user", [receipt(content)]]] as const) {
        const call = read("empty", 300, [record(180, role, body)]);
        expect(noRecoveryReadFacts([call])[0]).toMatchObject({ hasOutput: false });
        expect(() => validate([call], "self_recovered_before_diagnosis", "empty")).toThrow("实际执行输出");
      }
    });
  it.each(["tool_use", "toolCall", "thinking", "redacted_thinking"])("does not use assistant %s blocks as output", type => {
    const call = read("input", 300, [record(180, "assistant", [{ type, input: { action: "read" }, thinking: "internal", data: "internal" }])]);
    expect(noRecoveryReadFacts([call])[0]).toMatchObject({ hasOutput: false });
    expect(() => validate([call], "self_recovered_before_diagnosis", "input")).toThrow("实际执行输出");
  });
  it("retains nonempty structured and zero-result text receipts", () => {
    for (const content of ["[]", "0", [{ type: "image", source: { type: "base64", data: "sample" } }]]) {
      const call = read("output", 300, [record(180, "user", [receipt(content)])]);
      expect(() => validate([call], "self_recovered_before_diagnosis", "output")).not.toThrow();
    }
  });
});
