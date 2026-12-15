import { createHash } from "node:crypto";
import { containsSecret, redactPersistableText } from "@avernet/clawweb-shared/server/services/redaction";
import type { RecoveryRequest } from "../session-recovery/contracts.js";
import type { RecoveryStoredTask } from "../session-recovery/task-contracts.js";
import { SessionRecoveryError } from "../session-recovery/errors.js";
import { parseRequest } from "../session-recovery/validation.js";

export interface RepairTicket {
  caller: string;
  ticketId: string;
  source: string;
  description: string;
  expected?: string;
  errorText?: string;
  evidenceRefs?: string[];
  diagnosis?: string;
  until?: number;
  diagnosisEventId?: string;
}

export type TicketRequest = RecoveryRequest & { ticket: RepairTicket };
export type TicketCallback = (task: RecoveryStoredTask) => void;
export type RepairTicketApi = {
  submit(request: TicketRequest, signal: AbortSignal): Promise<{ task_id: string }>;
  find(taskId: string): Promise<RecoveryStoredTask | null>;
};

function invalid(field: string): never {
  throw new SessionRecoveryError(422, "invalid_repair_ticket", "无效的派单字段 " + field);
}

function text(value: unknown, field: string, limit: number): string {
  if (typeof value !== "string" || !value.trim() || Buffer.byteLength(value) > limit || containsSecret(value)
    || value.includes("\0")) invalid(field);
  return redactPersistableText(value.trim(), limit);
}

function id(value: unknown, field: string): string {
  if (typeof value !== "string" || !/^[A-Za-z0-9_.:-]{1,128}$/.test(value)) invalid(field);
  return value;
}

const fields = new Set(["ticketId", "source", "target", "description", "expected", "occurredAt", "timeRange",
  "sessionKey", "sessionId", "traceId", "errorText", "evidenceRefs", "diagnosis", "diagnosisEventId"]);

export function parseTicket(raw: unknown, caller: string): TicketRequest {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) invalid("body");
  const input = raw as Record<string, unknown>;
  for (const key of Object.keys(input)) if (!fields.has(key)) invalid("body");
  const ticketId = id(input.ticketId, "ticketId");
  const range = input.timeRange as Record<string, unknown> | undefined;
  if (range !== undefined && (!range || input.occurredAt !== undefined || Object.keys(range).sort().join() !== "from,to"
    || typeof range.to !== "number" || !Number.isSafeInteger(range.to) || typeof range.from !== "number"
    || range.to <= range.from)) invalid("timeRange");
  const at = range?.from ?? input.occurredAt;
  if (typeof at !== "number" || !Number.isSafeInteger(at) || at <= 0) invalid("occurredAt");
  const refs = input.evidenceRefs;
  if (refs !== undefined && (!Array.isArray(refs) || refs.length > 16)) invalid("evidenceRefs");
  const ticket: RepairTicket = {
    caller, ticketId, source: id(input.source, "source"), description: text(input.description, "description", 4000),
    ...(input.expected !== undefined && { expected: text(input.expected, "expected", 2000) }),
    ...(input.errorText !== undefined && { errorText: text(input.errorText, "errorText", 1000) }),
    ...(input.diagnosis !== undefined && { diagnosis: text(input.diagnosis, "diagnosis", 2000) }),
    ...(refs && { evidenceRefs: refs.map(ref => id(ref, "evidenceRefs")) }),
    ...(range && { until: range.to as number }),
    ...(input.diagnosisEventId !== undefined && { diagnosisEventId: id(input.diagnosisEventId, "diagnosisEventId") }),
  };
  // Scope retries to the verified service, never to a caller-supplied identity.
  const key = "rv2-" + createHash("sha256").update(JSON.stringify([caller, ticketId])).digest("hex");
  const request = parseRequest({ event_id: key, delivery_key: key, diagnosis: "Repair V2", tc_fault_label: null,
    target: input.target, session_key: input.sessionKey, session_id: input.sessionId, trace_id: input.traceId,
    fault_at_ms: at, execution_level: "approval" }, { allowMissingSession: true });
  return { ...request, ticket };
}

export async function relatedRecovery(task: RecoveryStoredTask,
  store: Pick<import("../session-recovery/task-contracts.js").RecoveryTaskStore, "listForEvent">) {
  const eventId = task.request.ticket?.diagnosisEventId;
  if (!eventId || !task.request.session_key || !task.runtimeTarget) return {};
  const { entity_id, bot_id } = task.request.target;
  const peers = await store.listForEvent(eventId, entity_id, false);
  const peer = peers.find(other => !other.request.ticket && !other.simulation && other.level !== "debug"
    && other.request.event_id === eventId && other.controlPlaneEnvironment === task.controlPlaneEnvironment
    && other.request.target.entity_id === entity_id && other.request.target.bot_id === bot_id
    && other.runtimeTarget?.fingerprint === task.runtimeTarget!.fingerprint
    && other.request.session_key === task.request.session_key);
  if (!peer) return {};
  return { relatedRecovery: { taskId: peer.taskId, phase: peer.phase, status: peer.status,
    intervention: peer.interventionStatus, effect: peer.judgment?.effect,
    summary: redactPersistableText(peer.final_summary ?? peer.judgment?.summary ?? peer.plan?.summary ?? "", 2000) } };
}

export function recoveryLogWindow(request: RecoveryRequest, endMs: number) {
  const end = Math.floor(endMs / 1000);
  if (!request.ticket || !request.fault_at_ms) return { from: Math.max(1, end - 86400), to: end };
  const start = Math.min(end, Math.floor(request.fault_at_ms / 1000));
  const from = Math.max(1, start - (request.ticket.until ? 0 : 900));
  const to = request.ticket.until ? Math.ceil(request.ticket.until / 1000) : start + 900;
  return { from, to: Math.min(end, from + 86400, Math.max(from + 1, to)) };
}

export function ticketView(task: RecoveryStoredTask, publicBaseUrl: string) {
  const ticket = task.request.ticket!;
  const url = new URL("/insight", publicBaseUrl);
  url.searchParams.set("module", "monitoring");
  url.searchParams.set("recoveryTaskId", task.taskId);
  const waiting = task.status === "waiting_owner";
  const last = task.timeline.findLast(event => ["assessment", "observation", "termination", "plan"].includes(event.kind)
    || event.kind === "execution" && event.payload.failure_code);
  const review = task.timeline.findLast(event => event.kind === "annotation" && event.payload.layer === "effect");
  const outcome = task.status === "canceled" ? "canceled" : waiting ? "waiting_owner"
    : task.status === "running" ? "processing" : task.status === "waiting_effect" ? "unknown"
    : task.completionReason === "no_recovery_needed" ? "no_action_needed"
    : task.completionReason === "owner_handoff" ? "owner_handoff"
    : task.completionReason === "user_continued" ? "user_continued"
    : task.status === "completed" && task.judgment?.effect === "recovered" ? "resolved"
    : last?.payload.failure_code === "CODE_DEFECT" ? "code_defect"
    : task.completionReason === "insufficient_evidence" ? "need_more_info" : "unresolved";
  return { ticketId: ticket.ticketId, taskId: task.taskId, version: task.version, status: task.status,
    phase: task.phase, outcome, detailUrl: url.href,
    ...(review && { ownerReview: { correct: review.payload.correct, reason: redactPersistableText(review.payload.reason, 16000),
      evidenceIds: review.payload.evidence_ids ?? [] } }),
    summary: waiting ? task.ownerRequest?.summary ?? task.plan?.summary
      : task.final_summary ?? task.judgment?.summary ?? last?.summary,
    evidenceIds: task.judgment?.evidence_ids ?? [], nextActor: waiting || outcome === "owner_handoff" ? "owner"
      : outcome === "code_defect" || outcome === "need_more_info" ? "upstream" : undefined };
}
