import type { AgentToolCall } from "../../../repositories/repair/agent-tool-call-repository.js";
import { cronJobId } from "./session-identity.js";
import { parseBotRuntimeIdentity } from "@avernet/clawweb-shared/server/services/bot-runtime";
import { SessionRecoveryError } from "./errors.js";
import { containsSecret } from "@avernet/clawweb-shared/server/services/redaction";
import type { RecoveryRequest } from "./contracts.js";
import { RECOVERY_NO_RECOVERY_REASONS, RECOVERY_SELF_RECOVERY_TIMINGS, type RecoveryNoRecoveryClassification, type RecoveryOwnerHandoffContent, type RecoveryStoredTask } from "./task-contracts.js";
import { recoveryMessagePending } from "./result.js";
import { validateNoRecoveryEvidence } from "./no-recovery-evidence.js";
import { cronRunSessionId } from "./session-identity.js";

function invalid(message: string): never { throw new SessionRecoveryError(422, "invalid_session_recovery", message); }
function object(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) invalid("需要 JSON 对象");
  return value as Record<string, unknown>;
}
function text(value: unknown, field: string, max: number): string {
  if (typeof value !== "string" || !value.trim() || Array.from(value).length > max || value.includes("\0")) invalid(`${field} 无效`);
  if (containsSecret(value)) invalid(`${field} 不得包含凭据`);
  return value;
}
export function parseOwnerHandoffContent(raw: unknown): RecoveryOwnerHandoffContent {
  const value = object(raw);
  if (Object.keys(value).some(key => !["summary", "instructions", "reason"].includes(key))) invalid("Owner 交接说明只能包含 summary、instructions 和 reason");
  if (value.reason !== undefined && value.reason !== "owner_material_needed") invalid("未知的 Owner 转交原因");
  const summary = text(value.summary, "handoff.summary", 1024).trim();
  const instructions = text(value.instructions, "handoff.instructions", 1024).trim();
  if ([summary, instructions].some(item => Buffer.byteLength(item) > 1024)) invalid("Owner 交接说明的每项文本最多 1024 字节；简洁保留问题、完整处理事项和入口，调查经过留在原 summary 中");
  return { summary, instructions, ...(value.reason === "owner_material_needed" ? { reason: value.reason } : {}) };
}

export function isRecoveryTraceId(value: unknown): value is string {
  return typeof value === "string" && /^[A-Za-z0-9_-]{1,128}$/.test(value);
}

export function parseRequest(raw: unknown, options: { allowMissingSession?: boolean } = {}): RecoveryRequest {
  const body = object(raw), target = object(body.target);
  for (const key of Object.keys(body)) if (!["event_id", "tc_fault_label", "diagnosis", "target", "session_key", "session_id", "trace_id", "fault_at_ms", "diagnosed_at_ms", "delivery_key", "error_location", "execution_level"].includes(key)) invalid(`未知字段 ${key}`);
  for (const key of Object.keys(target)) if (!["bot_id", "entity_id", "env", "engine", "runtime_identity"].includes(key)) invalid(`未知 target 字段 ${key}`);
  if (target.env !== "pre" && target.env !== "prod") invalid("target.env 必须是 pre 或 prod");
  if (target.engine !== "OC" && target.engine !== "CC" && target.engine !== "TE") invalid("target.engine 必须是 OC、CC 或 TE");
  let runtimeIdentity;
  try { runtimeIdentity = parseBotRuntimeIdentity(target.runtime_identity); } catch { invalid("target.runtime_identity 无效"); }
  const botId = text(target.bot_id, "target.bot_id", 128), entityId = text(target.entity_id, "target.entity_id", 128);
  if (!/^[A-Za-z0-9_-]+$/.test(botId) || !/^[A-Za-z0-9_.@+-]+$/.test(entityId) || entityId.includes("..")) invalid("Bot 身份无效");
  const label = body.tc_fault_label === null ? null : text(body.tc_fault_label, "tc_fault_label", 128);
  const deliveryKey = text(body.delivery_key, "delivery_key", 128);
  if (!/^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/.test(deliveryKey)) invalid("delivery_key 必须为 1–128 位字母、数字或 _ . : -");
  const sessionKey = options.allowMissingSession && body.session_key === undefined
    ? "" : text(body.session_key, "session_key", 1024);
  if (!sessionKey && body.session_id !== undefined) invalid("session_id 需要 session_key");
  if (/[^\S ]/.test(sessionKey) || /[\r\n]/.test(sessionKey)) invalid("session_key 不得包含控制字符");
  if (sessionKey && target.engine === "OC" && !/^agent:[a-zA-Z0-9_-]+:.+/.test(sessionKey)) invalid("需要完整 session_key");
  const sessionId = body.session_id === undefined ? undefined : text(body.session_id, "session_id", 255);
  if (sessionId !== undefined && !/^[A-Za-z0-9_-]+$/.test(sessionId)) invalid("session_id 无效");
  const cronId = target.engine === "OC" ? cronRunSessionId(sessionKey) : undefined;
  if (sessionId && cronId && sessionId !== cronId) invalid("session_id 与 Cron session_key 不一致");
  const traceId = body.trace_id;
  if (traceId !== undefined && !isRecoveryTraceId(traceId)) invalid("trace_id 无效");
  const faultAtMs = body.fault_at_ms;
  if (faultAtMs !== undefined && (typeof faultAtMs !== "number" || !Number.isSafeInteger(faultAtMs) || faultAtMs <= 0)) invalid("fault_at_ms 无效");
  const diagnosedAtMs = body.diagnosed_at_ms;
  if (diagnosedAtMs !== undefined && (typeof diagnosedAtMs !== "number" || !Number.isSafeInteger(diagnosedAtMs) || diagnosedAtMs <= 0)) invalid("diagnosed_at_ms 无效");
  const errorLocation = body.error_location === undefined ? undefined : text(body.error_location, "error_location", 2048);
  const level = body.execution_level;
  if (level !== undefined && level !== "debug" && level !== "approval" && level !== "automatic") invalid("execution_level 必须是 debug、approval 或 automatic");
  return { ...(errorLocation === undefined ? {} : { error_location: errorLocation }),
    ...(level === undefined ? {} : { execution_level: level }), event_id: text(body.event_id, "event_id", 128), tc_fault_label: label, delivery_key: deliveryKey,
    diagnosis: text(body.diagnosis, "diagnosis", 8000), ...(sessionId === undefined ? {} : { session_id: sessionId }),
    ...(traceId === undefined ? {} : { trace_id: traceId }),
    ...(faultAtMs === undefined ? {} : { fault_at_ms: faultAtMs }),
    ...(diagnosedAtMs === undefined ? {} : { diagnosed_at_ms: diagnosedAtMs }),
    target: { bot_id: botId, entity_id: entityId, env: target.env, engine: target.engine, ...(runtimeIdentity ? { runtime_identity: runtimeIdentity } : {}) }, session_key: sessionKey };
}

const LEGACY_RECOVERY_TIMINGS = {
  self_recovered_before_diagnosis: "before_diagnosis",
  self_recovered_after_diagnosis_before_check: "after_diagnosis_before_check",
  self_recovered_during_check: "during_check",
  self_recovered_time_unknown: "unknown",
} as const;

/** Normalize old reports and read projections without rewriting historical Task JSON. */
export function noRecoveryClassification(raw: unknown, timing?: unknown): RecoveryNoRecoveryClassification | undefined {
  if (raw === undefined) {
    if (timing !== undefined && timing !== null) invalid("恢复时段仅用于 self_recovered 原因");
    return undefined;
  }
  if (typeof raw !== "string") invalid("未知的无需自愈细分原因");
  const legacy = Object.hasOwn(LEGACY_RECOVERY_TIMINGS, raw)
    ? LEGACY_RECOVERY_TIMINGS[raw as keyof typeof LEGACY_RECOVERY_TIMINGS] : undefined;
  const reason = legacy ? "self_recovered" : raw;
  if (!Object.hasOwn(RECOVERY_NO_RECOVERY_REASONS, reason)) invalid("未知的无需自愈细分原因");
  if (legacy && timing !== undefined && timing !== legacy) invalid("旧恢复原因与恢复时段冲突");
  if (reason !== "self_recovered") {
    if (timing !== undefined && timing !== null) invalid("恢复时段仅用于 self_recovered 原因");
    return { noRecoveryReason: reason as RecoveryNoRecoveryClassification["noRecoveryReason"], selfRecoveryTiming: null };
  }
  // Old workers can select the new main reason but do not yet send its separate timing.
  const resolved = legacy ?? (timing === undefined ? "unknown" : timing);
  if (typeof resolved !== "string" || !Object.hasOwn(RECOVERY_SELF_RECOVERY_TIMINGS, resolved)) invalid("未知的自行恢复时段");
  return { noRecoveryReason: "self_recovered", selfRecoveryTiming: resolved as RecoveryNoRecoveryClassification["selfRecoveryTiming"] };
}

/** Validate provenance and eligibility; business semantics stay in the existing summary and evidence. */
export function validateNoRecoveryClassification(task: RecoveryStoredTask, raw: unknown, evidenceIds: readonly string[], timing?: unknown): RecoveryNoRecoveryClassification | undefined {
  const classification = noRecoveryClassification(raw, timing);
  if (!classification) return undefined;
  if (task.simulation || task.level === "debug" || task.interventionStatus !== "none" || recoveryMessagePending(task)) {
    invalid("无需自愈细分原因仅用于已确认未干预、无待确认投递的真实任务");
  }
  const reads = new Set(task.timeline.filter(event => event.kind === "operation" && event.payload.status === "succeeded")
    .map(event => event.payload.raw_tool_call_id ?? event.payload.tool_call_id));
  if (!task.evidence.some(item => evidenceIds.includes(item.evidence_id)
    && ["session_read", "trajectory_read", "runtime_inspect"].includes(item.source) && reads.has(item.tool_call_id))) {
    invalid("无需自愈细分原因必须引用成功的现场读取证据");
  }
  validateNoRecoveryEvidence(task, classification.noRecoveryReason,
    new Set(task.evidence.filter(item => evidenceIds.includes(item.evidence_id)).map(item => item.tool_call_id)), classification.selfRecoveryTiming);
  return classification;
}

/** A later running job cannot justify waiting for the frozen failed run.
 * Read one existing audit receipt, not the live Bot; keep delivery concurrency guards unchanged.
 */
export async function validateCronWaitEvidence(task: RecoveryStoredTask, findCall: (id: string) => Promise<AgentToolCall | null>): Promise<void> {
  const cronId = task.request.target.engine === "OC" ? cronJobId(task.request.session_key) : undefined;
  const faultAt = task.request.fault_at_ms;
  if (!cronId || typeof faultAt !== "number" || !Number.isSafeInteger(faultAt) || faultAt <= 0) return;
  const path = `/api/cron/${cronId}`;
  const reads = task.timeline.filter(event => {
    const request = event.payload.request as { operation?: string; request?: { method?: string; path?: string } } | undefined;
    return event.kind === "operation" && event.payload.tool_name === "runtime_inspect" && event.payload.status === "succeeded"
      && request?.operation === "engine_read" && request.request?.method === "GET"
      && ["/api/cron/running", path].includes(request.request.path ?? "");
  });
  const latest = reads.at(-1);
  const id = latest?.payload.raw_tool_call_id ?? latest?.payload.tool_call_id;
  if (typeof id !== "string") return;
  const call = await findCall(id);
  if (!call || call.taskId !== task.taskId || call.toolName !== "runtime_inspect" || call.isWrite || call.status !== "succeeded") return;
  const result = call.result as { body?: { data?: { running?: Array<{ id?: string; running_at_ms?: number }>; id?: string; state?: { running_at_ms?: number } } } } | null;
  const data = result?.body?.data;
  const request = call.request as { request?: { path?: string } };
  const startedAt = request.request?.path === "/api/cron/running"
    ? (Array.isArray(data?.running) ? data.running.find(job => job?.id === cronId)?.running_at_ms : undefined)
    : data?.id === cronId ? data.state?.running_at_ms : undefined;
  if (typeof startedAt === "number" && Number.isSafeInteger(startedAt) && startedAt > faultAt) {
    throw new SessionRecoveryError(422, "cron_run_mismatch",
      "运行中的 Cron 启动时间晚于原故障，属于后续轮次，不能据此 wait_cron。核实原故障轮次的实际输出及剩余步骤；原会话仍不可续接时按真实限制收口，不绕过发送并发或会话定位校验。");
  }
}

export function validateNoInterventionRead(value: RecoveryStoredTask, input: { evidence_ids: string[] }) {
  const reads = new Set(value.timeline.filter(event => event.kind === "operation" && event.payload.status === "succeeded")
    .map(event => event.payload.raw_tool_call_id ?? event.payload.tool_call_id));
  if (!value.evidence.some(item => input.evidence_ids.includes(item.evidence_id)
    && ["session_read", "trajectory_read", "runtime_inspect"].includes(item.source) && reads.has(item.tool_call_id))) {
    invalid( "无需自愈需引用成功的现场读取，说明正常业务状态或适用的排除条件");
  }
}
