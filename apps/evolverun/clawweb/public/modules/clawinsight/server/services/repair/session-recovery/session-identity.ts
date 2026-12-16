import type { RecoveryStoredTask } from "./task-contracts.js";

/** The same frozen binding used by session reads and delivery. */
export function originalRecoverySessionId(task: Pick<RecoveryStoredTask, "request" | "timeline">): string | undefined {
  const requested = task.request.session_id ?? (task.request.target.engine === "OC" ? cronRunSessionId(task.request.session_key) : undefined);
  if (requested) return requested;
  const source = task.timeline?.find(event => event.kind === "operation" && (event.payload.result as Record<string, unknown>)?.session_id);
  return source ? String((source.payload.result as Record<string, unknown>).session_id) : undefined;
}

/** Only the complete OpenClaw Cron-run key proves a physical transcript identity. */
export function cronRunSessionId(sessionKey: string): string | undefined {
  return /^agent:[A-Za-z0-9_-]+:cron:[A-Za-z0-9_-]+:run:([A-Za-z0-9_-]+)$/.exec(sessionKey)?.[1];
}

/** Cron identity is scoped to its Agent; ordinary conversations do not match. */
export function cronJobId(sessionKey: string): string | undefined {
  return /^agent:[A-Za-z0-9_-]+:cron:([A-Za-z0-9_-]+)(?::run:[A-Za-z0-9_-]+)?$/.exec(sessionKey)?.[1];
}

/** A direct Cron execution may be stored under its job-level conversation key. */
export function cronConversationKey(sessionKey: string, sessionId: string | undefined): string {
  const match = /^(agent:[A-Za-z0-9_-]+:cron:[A-Za-z0-9_-]+):run:([A-Za-z0-9_-]+)$/.exec(sessionKey);
  return match && match[2] === sessionId ? match[1] : sessionKey;
}

/** Identify session history accessed through file and engine inspection tools. */
export function targetsSessionHistory(body: Record<string, unknown>): boolean {
  const candidate = JSON.stringify(body.operation === "engine_read" ? body.request : body.path ?? "");
  return /(?:\.openclaw\/agents\/[^/]+\/sessions|\.claude\/projects|\/(?:sessions|trajectories)(?:[\/?."\s]|$))/i.test(candidate);
}
