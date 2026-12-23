import { redactPersistableText } from "@avernet/clawweb-shared/server/services/redaction";
import { planCardDay, type SessionRecoveryPlanObservations } from "../../../repositories/repair/session-recovery-plan-observation.js";
import { logRepairEvent } from "../common/logging.js";
import { recoveryCardConfiguration } from "./bot-configuration.js";
import { deliverPlanCard, planNotificationMode, type PlanCardDeps } from "./plan-card.js";
import type { RecoveryStoredTask } from "./task-contracts.js";

type Problem = { basis: string; summary: string; scope: string };
type Candidate = Problem & { issueId: string; affectedSessions: number };
type Suggestion = { mergeInto: string | null; reason: string; problem?: Problem; error?: string };

// These are separate, purpose-written descriptions. Never extract fragments of a
// plan, evidence or the draft to fill missing fields in another task's context.
function brief(value: unknown): value is string {
  return typeof value === "string" && !!value.trim() && Buffer.byteLength(value) <= 280
    && redactPersistableText(value) === value
    && !/[\p{Cc}\p{Cf}{}]/u.test(value)
    && !/`[^\s`]+\s+\/[^\s`]+[^`]*`/u.test(value)
    && !/^[\w.-]+\s*[:=]\s*(?:\d+|true|false|null|".*")$/u.test(value.trim());
}

function technicalProblem(value: unknown): Problem | undefined {
  if (!value || typeof value !== "object" || Array.isArray(value) || Object.keys(value).length !== 3) return;
  const { basis, summary, scope } = value as Partial<Problem>;
  if (brief(basis) && brief(summary) && brief(scope)) return { basis, summary, scope };
}

// Compare only against the current task's actual sources. Technical terms and
// punctuation in a summary say nothing about whether two issues are equivalent.
function copiesSource(problem: Problem, task: RecoveryStoredTask) {
  const fields = Object.values(problem).map(text => text.trim());
  const { session_key, session_id, trace_id } = task.request;
  const references = [session_key, session_id, trace_id, ...task.plan!.actions.map(action => action.command?.trim())];
  if (references.some(ref => ref && fields.some(text => text.includes(ref)))) return true;
  const citations = new Set(fields);
  for (const text of fields) {
    for (const match of text.matchAll(/\p{Quotation_Mark}([^\p{Quotation_Mark}]+)\p{Quotation_Mark}/gu)) {
      citations.add(match[1].trim());
    }
    const separator = text.search(/[：:]/u);
    if (separator >= 0) citations.add(text.slice(separator + 1).trim());
  }
  function quoted(value: unknown) {
    if (typeof value !== "string" || !value.trim()) return false;
    // OpenClaw puts a timestamp at the start of the user body after metadata.
    const stamp = /(?:^|\n)\[[^\]\n]*\d{4}-\d{2}-\d{2} \d{2}:\d{2}[^\]\n]*\]\s*/u.exec(value);
    const message = (stamp ? value.slice(stamp.index + stamp[0].length) : value).trim();
    return citations.has(message) || fields.includes("用户说" + message);
  }
  return task.evidence.some(({ source, excerpt }) => {
    if (source !== "session_read" && source !== "trajectory_read") return false;
    let input = excerpt;
    if (source === "trajectory_read") {
      if (!excerpt.includes('"field":"input"')) return false;
      const prefix = /"content":"((?:[^"\\]|\\.)*)/u.exec(excerpt)?.[1];
      if (!prefix) return false;
      try { input = JSON.parse('"' + prefix + '"'); } catch { return false; }
      if (input.startsWith('"')) {
        try { return quoted(JSON.parse(input)); } catch { return false; }
      }
    }
    // The ledger excerpt may end mid-page. Inspect complete objects only,
    // keeping each role and its content together regardless of key order.
    const starts: number[] = [];
    for (const token of input.matchAll(/"(?:[^"\\]|\\.)*(?:"|$)|[{}]/gu)) {
      if (token[0] === "{") starts.push(token.index);
      if (token[0] !== "}") continue;
      const start = starts.pop();
      if (start === undefined) continue;
      const body = input.slice(start, token.index + 1);
      if (!body.includes('"role"')) continue;
      let message;
      try { message = JSON.parse(body); } catch { continue; }
      if (message.role !== "user") continue;
      if (quoted(message.content)) return true;
      if (Array.isArray(message.content)) {
        for (const part of message.content) if (part?.type === "text" && quoted(part.text)) return true;
      }
    }
    return false;
  });
}

function suggestion(raw: unknown, task: RecoveryStoredTask): Suggestion {
  const value = raw as Partial<Suggestion> | null;
  const problem = technicalProblem(value?.problem);
  if (!value || typeof value !== "object" || Array.isArray(value) || Object.keys(value).length !== 3
    || typeof value.reason !== "string" || !value.reason.trim()
    || !(value.mergeInto === null || (typeof value.mergeInto === "string" && /^[a-f0-9-]{36}$/.test(value.mergeInto)))
    || !problem || copiesSource(problem, task)) {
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
      const { advice } = await this.records.get(JSON.parse(row.artifact_ref)) as { advice: Suggestion };
      const problem = technicalProblem(advice?.problem);
      if (!problem) continue;
      result.push({ issueId: row.issue_id, ...problem, affectedSessions: Number(row.sessions) });
    }
    return result;
  }

  async observe(task: RecoveryStoredTask, raw: unknown) {
    if (task.status !== "waiting_owner" || !task.plan || !this.eligible(task)) return;
    try {
      if (!await this.deps.enabled(task)) return;
      const advice = suggestion(raw, task);
      const url = new URL(this.deps.taskPageUrl);
      url.searchParams.set("recoveryTaskId", task.taskId);
      const draft = { title: "会话自愈方案待确认", text: task.plan.summary + "\n\n[查看完整方案、证据及任务时间线](" + url.href + ")" };
      const observedAt = task.timeline.findLast(event => event.kind === "plan")?.at_ms ?? this.deps.now();
      const mode = await planNotificationMode(this.deps);
      const ref = await this.records.put(task.taskId, { draft, advice, mode });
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
