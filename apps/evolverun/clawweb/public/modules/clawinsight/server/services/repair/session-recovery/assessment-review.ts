import { createHash } from "node:crypto";
import { containsSecret } from "@avernet/clawweb-shared/server/services/redaction";
import type { AgentToolCall } from "../../../repositories/repair/agent-tool-call-repository.js";
import type { RecoveryStoredTask, RecoveryNoRecoveryReason, RecoverySelfRecoveryTiming } from "./task-contracts.js";
import { originalRecoverySessionId } from "../common/session-identity.js";
import { noRecoveryClassification, validateNoRecoveryClassification } from "./validation.js";
import { SessionRecoveryError } from "./errors.js";

export const ASSESSMENT_REVIEW_PROTOCOL = "session-recovery-assessment/v1";
export const ASSESSMENT_REVIEW_CORRECTIONS = "session-recovery-assessment-corrections/v1";
type Check = { requirement: string; observation: string; status: "supported" | "contradicted" | "unknown"; evidenceToolCallIds: string[] };
type Correction = { reviewId: string; checkIndex: number; disposition: "rechecked" | "not_required" | "unresolved";
  newCheckIndex?: number; reason: string; evidenceToolCallIds: string[] };
export type AssessmentReview = {
  object: { messageId: string; traceId?: never; observationId?: never } | { traceId: string; observationId?: string; messageId?: never };
  checks: Check[];
  basis: "completion" | "non_intervention";
  policy?: { condition: string; evidenceToolCallIds: string[] };
  corrections?: Correction[];
  partial?: true;
  resolution?: { decision: "no_recovery_needed"; no_recovery_reason: RecoveryNoRecoveryReason;
    self_recovery_timing?: RecoverySelfRecoveryTiming; final_summary: string };
};
const object = (value: unknown): Record<string, unknown> => value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {};
function invalid(message: string): never { throw new SessionRecoveryError(422, "invalid_assessment_review", message); }
function text(value: unknown, max = 1000): value is string { return typeof value === "string" && !!value.trim() && value.length <= max; }
function fields(value: Record<string, unknown>, names: string[]): void {
  if (Object.keys(value).some(key => !names.includes(key))) invalid("核查包含未声明字段");
}
function references(value: unknown): value is string[] {
  return Array.isArray(value) && value.length > 0 && value.length <= 20 && value.every(id => text(id, 64)) && new Set(value).size === value.length;
}
export function isReviewProgress(payload: Record<string, unknown>): boolean {
  return object(payload.assessmentReview).partial === true;
}

function requiresPolicy(review: AssessmentReview): boolean {
  return review.checks.some(check => check.status !== "supported")
    || !!review.corrections?.some(correction => correction.disposition === "unresolved");
}

function validateResolution(review: AssessmentReview): void {
  const resolution = object(review.resolution);
  fields(resolution, ["decision", "no_recovery_reason", "self_recovery_timing", "final_summary"]);
  const reason = resolution.no_recovery_reason;
  const classification = noRecoveryClassification(reason, resolution.self_recovery_timing);
  if (resolution.decision !== "no_recovery_needed" || !text(resolution.final_summary, 2000)
    || !classification || classification.noRecoveryReason !== reason
    || (reason === "self_recovered" && (review.basis !== "completion" || !resolution.self_recovery_timing))
    || (classification.noRecoveryReason.startsWith("policy_") && review.basis !== "non_intervention")
    || (requiresPolicy(review) && !classification.noRecoveryReason.startsWith("policy_"))) invalid("结案决定必须有对应的完成依据或明确的不干预策略");
}

export function parseAssessmentReview(value: unknown): AssessmentReview {
  const review = object(value), target = object(review.object);
  fields(review, ["object", "checks", "basis", "policy", "corrections", "partial", "resolution"]); fields(target, ["messageId", "traceId", "observationId"]);
  if (!(text(target.messageId, 255) && target.traceId === undefined && target.observationId === undefined
    || text(target.traceId, 255) && target.messageId === undefined && (target.observationId === undefined || text(target.observationId, 255)))
    || !Array.isArray(review.checks) || !review.checks.length || review.checks.length > 12
    || typeof review.basis !== "string" || !["completion", "non_intervention"].includes(review.basis)
    || JSON.stringify(value).length > 16000 || containsSecret(JSON.stringify(value))) invalid("核查需要真实对象、公开核查项和分流依据");
  for (const item of review.checks) {
    const check = object(item); fields(check, ["requirement", "observation", "status", "evidenceToolCallIds"]);
    if (!text(check.requirement) || !text(check.observation) || typeof check.status !== "string" || !["supported", "contradicted", "unknown"].includes(check.status)
      || !references(check.evidenceToolCallIds)) invalid("核查项需要要求、核实事实、结果及读取引用");
  }
  if (review.corrections !== undefined) {
    if (!Array.isArray(review.corrections) || !review.corrections.length || review.corrections.length > 12) invalid("补正需要逐项引用本轮争议");
    const seen = new Set<string>();
    for (const item of review.corrections) {
      const correction = object(item);
      fields(correction, ["reviewId", "checkIndex", "disposition", "newCheckIndex", "reason", "evidenceToolCallIds"]);
      if (!text(correction.reviewId, 255) || !Number.isInteger(correction.checkIndex) || Number(correction.checkIndex) < 0
        || typeof correction.disposition !== "string" || !["rechecked", "not_required", "unresolved"].includes(correction.disposition)
        || !text(correction.reason) || !references(correction.evidenceToolCallIds)) invalid("补正需要合法的旧核查项、处置依据和读取引用");
      const key = JSON.stringify([correction.reviewId, correction.checkIndex]);
      if (seen.has(key)) invalid("同一争议不能重复处置");
      seen.add(key);
      if (correction.newCheckIndex !== undefined && (!Number.isInteger(correction.newCheckIndex)
        || Number(correction.newCheckIndex) < 0 || Number(correction.newCheckIndex) >= review.checks.length)) invalid("补正的新核查项索引无效");
      if (correction.disposition === "rechecked" && (correction.newCheckIndex === undefined
        || object(review.checks[Number(correction.newCheckIndex)]).status !== "supported")) invalid("重新核实通过必须指向本记录的 supported 核查项");
      if (correction.disposition === "unresolved" && correction.newCheckIndex !== undefined
        && object(review.checks[Number(correction.newCheckIndex)]).status === "supported") invalid("未解除争议不能同时声称已满足");
    }
  }
  if (review.policy !== undefined) {
    const policy = object(review.policy); fields(policy, ["condition", "evidenceToolCallIds"]);
    if (!text(policy.condition) || !references(policy.evidenceToolCallIds)) invalid("保留问题不干预需要适用条件与证据");
  }
  if (review.basis === "non_intervention" && review.policy === undefined) invalid("不干预核查需要正常等待或适用策略的独立依据");
  if (review.partial !== undefined && (review.partial !== true || review.resolution !== undefined
    || review.basis !== "completion" || review.corrections !== undefined || review.policy !== undefined
    || review.checks.some(check => object(check).status !== "supported"))) invalid("阶段进度只保存已核实项；争议请用完整核查记录");
  if (review.resolution !== undefined) validateResolution(review as AssessmentReview);
  return value as AssessmentReview;
}

function remoteReadIds(task: RecoveryStoredTask): string[] {
  return task.timeline.filter(event => event.kind === "operation" && event.payload.status === "succeeded"
    && task.evidence.some(item => item.tool_call_id === (event.payload.raw_tool_call_id ?? event.payload.tool_call_id)
      && ["session_read", "trajectory_read", "runtime_inspect", "logs_search"].includes(item.source)))
    .map(event => String(event.payload.raw_tool_call_id ?? event.payload.tool_call_id));
}
/** Remote evidence reads and Owner feedback invalidate a review, not heartbeats or handbook reads. */
export function assessmentReviewWatermark(task: RecoveryStoredTask): string {
  const reads = remoteReadIds(task);
  return createHash("sha256").update(JSON.stringify([task.execution?.executionId, task.request.session_id,
    task.request.session_key, task.request.trace_id, task.simulation?.inputDigest, task.ownerRequest?.feedback,
    task.requiresFreshObservation === true, reads])).digest("hex");
}

/** Bound accumulated work before writing it. Repeat registration of the
 * same source at the same watermark is handled by the idempotency check. */
function checkCapacity(task: RecoveryStoredTask, review: AssessmentReview, source: unknown, watermark: string) {
  const partial = new Set<string>();
  let disputes = 0;
  for (const event of task.timeline) {
    const payload = event.payload;
    const prior = payload.assessmentReview as AssessmentReview | undefined;
    if (event.kind !== "observation" || event.actor !== "agent" || !prior
      || payload.reviewExecutionId !== task.execution?.executionId || payload.reviewSessionId !== (task.execution?.ccSessionId ?? null)
      || event.at_ms <= (task.ownerRequest?.feedback?.atMs ?? -1)
      || !["messageId", "traceId", "observationId"].every(key => object(prior.object)[key] === object(review.object)[key])) continue;
    if (prior.partial) for (const check of prior.checks) partial.add(check.requirement);
    if (prior.basis === "completion" && (payload.sourceToolCallId !== source || payload.reviewWatermark !== watermark)) {
      disputes += prior.checks.filter(check => check.status !== "supported").length;
    }
  }
  if (review.partial) {
    for (const check of review.checks) partial.add(check.requirement);
    if (partial.size > 12 || [...partial].join("").length > 4000) invalid("阶段进度超出最终核查容量，请合并相关要求后再保存，已有要求不可丢弃");
  }
  if (review.resolution && [...partial].some(key => !review.checks.some(check => check.requirement === key))) {
    invalid("最终决定必须覆盖已保存进度中的原要求");
  }
  if (review.basis === "completion" && review.checks.some(check => check.status !== "supported")
    && disputes + review.checks.filter(check => check.status !== "supported").length > 12) {
    invalid("争议已达补正容量，请先处理已有争议，不重复登记未解决项");
  }
}

export async function bindAssessmentReview(task: RecoveryStoredTask, body: Record<string, unknown>,
  get: (id: string) => Promise<AgentToolCall>): Promise<Record<string, unknown>> {
  if (task.phase !== "assess" || task.requiresFreshObservation) invalid("核查只用于初评；Owner反馈后先读取最新原现场");
  const review = parseAssessmentReview(body.assessmentReview);
  for (const correction of review.corrections ?? []) {
    const priorIndex = task.timeline.findIndex(event => event.event_id === correction.reviewId && event.kind === "observation" && event.actor === "agent");
    const prior = task.timeline[priorIndex];
    const payload = object(prior?.payload), previous = object(payload.assessmentReview), previousObject = object(previous.object);
    const checks = Array.isArray(previous.checks) ? previous.checks : [];
    const feedbackAt = task.ownerRequest?.feedback?.atMs;
    const priorStatus = object(checks[correction.checkIndex]).status;
    if (!prior || payload.reviewExecutionId !== task.execution?.executionId || previous.basis !== "completion"
      || !["messageId", "traceId", "observationId"].every(key => previousObject[key] === object(review.object)[key])
      || correction.checkIndex >= checks.length
      || typeof priorStatus !== "string" || !["contradicted", "unknown"].includes(priorStatus)
      || feedbackAt !== undefined && prior.at_ms <= feedbackAt) invalid("补正只能引用同对象、本次执行和当前 Owner 反馈后的真实争议");
    const hasNewRead = (ids: readonly string[]) => task.timeline.slice(priorIndex + 1).some(event => event.kind === "operation" && event.payload.status === "succeeded"
      && ids.includes(String(event.payload.raw_tool_call_id ?? event.payload.tool_call_id)));
    if (!hasNewRead(correction.evidenceToolCallIds)) invalid("每项补正必须引用该争议登记后成功取得的新读取，不能仅借其他核查项刷新水印");
    if (correction.disposition === "rechecked" && !hasNewRead(review.checks[correction.newCheckIndex!].evidenceToolCallIds)) {
      invalid("重新核实通过的目标核查项本身必须引用该争议登记后的成功新读，不能由补正或其他核查项代替");
    }
  }
  const latestReadId = remoteReadIds(task).at(-1);
  const checkedIds = new Set([...review.checks.flatMap(item => item.evidenceToolCallIds), ...(review.policy?.evidenceToolCallIds ?? [])]);
  // Bind to the current read generation without requiring every historical page to be cited.
  if (!latestReadId || !checkedIds.has(latestReadId)) invalid("核查未关联当前最新现场读取，不能仅凭旧材料重新登记；请核实最新回执并在公开核查项或策略中引用");
  const source = await get(String(body.sourceToolCallId));
  const ids = new Set([source.callId, ...(body.evidenceToolCallIds as string[]), ...review.checks.flatMap(item => item.evidenceToolCallIds),
    ...(review.policy?.evidenceToolCallIds ?? []), ...(review.corrections ?? []).flatMap(item => item.evidenceToolCallIds)]);
  if (ids.size > 20) invalid("合并后的核查来源和证据引用总计不能超过20个");
  for (const id of ids) {
    const call = await get(id);
    const feedbackAt = task.ownerRequest?.feedback?.atMs, readAt = object(call.result).recorded_at_ms;
    if (feedbackAt !== undefined && (typeof readAt !== "number" || readAt <= feedbackAt)) invalid("Owner反馈后不能用旧读取重新登记核查，请先取得本轮现场");
    if (call.taskId !== task.taskId || call.executionId !== task.execution?.executionId || call.isWrite || call.status !== "succeeded"
      || !["session_read", "trajectory_read", "runtime_inspect", "logs_search"].includes(call.toolName)
      || !Array.isArray(body.evidenceToolCallIds) || !body.evidenceToolCallIds.includes(id)) invalid("核查只能引用本次执行已成功的只读现场证据");
  }
  const result = object(source.result);
  if (review.object.messageId) {
    const records = [...(Array.isArray(result.messages) ? result.messages : []), ...(Array.isArray(result.failure_context) ? result.failure_context : [])];
    if (source.toolName !== "session_read" || !originalRecoverySessionId(task) || result.session_id !== originalRecoverySessionId(task)
      || !records.some(item => { const record = object(object(item).record); return (record.id ?? record.uuid) === review.object.messageId && !!record.message; })) invalid("核查对象不在原会话实际返回记录中");
  } else {
    if (source.toolName !== "trajectory_read" || result.read_scope !== "content") invalid("sourceToolCallId 必须引用包含核查对象正文的 trajectory_read 回执（read_scope=content）；轨迹目录不能作为正文来源。使用已读取正文的 toolCallId，并在 evidenceToolCallIds 中保留它。");
    const trace = object(result.trace);
    if (!text(result.content, 100000)
      || trace.traceId !== review.object.traceId || task.request.trace_id && task.request.trace_id !== review.object.traceId
      || !task.request.trace_id && (!originalRecoverySessionId(task) || trace.sessionId !== originalRecoverySessionId(task))
      || review.object.observationId !== undefined && result.observation_id !== review.object.observationId) invalid("核查对象不在原轨迹实际返回内容中");
  }
  const watermark = assessmentReviewWatermark(task);
  checkCapacity(task, review, source.callId, watermark);
  if (review.resolution) {
    const evidence = task.evidence.filter(item => ids.has(item.tool_call_id)).map(item => item.evidence_id);
    validateNoRecoveryClassification(task, review.resolution.no_recovery_reason, evidence, review.resolution.self_recovery_timing);
  }
  return { ...body, assessmentReview: review, reviewExecutionId: task.execution!.executionId,
    reviewSessionId: task.execution!.ccSessionId ?? null, reviewWatermark: watermark };
}

export function currentAssessmentReviews(task: RecoveryStoredTask): Array<{ reviewId: string; basis: string; sourceEvidenceId: string; canConcludeNoRecovery: boolean; evidenceIds: string[] }> {
  if (task.requiresFreshObservation) return [];
  const watermark = assessmentReviewWatermark(task);
  // Two reads can contain the same object at the same watermark. Select
  // the latest finding before evaluating its eligibility, never after.
  const latest = new Map<string, RecoveryStoredTask["timeline"][number]>();
  for (const event of task.timeline) {
    const payload = event.payload;
    if (event.kind !== "observation" || payload.reviewExecutionId !== task.execution?.executionId
      || payload.reviewWatermark !== watermark || !payload.assessmentReview) continue;
    const { messageId, traceId, observationId } = (payload.assessmentReview as AssessmentReview).object;
    latest.set(JSON.stringify([payload.reviewSessionId, messageId, traceId, observationId]), event);
  }
  return [...latest.values()].flatMap(event => {
    const payload = event.payload;
    const review = payload.assessmentReview as AssessmentReview;
    if (review.partial) return [];
    const ids = new Set(payload.evidenceToolCallIds as string[]);
    return [{ reviewId: event.event_id, basis: review.basis, canConcludeNoRecovery: review.basis === "non_intervention"
      || review.checks.every(item => item.status === "supported") && !(review.corrections ?? []).some(item => item.disposition === "unresolved"),
      sourceEvidenceId: task.evidence.find(item => item.tool_call_id === payload.sourceToolCallId)?.evidence_id ?? "", evidenceIds: task.evidence.filter(item => ids.has(item.tool_call_id)).map(item => item.evidence_id) }];
  });
}
/** Old packages omit the ref. New runners attach it themselves after the bounded review flow. */
export function validateAssessmentReviewReference(task: RecoveryStoredTask, input: { decision: string; evidence_ids: string[]; assessment_review_id?: unknown; no_recovery_reason?: unknown; self_recovery_timing?: unknown }): void {
  if (input.assessment_review_id === undefined) return;
  const review = currentAssessmentReviews(task).find(item => item.reviewId === input.assessment_review_id);
  const detail = task.timeline.find(event => event.event_id === input.assessment_review_id)?.payload.assessmentReview as AssessmentReview | undefined;
  const reason = noRecoveryClassification(input.no_recovery_reason, input.self_recovery_timing)?.noRecoveryReason;
  if (input.decision !== "no_recovery_needed" || !review || !review.canConcludeNoRecovery || !review.evidenceIds.length
    || detail?.resolution && (input.no_recovery_reason !== detail.resolution.no_recovery_reason
      || (input.self_recovery_timing ?? null) !== (detail.resolution.self_recovery_timing ?? null))
    || reason === "self_recovered" && review.basis !== "completion"
    || detail && requiresPolicy(detail) && reason !== undefined && !reason.startsWith("policy_")
    || review.evidenceIds.some(id => !input.evidence_ids.includes(id))) invalid("无需自愈核查引用已失效或未覆盖核查依据；重新核实当前现场，不重放业务操作");
}
