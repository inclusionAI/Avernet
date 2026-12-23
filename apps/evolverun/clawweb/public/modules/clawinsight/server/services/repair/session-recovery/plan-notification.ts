import { redactPersistableText } from "@avernet/clawweb-shared/server/services/redaction";
import type { SessionRecoveryPlanObservations } from "../../../repositories/repair/session-recovery-plan-observation.js";
import { logRepairEvent } from "../common/logging.js";
import type { AgentControlPlaneEnvironment } from "../common/task-control-plane.js";
import type { RecoveryStoredTask, RecoveryTimelineEvent } from "./task-contracts.js";

type Problem = { basis: string; summary: string; scope: string };
type Candidate = Problem & { issueId: string; affectedSessions: number };
type Suggestion = { mergeInto: string | null; reason: string; problem?: Problem; error?: string };

// These are separate, purpose-written descriptions. Never extract fragments of a
// plan, evidence or the draft to fill missing fields in another task's context.
function brief(value: unknown): value is string {
  return typeof value === "string" && !!value.trim() && Buffer.byteLength(value) <= 280
    && redactPersistableText(value) === value
    && !/[\p{Cc}\p{Cf}`{}[\]"'“”‘’「」『』<>;|$=\\/]/u.test(value)
    && !/(?:原话|原文|用户(?:说|输入|消息|请求|要求)|对话记录|聊天记录|命令|配置片段)\s*[：:]?|(?:^|\s)[\w.-]+\s*[:：]\s*\S/u.test(value)
    && !/(?:^|\s)(?:cat|curl|echo|bash|sh|sudo|python\d*|node|wget|rm|ls|grep|sed|kubectl|git)\s+\S/iu.test(value);
}

function suggestion(raw: unknown): Suggestion {
  const value = raw as Partial<Suggestion> | null;
  const problem = value?.problem;
  if (!value || typeof value !== "object" || Array.isArray(value) || Object.keys(value).length !== 3
    || typeof value.reason !== "string" || !value.reason.trim()
    || !(value.mergeInto === null || (typeof value.mergeInto === "string" && /^[a-f0-9-]{36}$/.test(value.mergeInto)))
    || !problem || !brief(problem.basis) || !brief(problem.summary) || !brief(problem.scope)) {
    return { mergeInto: null, reason: "", error: raw === undefined ? "missing_suggestion" : "invalid_suggestion" };
  }
  const { basis, summary, scope } = problem;
  return { mergeInto: value.mergeInto, reason: redactPersistableText(value.reason, 1024), problem: { basis, summary, scope } };
}

export class PlanNotificationObserver {
  constructor(private readonly records: SessionRecoveryPlanObservations, private readonly deps: {
    environment: AgentControlPlaneEnvironment;
    enabled: (task: RecoveryStoredTask) => Promise<boolean>;
    taskPageUrl: string;
    now: () => number;
  }) {}

  private log(task: RecoveryStoredTask, event: string, fields: Parameters<typeof logRepairEvent>[3]) {
    logRepairEvent("session-recovery", "session_recovery_plan_observation", event, {
      taskId: task.taskId, environment: this.deps.environment, notificationKind: "plan",
      ownerId: task.request.target.entity_id, botId: task.request.target.bot_id,
      targetEnvironment: task.request.target.env, dispatched: false, ...fields,
    });
  }

  private eligible(task: RecoveryStoredTask) {
    return task.controlPlaneEnvironment === this.deps.environment && !task.simulation && task.level !== "debug"
      && !task.execution?.effectRecheck;
  }

  async candidates(task: RecoveryStoredTask): Promise<Candidate[] | undefined> {
    if (task.phase !== "plan" || task.status !== "running" || !this.eligible(task)) return;
    const signal = AbortSignal.timeout(1000);
    try {
      const result = await Promise.race([
        this.readCandidates(task, signal),
        new Promise<never>((_, reject) => signal.addEventListener("abort", () => reject(signal.reason), { once: true })),
      ]);
      if (result) this.log(task, "candidates", { count: result.length });
      return result;
    } catch {
      this.log(task, "candidates_failed", { reason: signal.aborted ? "timeout" : "unavailable" });
    }
  }

  private async readCandidates(task: RecoveryStoredTask, signal: AbortSignal) {
    if (!await this.deps.enabled(task)) return;
    signal.throwIfAborted();
    const rows = await this.records.candidates(task, this.deps.now());
    signal.throwIfAborted();
    // Eight issues at most. Bound both the additional context and concurrent artifact reads.
    const result: Candidate[] = [];
    for (const row of rows.slice(0, 8)) {
      signal.throwIfAborted();
      const { advice } = await this.records.get(JSON.parse(row.artifact_ref)) as { advice: Suggestion };
      if (!advice.problem) continue;
      const { basis, summary, scope } = advice.problem;
      result.push({ issueId: row.issue_id, basis, summary, scope, affectedSessions: Number(row.sessions) });
    }
    return result;
  }

  async observe(task: RecoveryStoredTask, raw: unknown) {
    if (task.status !== "waiting_owner" || !task.plan || !this.eligible(task)) return;
    try {
      if (!await this.deps.enabled(task)) return;
      const advice = suggestion(raw);
      const url = new URL(this.deps.taskPageUrl);
      url.searchParams.set("recoveryTaskId", task.taskId);
      const draft = { title: "会话自愈方案待确认", text: task.plan.summary + "\n\n[查看完整方案、证据及任务时间线](" + url.href + ")" };
      const observedAt = task.timeline.findLast(event => event.kind === "plan")?.at_ms ?? this.deps.now();
      const ref = await this.records.put(task.taskId, { draft, advice });
      const record = await this.records.record(task, observedAt, advice.mergeInto, ref, this.deps.now());
      if (record) this.log(task, "observed", { operation: record.operation, requestId: record.issue_id,
        reason: advice.error ?? (advice.mergeInto && record.operation !== "merge" ? "invalid_candidate" : undefined) });
    } catch {
      this.log(task, "record_failed", {});
    }
  }

  // Project a read-only timeline event. Never expose drafts, reasoning or another task's contents.
  async timeline(task: RecoveryStoredTask, canOperate: boolean): Promise<RecoveryTimelineEvent[]> {
    if (!task.plan || task.plan.approvedAt && !task.timeline.some(event => event.kind === "owner_decision")) return task.timeline;
    try {
      const row = await this.records.find(task.taskId);
      if (!row) return task.timeline;
      const event: RecoveryTimelineEvent = {
        event_id: "plan-observation-" + task.taskId, at_ms: Number(row.observed_at_ms), actor: "service",
        kind: "notification", summary: "方案通知模拟记录，未实际发送",
        payload: { kind: "plan", channel: "owner_text", simulated: true, operation: row.operation,
          ...(row.operation === "merge" && canOperate ? { first_task_id: row.first_task_id } : {}) },
      };
      return [...task.timeline, event].sort((a, b) => a.at_ms - b.at_ms);
    } catch {
      this.log(task, "detail_failed", {});
      return task.timeline;
    }
  }
}
