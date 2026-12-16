import { ticketView } from "../ticket.js";
import { expect, it } from "vitest";
import { validateRepairGoals } from "../../repair-v2/outcomes.js";
import type { RepairTask, RepairJudgment } from "../contracts.js";

function fixture(tool: string, request: Record<string, unknown> = {}) {
  const calls = [
    ["session_read", {}],
    [tool, request],
  ] as const;
  const task = {
    request: { session_key: "agent:main:original" },
    evidence: calls.map(([source], i) => ({ evidence_id: "id" + i, tool_call_id: "call" + i, source })),
    timeline: calls.map(([tool_name, request], i) => ({
      kind: "operation",
      payload: {
        tool_name,
        request,
        status: "succeeded",
        evidence_id: "id" + i,
        raw_tool_call_id: "call" + i,
      },
    })),
  } as unknown as RepairTask;
  const judgment: RepairJudgment = {
    effect: "recovered",
    delivery: "confirmed",
    response: "acted",
    summary: "已核实两项目标",
    evidence_ids: ["id0", "id1"],
    goals: {
      session: { effect: "recovered", evidence_ids: ["id0"] },
      runtime: { effect: "recovered", evidence_ids: ["id0", "id1"] },
    },
  };
  return { task, judgment };
}

it.each([
  ["session_read", {}],
  ["trajectory_read", {}],
  ["runtime_inspect", { operation: "bcs_session" }],
  ["runtime_inspect", { operation: "trajectory_read" }],
  ["runtime_inspect", { operation: "fs_read", path: "/work/.openclaw/agents/main/sessions/sid.jsonl" }],
  ["runtime_inspect", { operation: "engine_read", request: { path: "/api/sessions/123" } }],
  ["apply_action", {}],
] as const)("rejects %s as sole runtime proof in assessment and observation (%j)", (name, input) => {
  const { task, judgment } = fixture(name, input);
  expect(() => validateRepairGoals(task, judgment)).toThrow(/运行/);
  expect(() =>
    validateRepairGoals(task, {
      decision: "no_recovery_needed",
      summary: judgment.summary,
      goals: judgment.goals,
      evidence_ids: judgment.evidence_ids,
    }),
  ).toThrow(/运行/);
});

it.each(["runtime_inspect", "logs_search"])("accepts both goals only with successful independent %s evidence", (name) => {
  const { task, judgment } = fixture(name, { operation: "process_list" });
  expect(() => validateRepairGoals(task, judgment)).not.toThrow();
  task.timeline[1].payload.status = "failed";
  expect(() => validateRepairGoals(task, judgment)).toThrow(/运行/);
});

it.each([
  ["completed", "owner_handoff", "owner_handoff"],
  ["completed", "user_continued", "user_continued"],
  ["completed", "no_recovery_needed", "no_action_needed"],
  ["failed", "insufficient_evidence", "need_more_info"],
  ["failed", undefined, "failed"],
  ["canceled", undefined, "canceled"],
  ["waiting_effect", undefined, "unknown"],
  ["waiting_owner", undefined, "waiting_owner"],
  ["running", undefined, "processing"],
] as const)("projects %s / %s independently of execution version", (status, completionReason, outcome) => {
  const { task } = fixture("logs_search");
  const view = ticketView({ ...task, status, completionReason, resultVersion: 4, version: 20 }, "https://host.invalid");
  expect(view).toMatchObject({ version: 4, outcome });
});

it("cannot report resolution when the environment goal is still open", () => {
  const { task, judgment } = fixture("logs_search");
  judgment.goals.runtime!.effect = "not_recovered";
  const view = ticketView({ ...task, status: "completed", judgment }, "https://host.invalid");
  expect(view).toMatchObject({ outcome: "unresolved", unresolved: ["runtime"] });
});

it("retains delivered session proof but requires a new runtime check after apply", () => {
  const { task, judgment } = fixture("logs_search");
  task.phase = "verify";
  task.judgment = {
    ...judgment,
    effect: "not_recovered",
    goals: { ...judgment.goals, runtime: { effect: "not_recovered", evidence_ids: ["id1"] } },
  };
  task.timeline.push({ ...task.timeline[1], payload: { success: true, applicable: true, evidence_cursor: "id1" } });
  expect(() => validateRepairGoals(task, judgment)).toThrow(/运行/);
  task.evidence.push({ ...task.evidence[1], evidence_id: "id2" });
  task.timeline.push({ ...task.timeline[1], payload: { ...task.timeline[1].payload, evidence_id: "id2" } });
  judgment.goals.runtime!.evidence_ids = ["id2"];
  judgment.evidence_ids.push("id2");
  expect(() => validateRepairGoals(task, judgment)).not.toThrow();
});

it("requires fresh session evidence for negative verification as well as positive verification", () => {
  const { task, judgment } = fixture("logs_search");
  task.timeline.push({
    ...task.timeline[0],
    payload: { tool_name: "retry_message", status: "succeeded", result: { status: "accepted" }, evidence_id: "sent" },
  });
  task.evidence.push({ ...task.evidence[0], evidence_id: "sent" });
  judgment.goals.session!.effect = "not_recovered";
  judgment.effect = "not_recovered";
  expect(() => validateRepairGoals(task, judgment)).toThrow(/会话/);
});
