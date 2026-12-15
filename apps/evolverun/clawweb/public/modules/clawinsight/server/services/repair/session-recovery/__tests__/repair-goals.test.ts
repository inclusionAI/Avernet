import { expect, it } from "vitest";
import { validateRepairGoals } from "../../repair-v2/outcomes.js";
import type { RecoveryStoredTask, RecoveryJudgment } from "../task-contracts.js";

function fixture(tool: string, request: Record<string, unknown> = {}) {
  const calls = [["session_read", {}], [tool, request]] as const;
  const task = {
    request: { ticket: { inputDigest: "v2" }, session_key: "agent:main:original" },
    evidence: calls.map(([source], i) => ({ evidence_id: "id" + i, tool_call_id: "call" + i, source })),
    timeline: calls.map(([tool_name, request], i) => ({ kind: "operation", payload: {
      tool_name, request, status: "succeeded", evidence_id: "id" + i, raw_tool_call_id: "call" + i } })),
  } as unknown as RecoveryStoredTask;
  const judgment: RecoveryJudgment = { effect: "recovered", delivery: "confirmed", response: "acted",
    summary: "已核实两项目标", evidence_ids: ["id0", "id1"], goals: {
      session: { effect: "recovered", evidence_ids: ["id0"] },
      runtime: { effect: "recovered", evidence_ids: ["id0", "id1"] },
    } };
  return { task, judgment };
}

it.each([
  ["session_read", {}], ["trajectory_read", {}], ["runtime_inspect", { operation: "bcs_session" }],
  ["runtime_inspect", { operation: "trajectory_read" }],
  ["runtime_inspect", { operation: "fs_read", path: "/work/.openclaw/agents/main/sessions/sid.jsonl" }],
  ["runtime_inspect", { operation: "engine_read", request: { path: "/api/sessions/123" } }],
  ["apply_action", {}],
] as const)("rejects %s as sole runtime proof in assessment and observation (%j)", (name, input) => {
  const { task, judgment } = fixture(name, input);
  expect(() => validateRepairGoals(task, judgment)).toThrow(/运行/);
  expect(() => validateRepairGoals(task, { decision: "no_recovery_needed", summary: judgment.summary,
    goals: judgment.goals, evidence_ids: judgment.evidence_ids })).toThrow(/运行/);
});

it.each(["runtime_inspect", "logs_search"])("accepts both goals only with successful independent %s evidence", name => {
  const { task, judgment } = fixture(name, { operation: "process_list" });
  expect(() => validateRepairGoals(task, judgment)).not.toThrow();
  task.timeline[1].payload.status = "failed";
  expect(() => validateRepairGoals(task, judgment)).toThrow(/运行/);
});
