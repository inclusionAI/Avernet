import { redactPersistableText } from "@avernet/clawweb-shared/server/services/redaction";
import { planCardDay, type SessionRecoveryPlanObservations } from "../../../repositories/repair/session-recovery-plan-observation.js";
import { logRepairEvent } from "../common/logging.js";
import { recoveryCardConfiguration } from "./bot-configuration.js";
import { deliverPlanCard, planNotificationMode, type PlanCardDeps } from "./plan-card.js";
import type { RecoveryStoredTask } from "./task-contracts.js";

type Problem = { basis: string; summary: string; scope: string };
type Candidate = Problem & { issueId: string; affectedSessions: number };
type Suggestion = { mergeInto: string | null; reason: string; problem?: Problem; error?: string };

// The agent supplies independent summaries and the merge decision. Apply the
// shared persistence redaction without using wording to veto that decision.
function readProblem(value: unknown): Problem | undefined {
  if (!value || typeof value !== "object" || Array.isArray(value)) return;
  const { basis, summary, scope } = value as Partial<Problem>;
  if (typeof basis !== "string" || !basis.trim() || typeof summary !== "string" || !summary.trim()
    || typeof scope !== "string" || !scope.trim()) return;
  return { basis: redactPersistableText(basis), summary: redactPersistableText(summary), scope: redactPersistableText(scope) };
}

function suggestion(raw: unknown): Suggestion {
  const value = raw as Partial<Suggestion> | null;
  const problem = readProblem(value?.problem);
  if (!value || typeof value !== "object" || Array.isArray(value)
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
    const collected: Candidate[] = [];
    try {
      const result = await Promise.race([
        this.readCandidates(task, signal, collected),
        new Promise<never>((_, reject) => signal.addEventListener("abort", () => reject(signal.reason), { once: true })),
      ]);
      if (result) this.log(task, "candidates", { count: result.length });
      return result;
    } catch {
      this.log(task, "candidates_failed", { reason: signal.aborted ? "timeout" : "unavailable" });
      if (collected.length) return collected;
    }
  }

  private async readCandidates(task: RecoveryStoredTask, signal: AbortSignal, result: Candidate[]) {
    if (!await this.deps.enabled(task)) return;
    signal.throwIfAborted();
    const mode = await planNotificationMode(this.deps);
    signal.throwIfAborted();
    const at = this.deps.now();
    let before: number | string | undefined;
    // A pending issue can lack a summary. Keep paging only until eight usable issues are found.
    for (;;) {
      signal.throwIfAborted();
      const rows = await this.records.candidates(task, at, mode, before);
      for (const row of rows) {
        signal.throwIfAborted();
        if (result.some(issue => issue.issueId === row.issue_id)) continue;
        let problem: Problem | undefined;
        try {
          const { advice } = await this.records.get(JSON.parse(row.artifact_ref)) as { advice: Suggestion };
          problem = readProblem(advice?.problem);
        } catch {
          signal.throwIfAborted();
          this.log(task, "candidates_failed", { reason: "unavailable" });
          continue;
        }
        signal.throwIfAborted();
        if (!problem) continue;
        result.push({ issueId: row.issue_id, ...problem, affectedSessions: Number(row.sessions) });
        if (result.length === 8) return result;
      }
      if (rows.length < 8) return result;
      before = rows[rows.length - 1].id;
    }
  }

  async observe(task: RecoveryStoredTask, raw: unknown) {
    if (task.status !== "waiting_owner" || !task.plan || !this.eligible(task)) return;
    try {
      if (!await this.deps.enabled(task)) return;
      const advice = suggestion(raw);
      const reason = (operation: string) => advice.error ?? (advice.mergeInto && operation !== "merge" ? "invalid_candidate" : undefined);
      const url = new URL(this.deps.taskPageUrl);
      url.searchParams.set("recoveryTaskId", task.taskId);
      const draft = { title: "会话自愈方案待确认", text: task.plan.summary + "\n\n[查看完整方案、证据及任务时间线](" + url.href + ")" };
      const observedAt = task.timeline.findLast(event => event.kind === "plan")?.at_ms ?? this.deps.now();
      const mode = await planNotificationMode(this.deps);
      const ref = await this.records.put(task.taskId, { draft, advice, mode });
      if (mode === "observe") {
        const row = await this.records.record(task, observedAt, advice.mergeInto, ref, this.deps.now(), mode);
        if (row) this.log(task, "observed", { operation: row.operation, requestId: row.issue_id,
          reason: reason(row.operation) });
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
            if (!rollover) this.log(task, result, { operation: row.operation, requestId: row.issue_id,
              reason: reason(row.operation), dispatched: result === "delivered" });
          } catch {
            this.log(task, "delivery_unconfirmed", { operation: row.operation, requestId: row.issue_id, reason: reason(row.operation) });
          }
        });
      } while (rollover);
    } catch {
      this.log(task, "record_failed", {});
    }
  }
}
