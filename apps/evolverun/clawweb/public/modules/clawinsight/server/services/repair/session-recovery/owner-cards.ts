import { createHash, randomUUID } from "node:crypto";
import { DingTalkCardNotDispatchedError } from "../../notifications/dingtalk-sender.js";
import { logRepairEvent, repairLogError } from "../common/logging.js";
import { resolveTaskControlPlaneEnvironment, type AgentControlPlaneEnvironment } from "../common/task-control-plane.js";
import type { RecoveryStoredTask, RecoveryTaskStore, RecoveryTimelineEvent } from "./task-contracts.js";
import type { RecoveryTaskNotifier } from "./task-ports.js";

/** Card delivery is independent of business approval and Task expiry. No new cards are sent by cleanup. */
export class RecoveryOwnerCards {
  private activeUpdates = 0;
  private readonly waiting: Array<() => void> = [];
  private readonly now: () => number;
  constructor(private readonly deps: { tasks: RecoveryTaskStore; notifier: RecoveryTaskNotifier;
    controlPlaneEnvironment: AgentControlPlaneEnvironment; now: () => number;
    afterSent: (task: RecoveryStoredTask, event: RecoveryTimelineEvent) => void }) { this.now = deps.now; }
  schedule(task: RecoveryStoredTask): void {
    setImmediate(() => { void this.syncOwnerCard(task).catch(error => logRepairEvent("session-recovery", "session_recovery_notification", "owner_card_unavailable", { taskId: task.taskId, ...repairLogError(error) })); });
  }
  private ownerCardStateKey(task: RecoveryStoredTask): string {
    return `owner-card-${task.ownerRequest!.requestId}-${task.ownerRequest!.status}-${task.status}-${task.phase}`;
  }
  private async syncOwnerCard(input: RecoveryStoredTask, refreshSource = "", depth = 0): Promise<void> {
    const task = await this.required(input.taskId), request = task.ownerRequest;
    if (request?.reason !== "permission" || task.simulation || !this.ownsTask(task)) return;
    if (request.status === "expired") { await this.syncExpired(task.taskId, request.requestId); return; }
    if (task.completionReason === "owner_timeout") return; // An earlier confirmed receipt stays processed; expiry never creates its missing card.
    const stateKey = this.ownerCardStateKey(task);
    const key = refreshSource ? `${stateKey}-sync-${createHash("sha256").update(refreshSource).digest("hex").slice(0, 16)}` : stateKey;
    const attempts = task.timeline.filter(event => event.payload.notification_key === key && event.payload.state === "sending");
    const last = attempts.at(-1), result = last && task.timeline.find(event => event.event_id === `${last.event_id}-result`);
    const skipped = (reason: string) => this.logTask(task, "session_recovery_notification", "skipped", {
      channel: "owner_card", notificationKind: "owner_request", ownerRequestId: request.requestId, reason });
    if (result && ["sent", "disabled"].includes(String(result.payload.state))) return skipped("card_already_settled");
    if (last && this.now() - last.at_ms < (result ? 60000 : 30000)) return skipped("card_retry_backoff");
    if (attempts.length >= 3) {
      skipped("card_attempt_limit");
      if (last && !result) await this.deps.tasks.appendNotification(task.taskId, { ...this.event("notification", "service", "卡片同步回执缺失，请在任务页处理", { ...last.payload, state: "unconfirmed", sent: false }), event_id: `${last.event_id}-result` });
      return;
    }
    const id = `${key}-${attempts.length}`;
    const notDispatched = new Set(task.timeline.filter(event => event.kind === "notification"
      && event.payload.channel === "owner_card" && event.payload.dispatched === false).map(event => event.event_id));
    const updateOnly = task.timeline.some(event => event.kind === "notification" && event.payload.channel === "owner_card"
      && event.payload.operation === "create" && event.payload.state === "sending" && !notDispatched.has(`${event.event_id}-result`));
    const payload = { channel: "owner_card", owner_request_id: request.requestId, notification_key: key, kind: "owner_request", phase: task.phase, operation: updateOnly ? "update" : "create" };
    if (!await this.deps.tasks.appendNotification(task.taskId, { ...this.event("notification", "service", "正在同步 Owner 待办卡片", { ...payload, state: "sending" }), event_id: id })) return;
    const beforeSend = await this.required(task.taskId);
    if (beforeSend.ownerRequest?.status === "expired") {
      await this.deps.tasks.appendNotification(task.taskId, { ...this.event("notification", "service", "卡片请求未发出",
        { ...payload, state: "unconfirmed", sent: false, synced: false, dispatched: false }), event_id: `${id}-result` });
      await this.rearmExpired(beforeSend);
      return;
    }
    let state = "unconfirmed", synced = false, failedBeforeDispatch = false;
    try {
      synced = !!await this.deps.notifier.notifyOwnerRequest?.({ task, updateOnly });
      // Updating an instance cannot prove a previous uncertain create/delivery succeeded.
      const delivered = !updateOnly || task.timeline.some(event => event.payload.channel === "owner_card" && event.payload.operation === "create" && event.payload.state === "sent");
      state = synced ? delivered ? "sent" : "unconfirmed" : "disabled";
    }
    catch (error) {
      failedBeforeDispatch = error instanceof DingTalkCardNotDispatchedError;
      this.logTask(task, "session_recovery_notification", "owner_card_unconfirmed", { channel: "owner_card",
        notificationKind: "owner_request", ownerRequestId: request.requestId, operation: updateOnly ? "update" : "create",
        outcome: "failed", status: "unconfirmed", ...(failedBeforeDispatch ? { dispatched: false } : {}), ...repairLogError(error) });
    }
    const summary = state === "sent" ? "Owner 待办卡片已同步" : state === "disabled" ? "卡片通知未启用，请在任务页处理"
      : failedBeforeDispatch ? "卡片请求未发出" : "卡片发送结果未确认，请在任务页处理";
    const receipt = { ...this.event("notification", "service", summary,
      { ...payload, state, sent: state === "sent", synced, ...(failedBeforeDispatch ? { dispatched: false } : {}) }), event_id: `${id}-result` };
    const recorded = await this.deps.tasks.appendNotification(task.taskId, receipt);
    this.logTask(task, "session_recovery_notification", "owner_card_settled", { channel: "owner_card", notificationKind: "owner_request",
      ownerRequestId: request.requestId, outTrackId: `sr-owner:${this.deps.controlPlaneEnvironment}:${task.taskId}`,
      operation: updateOnly ? "update" : "create", status: state, outcome: state,
      ...(failedBeforeDispatch ? { dispatched: false } : {}) });
    if (recorded && !updateOnly && state === "sent") this.deps.afterSent(task, receipt);
    // A slow old send must not leave a newer revision/terminal state overwritten.
    const latest = await this.required(task.taskId);
    if (latest.ownerRequest?.status === "expired") {
      await this.rearmExpired(latest, state !== "disabled" && !failedBeforeDispatch);
    } else if (latest.ownerRequest && this.ownerCardStateKey(latest) !== stateKey) {
      if (depth < 3) await this.syncOwnerCard(latest, id, depth + 1);
      else logRepairEvent("session-recovery", "session_recovery_notification", "owner_card_state_changed", { taskId: task.taskId });
    }
  }

  private async cardMayExist(taskId: string, readHistory: () => Promise<boolean>): Promise<boolean> {
    try { return await readHistory(); }
    catch (error) {
      logRepairEvent("session-recovery", "session_recovery_notification", "owner_card_history_unavailable", { taskId, ...repairLogError(error) });
      return true;
    }
  }

  private async rearmExpired(task: RecoveryStoredTask, possiblyDispatched = false): Promise<void> {
    const requestId = task.ownerRequest!.requestId;
    if (!this.deps.tasks.updateOwnerCardExpiry) throw new Error("Expired-card persistence unavailable");
    let rearmed = false;
    await this.deps.tasks.updateOwnerCardExpiry(task.taskId, requestId, async (pending, cardMayExist) => {
      // A late write can leave the card actionable after the previous cleanup was settled.
      if (!possiblyDispatched && !await this.cardMayExist(task.taskId, cardMayExist)) return undefined;
      rearmed = true;
      return { requestId, attempts: pending?.attempts ?? 0, generation: (pending?.generation ?? 0) + 1, nextAttemptAt: this.now() };
    });
    if (rearmed) await this.syncExpired(task.taskId, requestId);
  }

  async syncExpired(taskId: string, requestId: string, assertLease: () => void = () => {}): Promise<void> {
    if (this.activeUpdates >= 2) await new Promise<void>(resolve => this.waiting.push(resolve));
    else this.activeUpdates++;
    try {
      assertLease();
      const update = this.deps.tasks.updateOwnerCardExpiry;
      if (!update) throw new Error("Expired-card persistence unavailable");
      let attempt = 0, generation = 0;
      const claimed = await update.call(this.deps.tasks, taskId, requestId, async (current, cardMayExist) => {
        assertLease();
        if (!current || current.nextAttemptAt > this.now()) return current;
        const mayExist = await this.cardMayExist(taskId, cardMayExist);
        assertLease();
        if (!mayExist) return undefined;
        attempt = current.attempts + 1; generation = current.generation ?? 0;
        return { ...current, attempts: attempt, nextAttemptAt: this.now() + Math.min(30 * 60_000, 30_000 * 2 ** Math.min(attempt - 1, 6)) };
      });
      if (!claimed || !attempt) return;
      assertLease();
      if (!await this.deps.notifier.notifyOwnerRequestExpired?.(taskId)) throw new Error("Expired-card update not confirmed");
      assertLease();
      await this.deps.tasks.appendNotification(taskId, { event_id: `owner-card-expired:${requestId}:${attempt}`, at_ms: this.now(),
        kind: "notification", actor: "service", summary: "自愈过期卡片已置灰", payload: { channel: "owner_card", operation: "update",
          owner_request_id: requestId, kind: "owner_expiry", state: "sent", sent: true } });
      await update.call(this.deps.tasks, taskId, requestId, current => current?.attempts === attempt && (current.generation ?? 0) === generation ? undefined : current);
    } finally {
      const next = this.waiting.shift();
      if (next) next(); else this.activeUpdates--;
    }
  }
  private async required(taskId: string): Promise<RecoveryStoredTask> {
    const task = await this.deps.tasks.find(taskId);
    if (!task) throw new Error("Owner card Task is missing");
    return task;
  }
  private ownsTask(task: RecoveryStoredTask): boolean {
    return resolveTaskControlPlaneEnvironment(task) === this.deps.controlPlaneEnvironment;
  }
  private event(kind: RecoveryTimelineEvent["kind"], actor: RecoveryTimelineEvent["actor"], summary: string, payload: Record<string, unknown>): RecoveryTimelineEvent {
    return { event_id: randomUUID(), at_ms: this.now(), kind, actor, summary, payload };
  }
  private logTask(task: RecoveryStoredTask, job: string, event: string, fields: Parameters<typeof logRepairEvent>[3] = {}): void {
    logRepairEvent("session-recovery", job, event, { environment: this.deps.controlPlaneEnvironment,
      taskId: task.taskId, ownerId: task.request.target.entity_id, botId: task.request.target.bot_id,
      targetEnvironment: task.request.target.env, stateVersion: task.version, ...fields });
  }
}
