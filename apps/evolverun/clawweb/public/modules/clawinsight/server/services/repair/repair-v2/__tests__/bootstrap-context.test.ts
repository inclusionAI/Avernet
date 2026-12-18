import { expect, it } from "vitest";
import { AgentExecutionService } from "../../common/agent-execution.js";
import { repairBootstrap } from "../bootstrap-context.js";
import type { RepairTask } from "../contracts.js";

const executions = new AgentExecutionService({ leaseSeconds: 60, nowSeconds: () => 100 });
const deps = { logs: {}, trajectory: {}, bcsSessionLookup: () => undefined } as Parameters<typeof repairBootstrap>[3];

function fixture() {
  return {
    taskId: "RR-" + "a".repeat(48), current: { stepId: "step" }, status: "running", phase: "assess",
    execution: executions.issue("execution", "step").execution, runtimeTarget: { target: { activeEngine: "openclaw" } },
    request: { event_id: "event", description: "启动失败", diagnosis: "线索 a***@example.org", inputDigest: "digest",
      target: { engine: "OC", bot_id: "bot", entity_id: "owner", env: "pre" }, session_key: "", delivery_key: "delivery" },
    timeline: [{ kind: "created", summary: "private", payload: { request: "private" } }],
    evidence: [], plan: null, judgment: null,
  } as unknown as RepairTask;
}

it("exposes the assignment and common catalog without private data, team policy or session capabilities", () => {
  const task = fixture();
  const result = repairBootstrap(task, executions, "latest", deps);
  expect(result).toMatchObject({ deliveryKey: "latest", handbook: { teamKey: null, chapters: [] },
    task: { request: { event_id: "event", description: "启动失败", diagnosis: "线索 [REDACTED_EMAIL]" },
      timeline: [{ summary: "收到运行时修复派单", payload: { event_id: "event" } }] },
    tools: { session_read: false, trajectory_read: false, retry_message: false, apply_action: false, runtime_inspect: true },
    blockedReasons: ["insufficient_evidence", "code_defect"],
  });
  expect(result.tools).not.toHaveProperty("bcs_session");
  for (const hidden of ["ticketDigest", "inputDigest", "ticket", "private", "assessmentReview", "noRecoveryReasons",
    "simulation", "effectRecheck", "session-recovery", "reviewCoverage", "teamPolicy", "example.org"]) {
    expect(JSON.stringify(result)).not.toContain(hidden);
  }
  expect(task.timeline[0].summary).toBe("private");
});

it("exposes session tools by engine, and permits actions only after approval", () => {
  const task = fixture();
  task.request.session_key = "session";
  expect(repairBootstrap(task, executions, "latest", deps).tools).toMatchObject({
    mcp_list_tools: true, session_read: true, retry_message: true, trajectory_read: true, bcs_session: true, apply_action: false,
  });
  task.request.target.engine = "TE";
  task.runtimeTarget = { target: { activeEngine: "teclaw" } } as RepairTask["runtimeTarget"];
  task.plan = { approvedAt: 1 } as RepairTask["plan"];
  task.phase = "apply";
  expect(repairBootstrap(task, executions, "latest", deps).tools).toMatchObject({
    mcp_list_tools: false, session_read: false, retry_message: true, trajectory_read: true, apply_action: true,
    supportedActionTypes: ["engine_operation"],
  });
});

it("retains goals and the last send fact without exposing raw tool inputs or outputs", () => {
  const task = fixture();
  const goals = { runtime: { effect: "unknown", evidence_ids: [] } };
  task.timeline = [{ kind: "assessment", payload: { goals } }, { kind: "operation", payload: {
    tool_call_id: "call", request: "private", result: { initial_message: true, status: "accepted", content: "private" },
  } }, ...Array.from({ length: 90 }, () => ({ kind: "operation", payload: {} }))] as RepairTask["timeline"];
  const { timeline } = repairBootstrap(task, executions, "latest", deps).task;
  expect(timeline).toHaveLength(60);
  expect(timeline).toContainEqual(expect.objectContaining({ kind: "assessment", payload: { goals } }));
  expect(JSON.stringify(timeline)).toContain("accepted");
  expect(JSON.stringify(timeline)).not.toContain("private");
});

it("returns the ended execution for a canceled task without changing the stored execution", () => {
  const task = fixture();
  task.status = "canceled";
  expect(repairBootstrap(task, executions, "latest", deps).task.execution.state).toBe("ended");
  expect(task.execution!.state).toBe("dispatching");
});
