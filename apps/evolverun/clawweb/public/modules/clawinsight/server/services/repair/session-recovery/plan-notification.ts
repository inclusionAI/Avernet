import { redactPersistableText } from "@avernet/clawweb-shared/server/services/redaction";
import { planCardDay, type SessionRecoveryPlanObservations } from "../../../repositories/repair/session-recovery-plan-observation.js";
import { outputLimitOperation, validateOutputScope } from "../common/agent-tools/teclaw-model.js";
import { logRepairEvent } from "../common/logging.js";
import { recoveryCardConfiguration } from "./bot-configuration.js";
import { deliverPlanCard, planNotificationMode, type PlanCardDeps } from "./plan-card.js";
import type { RecoveryStoredTask } from "./task-contracts.js";

type Problem = { basis: string; summary: string; scope: string };
type Candidate = Problem & { issueId: string; affectedSessions: number };
type Suggestion = { mergeInto: string | null; reason: string; problem?: Problem; error?: string };

// These choices describe the issue, never decide whether two plans are equivalent.
// No free-form strings from the agent may enter another session.
const descriptions = {
  basis: ["上限耗尽", "上下文过长", "模型不可用", "权限不足", "缺少凭据", "配置异常", "依赖缺失", "网络异常", "引擎异常", "文件异常", "定时任务异常", "工具调用失败"],
  summary: ["修正输出上限", "调整模型", "清理上下文", "补充授权", "更新凭据", "修正配置", "补齐依赖", "修复网络", "重启引擎", "写入文件", "删除文件", "创建定时任务", "修改定时任务", "删除定时任务", "运行定时任务"],
  scope: ["当前模型", "子 Agent 模型", "当前会话", "当前 Bot", "当前引擎", "工作区文件", "定时任务", "MCP 服务", "用户 Skill", "网络环境"],
};

export const planNotificationProtocol = {
  problem: descriptions,
  instructions: "仅在 kind=plan 时于顶层附加 notification。problem 的 basis、summary、scope 各从对应列表原样选一项，不写自由文本，输出上限数值由服务端从动作提取。无法准确描述时省略建议。仅已有方案能解除当前阻塞且无需另作决定时，mergeInto 填候选 issueId，否则填 null。分类相同不足以归并，信息不足时独立处理。reason 简述依据。",
};

function technicalProblem(value: unknown): Problem | undefined {
  if (!value || typeof value !== "object" || Array.isArray(value) || Object.keys(value).length !== 3) return;
  const { basis, summary, scope } = value as Problem;
  if (descriptions.basis.includes(basis) && descriptions.summary.includes(summary) && descriptions.scope.includes(scope)) {
    return { basis, summary, scope };
  }
}

function outputChange(task: RecoveryStoredTask) {
  const actions = task.plan?.actions.filter(action => action.operationScope?.operation === outputLimitOperation);
  const scope = actions?.length === 1 ? actions[0].operationScope : undefined;
  if (!scope) return;
  validateOutputScope(scope);
  return { from: scope.from, to: scope.to };
}

function suggestion(raw: unknown): Suggestion {
  const value = raw as Partial<Suggestion> | null;
  const problem = technicalProblem(value?.problem);
  if (!value || typeof value !== "object" || Array.isArray(value) || Object.keys(value).length !== 3
    || typeof value.reason !== "string" || !value.reason.trim()
    || !(value.mergeInto === null || (typeof value.mergeInto === "string" && /^[a-f0-9-]{36}$/.test(value.mergeInto)))
    || !problem) {
    return { mergeInto: null, reason: "", error: raw === undefined ? "missing_suggestion" : "invalid_suggestion" };
  }
  return { mergeInto: value.mergeInto, reason: redactPersistableText(value.reason, 1024), problem };
}

export class PlanNotificationObserver {
  constructor(private readonly records: SessionRecoveryPlanObservations, private readonly deps: PlanCardDeps) {}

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
    const mode = await planNotificationMode(this.deps);
    signal.throwIfAborted();
    const rows = await this.records.candidates(task, this.deps.now(), mode);
    signal.throwIfAborted();
    // Eight issues at most. Bound both the additional context and concurrent artifact reads.
    const result: Candidate[] = [];
    for (const row of rows.slice(0, 8)) {
      signal.throwIfAborted();
      const { advice, limit } = await this.records.get(JSON.parse(row.artifact_ref)) as {
        advice: Suggestion; limit?: { from: number; to: number };
      };
      const problem = technicalProblem(advice?.problem);
      if (!problem) continue;
      if (limit) {
        if (problem.summary !== "修正输出上限" || problem.scope !== "当前模型"
          || !Number.isInteger(limit.from) || !Number.isInteger(limit.to)
          || limit.from < 1 || limit.to <= limit.from || limit.to > 0xffffffff) continue;
        problem.summary = `将当前模型 max_output_tokens 从 ${limit.from} 调整到 ${limit.to}`;
      }
      result.push({ issueId: row.issue_id, ...problem, affectedSessions: Number(row.sessions) });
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
      const limit = advice.problem?.summary === "修正输出上限" && advice.problem.scope === "当前模型"
        ? outputChange(task) : undefined;
      const mode = await planNotificationMode(this.deps);
      const ref = await this.records.put(task.taskId, { draft, advice, limit, mode });
      if (mode === "observe") {
        const row = await this.records.record(task, observedAt, advice.mergeInto, ref, this.deps.now(), mode);
        if (row) this.log(task, "observed", { operation: row.operation, requestId: row.issue_id,
          reason: advice.error ?? (advice.mergeInto && row.operation !== "merge" ? "invalid_candidate" : undefined) });
        return;
      }
      // Midnight may pass while waiting for the lock or preparing the card. Never send under yesterday's key.
      let rollover: boolean;
      do {
        rollover = false;
        const at = this.deps.now();
        await this.records.withCard(task, at, async assertHeld => {
          const config = await recoveryCardConfiguration(this.deps.config, this.deps.environment);
          if (!config || !this.deps.sender?.sendCard || !this.deps.sender.updateCard ||
              !await this.deps.enabled(task) || await planNotificationMode(this.deps) !== "send") {
            this.log(task, "skipped", { reason: "plan_card_unavailable" });
            return;
          }
          const now = this.deps.now();
          if (planCardDay(at) !== planCardDay(now)) { rollover = true; return; }
          assertHeld();
          const row = await this.records.record(task, at, advice.mergeInto, ref, now, mode);
          if (!row) return;
          try {
            const result = await deliverPlanCard(this.records, this.deps, task, row, config.template_id, assertHeld);
            rollover = result === "rollover";
            if (!rollover) this.log(task, result, { operation: row.operation, requestId: row.issue_id, dispatched: result === "delivered" });
          } catch {
            this.log(task, "delivery_unconfirmed", { operation: row.operation, requestId: row.issue_id });
          }
        });
      } while (rollover);
    } catch {
      this.log(task, "record_failed", {});
    }
  }
}
