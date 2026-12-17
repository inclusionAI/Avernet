import type { AgentExecutionService } from "../common/agent-execution.js";
import { bootstrapTimeline, bootstrapTools, planProtocol, redactLead } from "../common/bootstrap-context.js";
import { bootstrapEvidence } from "../common/bootstrap-evidence.js";
import type { RuntimeAgentDeps } from "../common/runtime-agent.js";
import { boundedSessionReadCoverage } from "../common/session-read-coverage.js";
import { hasRepairDelivery } from "./outcomes.js";
import type { RepairTask } from "./contracts.js";

/** Project only the authorized repair assignment, current action scope and audited evidence. */
export function repairBootstrap(
  task: RepairTask,
  executions: AgentExecutionService,
  deliveryKey: string,
  deps: RuntimeAgentDeps<RepairTask, never, never>,
) {
  const {
    ticketDigest: _digest,
    effectRecheck: _recheck,
    ...execution
  } = task.status === "canceled" ? executions.end(task.execution!) : task.execution!;
  const { target, session_key, session_id, event_id, delivery_key, fault_at_ms, trace_id, description, diagnosis } =
    task.request;
  const request = {
    target,
    session_key,
    session_id,
    event_id,
    delivery_key,
    fault_at_ms,
    trace_id,
    description: redactLead(description),
    ...(diagnosis ? { diagnosis: redactLead(diagnosis) } : {}),
  };
  const assessment = task.timeline.findLast((event) => event.kind === "assessment" && !!event.payload.goals);
  const timeline = bootstrapTimeline(
    task.timeline,
    (event) => (event.kind === "created" ? { ...event, summary: "收到运行时修复派单", payload: { event_id } } : event),
    assessment,
  );
  return {
    taskId: task.taskId,
    stepId: task.current.stepId,
    executionId: execution.executionId,
    deliveryKey,
    hasDelivery: hasRepairDelivery(task),
    task: {
      taskId: task.taskId,
      version: task.version,
      request,
      execution,
      current: task.current,
      status: task.status,
      phase: task.phase,
      runtimeTarget: task.runtimeTarget,
      ownerRequest: task.ownerRequest,
      ownerDeadlineAt: task.ownerDeadlineAt,
      judgment: task.judgment,
      plan: task.plan,
      delivery: task.delivery,
      observationDeadlineAt: task.observationDeadlineAt,
      requiresFreshObservation: task.requiresFreshObservation,
      sessionReadCoverage: boundedSessionReadCoverage(task.sessionReadCoverage ?? []),
      timeline,
      evidence: bootstrapEvidence(task.evidence, [], task.timeline),
    },
    handbook: { teamKey: null, chapters: [] },
    timings: { heartbeatSeconds: 20 },
    blockedReasons: ["insufficient_evidence", "code_defect"],
    ownerCooperationProtocol: "runtime-repair-owner/v1",
    ownerHandoffProtocol: "runtime-repair-handoff/v1",
    ownerHandoffReasons: ["owner_material_needed"],
    planProtocol,
    tools: {
      mcp_list_tools: target.engine !== "TE" && task.runtimeTarget?.target.activeEngine !== "teclaw",
      ...bootstrapTools(task, deps, {
        hasSession: !!session_key,
        readOnly: false,
        canWrite: true,
        canReadTrajectory: !!deps.trajectory,
      }),
    },
  };
}
