import type { AgentToolCall } from "../../../repositories/repair/agent-tool-call-repository.js";
import type { RecoveryNoRecoveryReason, RecoverySelfRecoveryTiming, RecoveryStoredTask } from "./task-contracts.js";
import { SessionRecoveryError } from "./errors.js";
import { cronJobId, cronRunSessionId } from "./session-identity.js";

/** Bounds from returned records only. They do not assert business success or complete coverage. */
export type NoRecoveryReadFact = {
  callId: string;
  source: "session_read" | "trajectory_read" | "runtime_inspect";
  readAtMs?: number;
  traceId?: string;
  sessionId?: string;
  sessionKey?: string;
  eventStartAtMs?: number;
  eventEndAtMs?: number;
  hasOutput: boolean;
  failureTimesMs?: number[];
  failedOutput?: true;
};
type ReadCall = Pick<AgentToolCall, "callId" | "toolName" | "status" | "isWrite" | "request" | "result">;
type Event = { start?: number; end?: number; tool: boolean };
const object = (value: unknown): Record<string, unknown> => value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
const positive = (value: unknown): value is number => typeof value === "number" && Number.isSafeInteger(value) && value > 0;
const text = (value: unknown): string | undefined => typeof value === "string" && value.length > 0 ? value : undefined;
const items = (value: unknown): unknown[] => Array.isArray(value) ? value : [];
function timestamp(value: unknown): number | undefined {
  if (positive(value)) return value;
  const parsed = typeof value === "string" && /(?:Z|[+-]\d\d:\d\d)$/.test(value) ? Date.parse(value) : NaN;
  return positive(parsed) ? parsed : undefined;
}
function structuredFailure(value: unknown): boolean {
  if (typeof value === "string") {
    try { value = JSON.parse(value); } catch { return false; }
  }
  const result = object(value);
  return result.isError === true || result.status === "error" || result.status === "failed"
    || typeof result.exit_code === "number" && result.exit_code !== 0;
}
function hasOutputContent(value: unknown): boolean {
  if (typeof value === "string") return value.trim().length > 0;
  if (typeof value === "number" || typeof value === "boolean") return true;
  if (Array.isArray(value)) return value.some(hasOutputContent);
  const part = object(value);
  if (part.type === "text") return hasOutputContent(part.text);
  return Object.entries(part).some(([key, content]) => key !== "type" && hasOutputContent(content));
}
function failedContent(content: unknown): boolean {
  return structuredFailure(content) || items(content).some(item => object(item).type === "text" && structuredFailure(object(item).text));
}
function messageReceipts(record: Record<string, unknown>): Array<{ content: unknown; failed: boolean }> {
  const message = object(record.message), role = message.role ?? record.type;
  if (role === "user") {
    // CC tool returns are user-role blocks, distinct from a real user message.
    return items(message.content).map(object).filter(part => part.type === "tool_result")
      .map(part => ({ content: part.content, failed: part.is_error === true || failedContent(part.content) }));
  }
  if (role === "toolResult") return [{ content: message.content, failed: message.isError === true || failedContent(message.content) }];
  if (role !== "assistant") return [];
  const content = Array.isArray(message.content) ? message.content.filter(part =>
    !["tool_use", "toolCall", "thinking", "redacted_thinking"].includes(String(object(part).type))) : message.content;
  return [{ content, failed: false }];
}

/** Reuse the ledger already hydrated for intervention checks; no extra reads or persisted state. */
export function noRecoveryReadFacts(calls: readonly ReadCall[]): NoRecoveryReadFact[] {
  const reads = calls.filter(call => !call.isWrite && call.status === "succeeded");
  const events = new Map<string, Event>();
  for (const call of reads) {
    if (call.toolName !== "trajectory_read") continue;
    const result = object(call.result), request = object(call.request), trace = object(result.trace);
    for (const raw of items(result.observations)) {
      const event = object(raw), traceId = text(event.traceId) ?? text(trace.traceId) ?? text(request.trace_id);
      if (!traceId || !text(event.observationId)) continue;
      events.set(`${traceId}:${event.observationId}`, { start: timestamp(event.startTimeMs), end: timestamp(event.endTimeMs), tool: event.type === "TOOL" });
    }
  }
  return reads.flatMap<NoRecoveryReadFact>(call => {
    const result = object(call.result), request = object(call.request);
    const readAtMs = timestamp(result.recorded_at_ms);
    if (call.toolName === "session_read") {
      const records = [...items(result.messages), ...items(result.failure_context)].map(item => object(object(item).record));
      const receipts = records.flatMap(record => messageReceipts(record).map(receipt => ({ ...receipt,
        at: timestamp(record.timestamp ?? object(record.message).timestamp) })));
      const outputs = receipts.filter(receipt => hasOutputContent(receipt.content));
      const usable = outputs.filter(receipt => !receipt.failed);
      const times = usable.map(receipt => receipt.at).filter(positive);
      const failures = receipts.filter(receipt => receipt.failed).map(receipt => receipt.at).filter(positive);
      if (!records.length) return [];
      return [{ callId: call.callId, source: "session_read" as const, readAtMs, sessionId: text(result.session_id),
        eventStartAtMs: times.length ? Math.min(...times) : undefined, eventEndAtMs: times.length ? Math.max(...times) : undefined,
        hasOutput: outputs.length > 0, ...(outputs.length && !usable.length ? { failedOutput: true } : {}),
        ...(failures.length ? { failureTimesMs: [...new Set(failures)] } : {}) }];
    }
    if (call.toolName === "runtime_inspect") {
      const body = object(result.body), data = object(body.data);
      const runs = items(data.runs ?? body.entries ?? (Array.isArray(body.data) ? body.data : undefined));
      return runs.flatMap<NoRecoveryReadFact>(raw => {
        const run = object(raw), end = timestamp(run.finishedAtMs ?? run.endTimeMs);
        if (!run.output || !(text(run.traceId) || text(run.sessionId) || text(run.session_id) || text(run.sessionKey))) return [];
        return [{ callId: call.callId, source: "runtime_inspect", readAtMs, traceId: text(run.traceId),
          sessionId: text(run.sessionId) ?? text(run.session_id), sessionKey: text(run.sessionKey), eventEndAtMs: end, hasOutput: true,
          ...(run.status === "error" || run.status === "failed" ? { failedOutput: true, ...(end ? { failureTimesMs: [end] } : {}) } : {}) }];
      });
    }
    if (call.toolName !== "trajectory_read") return [];
    const trace = object(result.trace), traceId = text(trace.traceId) ?? text(result.trace_id) ?? text(request.trace_id);
    const observation = text(request.observation_id);
    if (request.field !== undefined) {
      if (result.found === false || typeof result.content !== "string" || !result.content.trim() || result.content.trim() === "null") return [];
      const event = observation ? (traceId ? events.get(`${traceId}:${observation}`) : undefined)
        : { start: timestamp(trace.startTimeMs), end: timestamp(trace.endTimeMs), tool: false };
      return [{ callId: call.callId, source: "trajectory_read" as const, readAtMs, traceId,
        sessionId: text(trace.sessionId), eventStartAtMs: event?.start, eventEndAtMs: event?.end,
        hasOutput: request.field === "output",
        ...(request.field === "output" && event?.tool && structuredFailure(result.content) ? { failedOutput: true, ...(positive(event.end) ? { failureTimesMs: [event.end] } : {}) } : {}) }];
    }
    const observations = items(result.observations).map(object);
    if (!observations.length) return [];
    const starts = observations.map(event => timestamp(event.startTimeMs)).filter(positive);
    const ends = observations.map(event => timestamp(event.endTimeMs)).filter(positive);
    return [{ callId: call.callId, source: "trajectory_read" as const, readAtMs, traceId, sessionId: text(trace.sessionId),
      eventStartAtMs: starts.length ? Math.min(...starts) : undefined, eventEndAtMs: ends.length ? Math.max(...ends) : undefined, hasOutput: false }];
  });
}

function invalid(message: string): never { throw new SessionRecoveryError(422, "invalid_session_recovery", message); }
/** Reject provable contradictions. Recovery, fault identity and policy applicability remain evidence-based Agent judgments. */
export function validateNoRecoveryEvidence(task: RecoveryStoredTask, reason: RecoveryNoRecoveryReason, callIds: ReadonlySet<string>, timing?: RecoverySelfRecoveryTiming | null): void {
  const facts = task.noRecoveryReadFacts ?? [];
  const cited = facts.filter(fact => callIds.has(fact.callId));
  const request = task.request;
  const cron = cronJobId(request.target.engine === "TE" ? request.session_key.replace(/:user:[^:]+$/, "") : request.session_key);
  const sessionId = request.session_id ?? cronRunSessionId(request.session_key);
  const original = (fact: NoRecoveryReadFact) => request.target.engine === "TE"
    ? !!request.trace_id && fact.traceId === request.trace_id
    : !!sessionId && (fact.sessionId ? fact.sessionId === sessionId : !!fact.sessionKey && cronRunSessionId(fact.sessionKey) === sessionId);
  if (reason === "diagnosis_unfounded" && positive(request.fault_at_ms)
    && cited.some(fact => fact.failureTimesMs?.includes(request.fault_at_ms!) && (request.trace_id ? fact.traceId === request.trace_id : original(fact)))) {
    invalid("被指故障的原始回执明确失败，不能归为故障不成立；核实是否已自行恢复，或问题仍在且有明确策略允许不干预");
  }
  if (reason !== "self_recovered") return;
  const relevant = cron ? facts.filter(original) : facts;
  const proofs = cited.filter(fact => fact.hasOutput && !fact.failedOutput && (!cron || original(fact)));
  if (!proofs.length) invalid(cron
    ? "自行恢复必须引用原Cron故障轮次的实际输出；运行列表、后续轮次正常和仅有轨迹索引不能证明原轮次恢复"
    : "自行恢复必须引用原任务的实际执行输出；读取索引、输入或失败回执不能证明已经恢复");
  if (timing === "unknown" || timing === undefined) return;
  if (!positive(request.diagnosed_at_ms)) invalid("缺少诊断完成时间，不能划分恢复时间；恢复事实已确认时使用self_recovery_timing=unknown，不能用故障或任务创建时间代替");
  const timed = proofs.filter(fact => positive(fact.eventEndAtMs) && positive(fact.readAtMs) && fact.eventEndAtMs <= fact.readAtMs);
  const times = timed.map(fact => fact.eventEndAtMs!);
  if (!times.length) invalid("恢复时间分段需要引用带原始事件时间的实际输出；读取时间不能代替恢复时间，仅时间无法确认时使用self_recovery_timing=unknown");
  if (timing === "before_diagnosis" && timed.every(fact => (fact.eventStartAtMs ?? fact.eventEndAtMs!) > request.diagnosed_at_ms!)) {
    invalid("引用的原始输出均发生在诊断完成后，不能标成诊断完成前恢复；重新核对实际恢复事件");
  }
  if (timing !== "before_diagnosis" && times.every(time => time <= request.diagnosed_at_ms!)) {
    invalid("引用的原始输出均早于或等于诊断完成时间，不能标成诊断后或检查期间恢复；不要将故障时间当作诊断完成时间");
  }
  // A nonempty original read is only a lower bound: it does not prove that it covered the fault.
  // Thus do not infer recovery or exact first-effective-check time from this bound.
  const reads = relevant.map(fact => fact.readAtMs).filter(positive);
  if (timing === "during_check" && reads.length && times.every(time => time <= Math.min(...reads))) {
    invalid("原始输出早于本Task全部非空原现场读取，不能标成检查期间恢复；跨阶段和AIS重试不重置首次核查");
  }
}
