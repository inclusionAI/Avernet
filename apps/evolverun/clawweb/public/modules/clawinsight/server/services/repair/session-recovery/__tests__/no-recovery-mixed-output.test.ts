import { describe, expect, it } from "vitest";
import { noRecoveryReadFacts, validateNoRecoveryEvidence } from "../no-recovery-evidence.js";
import type { RecoveryStoredTask } from "../task-contracts.js";

type Call = Parameters<typeof noRecoveryReadFacts>[0][number];
type Engine = "OC" | "CC";
function message(id: string, at: number, role: string, content: unknown) {
  return { uuid: id, type: "message", timestamp: new Date(at).toISOString(), message: { role, content } };
}
function tool(engine: Engine, id: string, at: number, content: string) {
  return engine === "CC"
    ? message(id, at, "user", [{ type: "tool_result", tool_use_id: `call-${id}`, content }])
    : message(id, at, "toolResult", [{ type: "text", text: content }]);
}
function read(callId: string, records: unknown[]): Call {
  return { callId, toolName: "session_read", status: "succeeded", isWrite: false, request: {},
    result: { session_id: "original", recorded_at_ms: 500,
      messages: records.map((record, index) => ({ line_no: index + 1, record })) } };
}
function task(engine: Engine, calls: Call[]): RecoveryStoredTask {
  return { request: { target: { engine }, session_key: "agent:main:session:original:user:owner",
    session_id: "original", diagnosed_at_ms: 200 }, timeline: [], noRecoveryReadFacts: noRecoveryReadFacts(calls) } as RecoveryStoredTask;
}
const noise = () => [message("user", 300, "user", "original request"),
  message("thinking", 310, "assistant", [{ type: "thinking", thinking: "internal" }]),
  message("tool-input", 320, "assistant", [{ type: "toolCall", id: "request", name: "Read", arguments: {} }]),
  { id: "header", type: "session", timestamp: new Date(330).toISOString() }];

describe.each<Engine>(["OC", "CC"])("mixed %s receipts preserve output identity", engine => {
  it("does not turn a known failed fragment into recovery by adding non-output records", () => {
    const calls = [read("full", [tool(engine, "failed", 150, '{"status":"error"}')]),
      read("mixed", [tool(engine, "failed", 150, '"status":'), ...noise()])];
    const value = task(engine, calls);
    expect(() => validateNoRecoveryEvidence(value, "self_recovered", new Set(["mixed"]), "unknown"))
      .toThrow("实际执行输出");
    value.request.fault_at_ms = 150;
    expect(() => validateNoRecoveryEvidence(value, "diagnosis_unfounded", new Set(["mixed"])))
      .toThrow("明确失败");
    expect(() => validateNoRecoveryEvidence(value, "policy_excluded", new Set(["mixed"]))).not.toThrow();
  });
  it("does not use a failed fragment's later clock to date a genuine earlier text output", () => {
    const calls = [read("full", [tool(engine, "failed", 250, '{"exit_code":1}')]),
      read("mixed", [message("delivered", 180, "assistant", "requested text deliverable"),
        tool(engine, "failed", 250, '"exit_code":'), ...noise()])];
    const value = task(engine, calls);
    expect(() => validateNoRecoveryEvidence(value, "self_recovered", new Set(["mixed"]), "after_diagnosis_before_check"))
      .toThrow("诊断完成时间");
    expect(() => validateNoRecoveryEvidence(value, "self_recovered", new Set(["mixed"]), "before_diagnosis"))
      .not.toThrow();
  });
  it.each(["tool", "text"])("retains a separate genuine %s output in the same mixed receipt", kind => {
    const recovered = kind === "tool" ? tool(engine, "recovered", 250, '{"exit_code":0,"output":"business result"}')
      : message("recovered", 250, "assistant", "requested text deliverable");
    const calls = [read("full", [tool(engine, "failed", 150, '{"status":"error"}')]),
      read("mixed", [tool(engine, "failed", 150, '"status":'), ...noise(), recovered])];
    expect(() => validateNoRecoveryEvidence(task(engine, calls), "self_recovered", new Set(["mixed"]), "after_diagnosis_before_check"))
      .not.toThrow();
  });
});
