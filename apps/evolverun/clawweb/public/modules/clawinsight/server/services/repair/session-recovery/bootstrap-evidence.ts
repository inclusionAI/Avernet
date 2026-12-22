import { originalRecoverySessionId } from "../common/session-identity.js";
import type { AgentToolCall } from "../../../repositories/repair/agent-tool-call-repository.js";
import type { RecoveryStoredTask } from "./task-contracts.js";

import type { TrajectoryIndexRead } from "../common/bootstrap-evidence.js";
export type { TrajectoryIndexRead } from "../common/bootstrap-evidence.js";

/** Retain references from the audit already loaded by hydration, without comparing bodies. */
export function trajectoryIndexReads(calls: readonly AgentToolCall[]): TrajectoryIndexRead[] {
  let afterWriteCallId = "";
  return calls.flatMap(call => {
    if (call.isWrite) afterWriteCallId = call.callId;
    const request = call.request as Record<string, unknown> | null;
    const result = call.result as TrajectoryIndexRead["result"] | null;
    if (call.toolName !== "trajectory_read" || call.isWrite || call.status !== "succeeded"
      || !request || !result || result.read_scope !== "traces" || !Array.isArray(result.traces)
      || request.trace_id !== undefined || request.field !== undefined || request.observation_id !== undefined
      || !Number.isSafeInteger(result.recorded_at_ms)) return [];
    return [{ callId: call.callId, executionId: call.executionId, afterWriteCallId,
      authorizationScopeDigest: call.authorizationScopeDigest, request, result }];
  });
}

/** Distinct returned content positions, independent of read IDs, ordering and paging. */
type Page = NonNullable<NonNullable<RecoveryStoredTask["noRecoveryReadFacts"]>[number]["contentRange"]>;
function contentSize(pages: Page[]): number {
  const ends = new Map<string, number>();
  let size = 0;
  for (const { key, start, end } of pages.sort((a, b) => a.start - b.start)) {
    const prior = ends.get(key) ?? 0;
    size += Math.max(0, end - Math.max(prior, start));
    ends.set(key, Math.max(end, prior));
  }
  return size;
}

/** Preserve the original physical session even when only a session key was
 * supplied. Keep different traces separate until the worker freezes one. */
export function reviewCoverage(task: Pick<RecoveryStoredTask, "request" | "timeline" | "sessionReadCoverage" | "noRecoveryReadFacts">) {
  const sessionId = originalRecoverySessionId(task);
  const lines = task.sessionReadCoverage?.find(item => item.session_id === sessionId)?.provided_ranges ?? [];
  const traces = new Map<string, Page[]>();
  for (const fact of task.noRecoveryReadFacts ?? []) {
    if (!fact.contentRange || !fact.traceId || (sessionId && fact.sessionId && sessionId !== fact.sessionId)) continue;
    if (task.request.trace_id ? task.request.trace_id !== fact.traceId : !sessionId || sessionId !== fact.sessionId) continue;
    const pages = traces.get(fact.traceId) ?? [];
    pages.push(fact.contentRange);
    traces.set(fact.traceId, pages);
  }
  return { sessionId, sessionLines: lines.reduce((total, [start, end]) => total + end - start + 1, 0),
    traceChars: Object.fromEntries([...traces].map(([id, pages]) => [id, contentSize(pages)])) };
}
