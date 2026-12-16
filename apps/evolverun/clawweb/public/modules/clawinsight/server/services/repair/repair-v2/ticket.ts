import { redactPersistableText } from "@avernet/clawweb-shared/server/services/redaction";
import type { RepairTask, RepairRequest, RepairOutcome } from "./contracts.js";
import type { RepairGoals } from "./outcomes.js";
import type { ExecutionTask } from "../common/execution-contracts.js";
export type RelatedTasks = {
  listForEvent(
    eventId: string,
    ownerId: string,
    isAdmin: boolean,
  ): Promise<
    (ExecutionTask & {
      interventionStatus?: string;
      final_summary?: string;
    })[]
  >;
};
export async function relatedRecovery(task: RepairTask, store: RelatedTasks) {
  const eventId = task.request.event_id;
  if (!eventId || !task.request.session_key || !task.runtimeTarget) return {};
  const { entity_id, bot_id } = task.request.target;
  const peers = await store.listForEvent(eventId, entity_id, false);
  const peer = peers.find(
    (other) =>
      !other.simulation &&
      other.level !== "debug" &&
      other.request.event_id === eventId &&
      other.controlPlaneEnvironment === task.controlPlaneEnvironment &&
      other.request.target.entity_id === entity_id &&
      other.request.target.bot_id === bot_id &&
      other.runtimeTarget?.fingerprint === task.runtimeTarget!.fingerprint &&
      other.request.session_key === task.request.session_key,
  );
  if (!peer) return {};
  return {
    relatedRecovery: {
      taskId: peer.taskId,
      phase: peer.phase,
      status: peer.status,
      intervention: peer.interventionStatus,
      effect: peer.judgment?.effect,
      summary: redactPersistableText(peer.final_summary ?? peer.judgment?.summary ?? peer.plan?.summary ?? "", 2000),
    },
  };
}

export function recoveryLogWindow(request: RepairRequest, endMs: number) {
  const end = Math.floor(endMs / 1000);
  if (!request.fault_at_ms) return { from: Math.max(1, end - 86400), to: end };
  const start = Math.min(end, Math.floor(request.fault_at_ms / 1000));
  const from = Math.max(1, start - 900);
  const to = start + 900;
  return { from, to: Math.min(end, from + 86400, Math.max(from + 1, to)) };
}

/** Execution completion alone never proves that the requested work was delivered. */
function repairOutcome(task: RepairTask, failureCode: unknown): RepairOutcome {
  if (task.status === "canceled") return "canceled";
  if (task.status === "waiting_owner") return "waiting_owner";
  if (task.status === "running") return "processing";
  if (task.status === "waiting_effect") return "unknown";
  switch (task.completionReason) {
    case "no_recovery_needed":
      return "no_action_needed";
    case "owner_handoff":
      return "owner_handoff";
    case "user_continued":
      return "user_continued";
    case "insufficient_evidence":
      return "need_more_info";
  }
  if (failureCode === "CODE_DEFECT") return "code_defect";
  if (task.status === "failed") return task.completionReason === "unresolved" ? "unresolved" : "failed";
  const goals = Object.values(task.judgment?.goals ?? {});
  return task.status === "completed" &&
    task.judgment?.effect === "recovered" &&
    goals.length > 0 &&
    goals.every((goal) => goal.effect === "recovered")
    ? "resolved"
    : "unresolved";
}

export function ticketView(task: RepairTask, publicBaseUrl: string) {
  const url = new URL("/evolve/repair-runs/" + task.taskId, publicBaseUrl);
  const waiting = task.status === "waiting_owner";
  const last = task.timeline.findLast(
    (event) =>
      ["assessment", "observation", "termination", "plan"].includes(event.kind) ||
      (event.kind === "execution" && event.payload.failure_code),
  );
  const goals =
    task.judgment?.goals ??
    (task.timeline.findLast((e) => e.kind === "assessment" && e.payload.goals)?.payload.goals as RepairGoals | undefined);
  const unresolved = Object.entries(goals ?? {})
    .filter(([, result]) => result.effect !== "recovered")
    .map(([goal]) => goal);
  const review = task.timeline.findLast((event) => event.kind === "annotation" && event.payload.layer === "effect");
  const outcome = repairOutcome(task, last?.payload.failure_code);
  return {
    ticketId: task.request.event_id,
    taskId: task.taskId,
    version: task.resultVersion,
    status: task.status,
    phase: task.phase,
    outcome,
    ...(goals ? { goals, unresolved } : {}),
    detailUrl: url.href,
    ...(review && {
      ownerReview: {
        correct: review.payload.correct,
        reason: redactPersistableText(review.payload.reason, 16000),
        evidenceIds: review.payload.evidence_ids ?? [],
      },
    }),
    summary: waiting
      ? task.ownerRequest?.status === "pending"
        ? task.ownerRequest.summary
        : task.plan?.summary
      : (task.final_summary ?? task.judgment?.summary ?? last?.summary),
    evidenceIds: [
      ...new Set([
        ...(task.judgment?.evidence_ids ?? []),
        ...(Array.isArray(last?.payload.evidence_ids) ? last.payload.evidence_ids : []),
      ]),
    ],
    nextActor:
      waiting || outcome === "owner_handoff"
        ? "owner"
        : outcome === "code_defect" || outcome === "need_more_info"
          ? "upstream"
          : undefined,
  };
}
