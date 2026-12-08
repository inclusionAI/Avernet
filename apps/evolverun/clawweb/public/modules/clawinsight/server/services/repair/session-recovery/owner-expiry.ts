import { SessionRecoveryError, scheduleUnavailable } from "./errors.js";
import { terminateRecoveryTask } from "./task-state.js";
import type { RecoveryStoredTask } from "./task-contracts.js";

export function ownerWaitIdentity(task: RecoveryStoredTask): string | undefined {
  if (task.status !== "waiting_owner") return;
  if (task.ownerRequest?.status === "pending") return `permission:${task.ownerRequest.requestId}`;
  if (task.phase === "apply" && task.plan && task.plan.approvedAt === null) return `plan:${task.plan.digest}`;
}

/** A possibly delivered create must receive a terminal update; known non-dispatch needs none. */
export function ownerCardMayExist(task: RecoveryStoredTask): boolean {
  const notSent = new Set(task.timeline.filter(event => event.kind === "notification" && (event.payload.dispatched === false || event.payload.state === "disabled"))
    .map(event => event.event_id));
  return task.timeline.some(event => event.kind === "notification" && event.payload.channel === "owner_card"
    && event.payload.operation === "create" && event.payload.state === "sending" && !notSent.has(`${event.event_id}-result`));
}

/** Called with the latest Task under its row lock. The caller commits before reporting expiry. */
export function expireOwnerWait(task: RecoveryStoredTask, now: number, enabled: boolean): RecoveryStoredTask | undefined {
  if (task.completionReason === "owner_timeout") throw ownerWaitExpired();
  const identity = ownerWaitIdentity(task);
  if (!enabled || !identity) return;
  if (typeof task.ownerDeadlineAt !== "number" || !Number.isFinite(task.ownerDeadlineAt)) throw scheduleUnavailable();
  if (now < task.ownerDeadlineAt) return;
  const request = task.ownerRequest?.status === "pending" ? task.ownerRequest : undefined;
  return { ...task, ...terminateRecoveryTask(task), completionReason: "owner_timeout",
    ...(request ? { ownerRequest: { ...request, status: "expired" as const },
      ...(ownerCardMayExist(task) ? { ownerCardExpiryUpdate: { requestId: request.requestId, attempts: 0, nextAttemptAt: now } } : {}) } : {}),
    timeline: [...task.timeline, { event_id: `owner-timeout:${identity}`, at_ms: now, kind: "termination", actor: "service",
      summary: "等待 Owner 处理超过24小时，自愈已过期", payload: { completion_reason: "owner_timeout", owner_wait: identity,
        deadline_at_ms: task.ownerDeadlineAt, execution_id: task.execution?.executionId } }] };
}

export const ownerWaitExpired = () => new SessionRecoveryError(409, "recovery_owner_wait_expired", "自愈已过期");
