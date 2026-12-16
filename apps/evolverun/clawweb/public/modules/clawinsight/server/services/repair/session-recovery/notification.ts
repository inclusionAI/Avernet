import { DingTalkCardNotDispatchedError, type DingTalkNotificationSender } from "../../notifications/dingtalk-sender.js";
import type { RecoveryTaskNotifier } from "./task-service.js";
import { redactPersistableText } from "@avernet/clawweb-shared/server/services/redaction";
import { fromMarkdown } from "mdast-util-from-markdown";
import type { RecoveryActionNotifier } from "./contracts.js";
import type { RecoveryStoredTask, RecoveryTaskStore, RecoveryTimelineEvent } from "./task-contracts.js";
import { resolveTaskControlPlaneEnvironment, type AgentControlPlaneEnvironment } from "../common/task-control-plane.js";
import { logRepairEvent, repairLogError } from "../common/logging.js";
import type { BotDiagnosisRecoveryConfigStore } from '../../monitoring/bot-config-contracts.js';
import { recoveryNotifications, recoveryCardConfiguration } from './bot-configuration.js';
import type { RecoveryAppConfigStore } from './configuration-contracts.js';

export type RecoveryNotificationSender = Pick<DingTalkNotificationSender, "sendNotification"> & Partial<Pick<DingTalkNotificationSender, "sendCard" | "updateCard">>;
export function recoveryOwnerCardTrackId(taskId: string, environment: AgentControlPlaneEnvironment): string {
  return `sr-owner:${environment}:${taskId}`;
}

function cardText(text: string): string {
  if (Buffer.byteLength(text) <= 1000) return text;
  let prefix = ""; for (const char of text) { if (Buffer.byteLength(prefix + char) > 900) break; prefix += char; }
  return `${prefix}\n（完整事项见任务页）`;
}

// Actionable text is either complete or explicitly delegated to the full Task.
// Never cut a material list or a permission URL in the middle.
function ownerCardText(text: string, overflow: string): string {
  return Buffer.byteLength(text) <= 1024 ? text : overflow;
}

type OwnerNotice = Parameters<RecoveryTaskNotifier["notify"]>[0];

function ownerNoticeTitle(input: OwnerNotice): string {
  if (input.kind === "plan") return input.repairTicket ? "Repair V2｜修复方案待确认" : "会话自愈方案待确认";
  const label = input.repairTicket ? "Repair V2｜" : "会话自愈";
  if (input.effect === "recovered") return label + "已恢复，有后续建议";
  if (input.handoff?.reason === "owner_material_needed") return input.repairTicket ? "Repair V2｜请补充任务材料" : "请补充任务材料";
  return label + "需要人工处理";
}

function taskUrl(baseUrl: string, taskId: string): string {
  const url = new URL("/insight", baseUrl);
  url.searchParams.set("module", "monitoring");
  url.searchParams.set("recoveryTaskId", taskId);
  return url.href;
}

export class SessionRecoveryNotifier implements RecoveryTaskNotifier {
  constructor(private readonly sender: RecoveryNotificationSender | null | undefined,
    private readonly publicBaseUrl: string, private readonly config: RecoveryAppConfigStore,
    private readonly controlPlaneEnvironment?: AgentControlPlaneEnvironment,
    private readonly botConfigurations?: BotDiagnosisRecoveryConfigStore,
    private readonly resolveSessionUrl?: (input: { botId: string; ownerId: string; sessionKey: string }) => string | undefined) {}

  async notifyOwnerRequest({ task, updateOnly }: { task: RecoveryStoredTask; updateOnly: boolean }): Promise<boolean> {
    const context = { environment: this.controlPlaneEnvironment, targetEnvironment: task.request.target.env,
      taskId: task.taskId, botId: task.request.target.bot_id, ownerId: task.request.target.entity_id,
      ownerRequestId: task.ownerRequest?.requestId, channel: "owner_card", notificationKind: "owner_request",
      operation: updateOnly ? "update" : "create", outTrackId: this.controlPlaneEnvironment
        ? recoveryOwnerCardTrackId(task.taskId, this.controlPlaneEnvironment) : undefined };
    const prepared = await this.prepareOwnerCard(task).catch(error => {
      logRepairEvent("session-recovery", "session_recovery_notification", "preparation_failed", { ...context, ...repairLogError(error) });
      return undefined;
    });
    if (!prepared) return false;
    const { request, environment, config } = prepared;
    if (!this.sender?.sendCard || !this.sender.updateCard) {
      throw new DingTalkCardNotDispatchedError(new Error("Native card notification unavailable"));
    }
    const terminal = ["completed", "failed", "canceled"].includes(task.status);
    const canConfirm = !terminal && request.status === "pending";
    const cardParamMap = {
      ...this.ownerCardFields({ taskId: task.taskId, botId: task.request.target.bot_id,
        ownerId: task.request.target.entity_id, sessionKey: task.request.session_key }, environment),
      request_id: request.requestId, title: task.request.ticket ? "Repair V2｜权限待处理" : "请处理任务待办",
      summary: ownerCardText(request.summary, "当前任务需要处理权限申请，具体对象和操作请见下方。"),
      instructions: ownerCardText(request.instructions, "请打开任务详情，查看完整的权限对象、处理事项和入口。"),
      confirm_visible: "true", confirm_enabled: String(canConfirm), confirm_status: canConfirm ? "normal" : "disabled",
      confirm_label: request.status === "expired" ? "待办已过期" : request.status === "confirmed" ? "已处理" : "已处理，继续任务" };
    const outTrackId = recoveryOwnerCardTrackId(task.taskId, environment);
    const startedAt = Date.now();
    logRepairEvent("session-recovery", "session_recovery_notification", "sending", context);
    if (updateOnly) await this.sender.updateCard({ outTrackId, cardParamMap });
    else await this.sender.sendCard({ outTrackId, cardParamMap, recipientUserId: task.request.target.entity_id,
      templateId: config.template_id, callbackRouteKey: config.callback_route_key });
    logRepairEvent("session-recovery", "session_recovery_notification", "request_succeeded", { ...context,
      outcome: "succeeded", status: updateOnly ? "updated" : "delivered", elapsedMs: Date.now() - startedAt });
    return true;
  }

  async notifyOwnerRequestExpired(taskId: string): Promise<boolean> {
    if (!this.sender?.updateCard || !this.controlPlaneEnvironment) throw new Error("Owner card update unavailable");
    await this.sender.updateCard({ outTrackId: recoveryOwnerCardTrackId(taskId, this.controlPlaneEnvironment),
      cardParamMap: { confirm_enabled: "false", confirm_status: "disabled", confirm_label: "待办已过期" } });
    return true;
  }

  private async prepareOwnerCard(task: RecoveryStoredTask) {
    const request = task.ownerRequest, environment = this.controlPlaneEnvironment;
    const skipped = (reason: string) => {
      logRepairEvent("session-recovery", "session_recovery_notification", "skipped", { environment,
        targetEnvironment: task.request.target.env, taskId: task.taskId, botId: task.request.target.bot_id,
        ownerId: task.request.target.entity_id, ownerRequestId: request?.requestId,
        channel: "owner_card", notificationKind: "owner_request", reason });
      return undefined;
    };
    if (!request) return skipped("owner_request_missing");
    if (!environment) return skipped("control_plane_unconfigured");
    if (resolveTaskControlPlaneEnvironment(task) !== environment) return skipped("wrong_control_plane");
    if (!(await recoveryNotifications(this.botConfigurations, task.request.target, this.config, task.taskId)).owner)
      return skipped("owner_disabled_or_unavailable");
    const config = await recoveryCardConfiguration(this.config, environment, { taskId: task.taskId,
      botId: task.request.target.bot_id, ownerId: task.request.target.entity_id, targetEnvironment: task.request.target.env });
    if (!config) return skipped("card_unconfigured");
    if (!config.callback_route_key) return skipped("callback_route_unconfigured");
    return { request, environment, config };
  }

  private ownerCardFields(input: Pick<OwnerNotice, "taskId" | "botId" | "ownerId" | "sessionKey">, environment: AgentControlPlaneEnvironment) {
    const { taskId, botId, ownerId, sessionKey } = input;
    return { task_id: taskId, request_id: "", control_plane: environment, bot_id: cardText(botId),
      session_key: cardText(sessionKey), task_url: taskUrl(this.publicBaseUrl, taskId),
      session_url: this.sessionUrl({ botId, ownerId, sessionKey }),
      // Clear retired display fields on updates. Only a permission request enables confirmation.
      status: "", confirm_visible: "false", confirm_enabled: "false", confirm_status: "disabled", confirm_label: "" };
  }

  private sessionUrl(input: { botId: string; ownerId: string; sessionKey: string }): string {
    if (!input.sessionKey) return "";
    // An oversized navigation URL must be omitted, never truncated into a different target.
    return ownerCardText(this.resolveSessionUrl?.(input) ?? "", "");
  }

  private handoffInstructions(input: OwnerNotice): string {
    const instructions = input.handoff?.instructions ?? "请查看下方任务详情，按完整处理事项继续。";
    const sessionUrl = input.handoff?.reason === "owner_material_needed" ? this.sessionUrl(input) : undefined;
    if (!sessionUrl) return instructions;
    const entry = `\n\n[去原会话补材料](${sessionUrl})`;
    const fallback = ownerCardText(`请查看任务详情中的完整补料清单。${entry}`, "请打开任务详情，查看完整补料清单及原会话入口。");
    return ownerCardText(instructions + entry, fallback);
  }

  async notify(input: OwnerNotice): Promise<boolean> {
    const environment = this.controlPlaneEnvironment;
    const plan = input.kind === "plan";
    const context = { environment, targetEnvironment: input.targetEnvironment, taskId: input.taskId,
      botId: input.botId, ownerId: input.ownerId, notificationKind: input.kind, handoffReason: input.handoff?.reason,
      channel: plan && !input.repairTicket ? "owner_text" : "owner_card" };
    const skipped = (reason: string) => {
      logRepairEvent("session-recovery", "session_recovery_notification", "skipped", { ...context, reason });
      return false;
    };
    if (!(await recoveryNotifications(this.botConfigurations, { bot_id: input.botId, entity_id: input.ownerId,
      env: input.targetEnvironment, engine: 'OC' }, this.config, input.taskId)).owner) return skipped("owner_disabled_or_unavailable");
    if (!this.sender) throw new Error("Notification unavailable");
    const config = environment && (!plan || input.repairTicket)
      ? await recoveryCardConfiguration(this.config, environment, context) : null;
    const startedAt = Date.now();
    const title = ownerNoticeTitle(input);
    const planTrackId = plan && environment && input.planDigest
      ? `sr-owner-plan:${environment}:${input.taskId}:${input.planDigest.slice(0, 24)}` : undefined;
    // Preserve existing plan delivery where native cards are unavailable. Never resend an uncertain delivery.
    if (plan && (!config || !this.sender.sendCard || !planTrackId)) {
      const textContext = { ...context, channel: "owner_text" };
      logRepairEvent("session-recovery", "session_recovery_notification", "sending", textContext);
      await this.sender.sendNotification({ recipientUserId: input.ownerId, title,
        text: `${input.summary}\n\n[查看完整方案、证据及任务时间线](${taskUrl(this.publicBaseUrl, input.taskId)})` });
      logRepairEvent("session-recovery", "session_recovery_notification", "request_succeeded", { ...textContext,
        outcome: "succeeded", status: "accepted", elapsedMs: Date.now() - startedAt });
      return true;
    }
    if (!environment) return skipped("control_plane_unconfigured");
    if (!config) return skipped("card_unconfigured");
    if (!this.sender.sendCard) throw new Error("Native card notification unavailable");
    const outTrackId = planTrackId ?? `sr-owner-handoff:${environment}:${input.taskId}`;
    const summary = plan ? ownerCardText(input.summary, "修复方案较长，请打开任务详情查看完整方案。")
      : input.handoff?.summary ?? ownerCardText(input.summary, "处理说明较长，请打开任务详情查看完整内容。");
    const instructions = plan ? "请打开任务详情，核对修改范围、风险和验证方式，再确认方案或提出修改意见。" : this.handoffInstructions(input);
    const cardContext = { ...context, outTrackId, operation: "create" };
    logRepairEvent("session-recovery", "session_recovery_notification", "sending", cardContext);
    await this.sender.sendCard({ recipientUserId: input.ownerId, outTrackId, templateId: config.template_id,
      cardParamMap: { ...this.ownerCardFields(input, environment), title, summary, instructions } });
    logRepairEvent("session-recovery", "session_recovery_notification", "request_succeeded", { ...cardContext,
      outcome: "succeeded", status: "delivered", elapsedMs: Date.now() - startedAt });
    return true;
  }
}

type GroupNotification = Parameters<RecoveryActionNotifier["after"]>[0];
type MarkdownNode = { type: string; value?: string; children?: MarkdownNode[] };
function plainText(node: MarkdownNode): string {
  // Full commands, raw HTML and images belong in the linked task, not in a short notification.
  if (["code", "html", "image", "imageReference"].includes(node.type)) return "";
  if (typeof node.value === "string") return node.value;
  const separator = ["root", "blockquote", "list", "listItem"].includes(node.type) ? " " : "";
  return node.children?.map(plainText).join(separator) ?? "";
}
function escapeMarkdown(value: string): string {
  return value.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/[\\`*_[\]{}()#+.!|~-]/g, "\\$&");
}
function clip(value: string, limit: number): string {
  // Redact the complete, already bounded source before presentation trimming. A byte slice can split UTF-8.
  const text = plainText(fromMarkdown(redactPersistableText(value, Number.MAX_SAFE_INTEGER))).replace(/\s+/g, " ").trim();
  if (!text) return value.trim() ? "详细内容请查看任务页。" : "";
  if (Array.from(text).length <= limit) return escapeMarkdown(text);
  let prefix = "";
  for (const { segment } of new Intl.Segmenter("zh", { granularity: "sentence" }).segment(text)) {
    if (Array.from(prefix + segment).length > limit) break;
    prefix += segment;
  }
  return prefix.trim() ? `${escapeMarkdown(prefix.trim())}（完整内容见任务页）` : "内容较长，请查看完整任务。";
}

function notificationContent(task: RecoveryStoredTask, event: RecoveryTimelineEvent, kind: GroupNotification["kind"], baseUrl: string) {
  const repair = !!task.request.ticket;
  const activity = repair ? "修复" : "自愈";
  let title: string;
  const sections: string[] = [];
  const section = (label: string, value: string, limit = 240) => {
    const text = clip(value, limit);
    if (text) sections.push(`**【${label}】**\n\n${text}`);
  };
  const list = (label: string, values: string[]) => {
    if (values.length) sections.push(`**【${label}】**\n\n${values.slice(0, 5).map(value => `- ${clip(value, 120)}`).join("\n")}`
      + (values.length > 5 ? "\n\n其余事项见任务页。" : ""));
  };
  const intervention = () => {
    const purposes = task.timeline.flatMap(item => {
      const request = item.payload.request as Record<string, unknown> | undefined;
      const result = item.payload.result as Record<string, unknown> | undefined;
      if (item.kind !== "operation" || result?.dry_run === true || !request
        || typeof request.message !== "string" && typeof request.actionId !== "string") return [];
      const action = typeof request.actionId === "string" ? task.plan?.actions.find(value => value.actionId === request.actionId) : null;
      return [action?.summary ?? (typeof request.purpose === "string" ? request.purpose : item.summary)];
    });
    const unique = [...new Set(purposes.filter(value => value.trim()))];
    if (unique.length > 1) list("本次干预", unique);
    else section("本次干预", unique[0] ?? (task.level === "debug" ? "仅分析，未实际干预。" : "未记录可确认的干预动作，详情见任务页。"), 180);
  };
  if (kind === "message") {
    const status = event.payload.status;
    title = status === "failed" ? "恢复消息发送失败" : status === "unknown" ? "恢复消息投递未确认" : "已提交恢复消息";
    section("本次干预", event.summary, 180);
    section("当前结果", status === "failed" ? "发送调用失败，详见任务中的实际回执。"
      : status === "unknown" ? "发送结果未知，需核对原会话；不会因此重新执行业务动作。"
      : "恢复消息已提交，触达和恢复效果尚待验证。");
  } else if (kind === "owner_card_sent") {
    const request = task.ownerRequest;
    const sameRequest = request && event.payload.owner_request_id === request.requestId;
    title = "已向 Owner 发送权限待办卡片";
    if (sameRequest) {
      section("受阻原因", request.summary);
      section("需要 Owner 处理", request.instructions);
    }
    section("当前状态", sameRequest && task.status === "waiting_owner" && request.status === "pending"
      ? "权限待办卡片已发送，等待 Owner 处理。处理后请在钉钉私聊卡片上点击「已处理，继续任务」。"
      : "权限待办卡片已发送，最新处理进展见任务页。");
  } else if (kind === "plan") {
    const plan = event.payload.plan as RecoveryStoredTask["plan"];
    title = "已形成修复方案";
    section("方案", plan?.summary ?? event.summary);
    list("主要动作", plan?.actions.map(action => action.summary) ?? []);
    list("需要配合", plan?.owner_cooperation.map(item => item.request) ?? []);
    section("当前状态", task.level === "debug" ? "仅分析，未实际干预。"
      : task.status === "waiting_owner" ? "等待 Owner 完成配合事项并确认方案。" : "按任务已有授权继续处理。", 200);
  } else if (kind === "execution") {
    title = event.payload.success === true ? "修复方案执行完成" : "修复方案执行未完成";
    section("执行结果", event.summary);
    if (event.payload.success === true) section("后续处理", "继续核对原任务的执行效果，方案执行完成不代表业务已恢复。", 200);
  } else {
    const ownerHandoff = task.completionReason === "owner_handoff";
    if (ownerHandoff) title = `已转交 Owner，${activity}已结束`;
    else if (task.completionReason === "target_unavailable") title = `目标不可用，${activity}已结束`;
    else if (task.completionReason === "user_continued") title = `用户已接手，${activity}已让路`;
    else if (task.status === "completed") title = "任务已完成";
    else if (task.status === "failed") title = task.phase === "verify" && task.judgment?.effect === "not_recovered"
      ? `${activity}处理结束` : "任务执行失败";
    else title = "任务已停止";
    section("任务总结", task.final_summary ?? "摘要暂不可用，请查看完整任务与处理记录。", 2000);
    if (!task.final_summary) intervention();
    const delivery = task.judgment?.delivery === "confirmed" ? "**消息已触达**：恢复指引已确认出现在原会话中。"
      : "**消息触达未确认**：尚无证据确认恢复指引进入原会话。";
    const response = { acted: "**Bot 已采取行动**：已采纳指引并实际执行。", replied: "**Bot 已回复**：尚未确认实际采取恢复行动。",
      none: "**尚未观察到 Bot 响应**。", unknown: "**Bot 响应无法判断**。" };
    if ((!repair || task.request.session_key) && task.completionReason !== "user_continued") sections.push(`**【已验证的情况】**\n\n- ${delivery}\n- ${response[task.judgment?.response ?? "unknown"]}`);
    const effects = { recovered: "原任务已恢复", not_recovered: "原任务未恢复", unknown: "恢复效果尚未确认", not_intervened: "未实际干预" };
    const effect = task.judgment?.effect ?? "unknown";
    sections.push(`**【恢复结论】**\n\n${effect === "recovered" ? `<font color="#16803C">${effects[effect]}</font>` : effects[effect]}`);
    if (ownerHandoff) {
      const handoff = task.timeline.findLast(item => item.kind === "termination" && item.payload.completion_reason === "owner_handoff");
      const summary = task.judgment?.summary?.trim() || handoff?.summary.trim() || task.final_summary?.trim()
        || "转交说明暂不可用，请查看完整任务与处理记录。";
      // Leave room for the existing task summary, UTF-8 and Markdown escaping.
      section("转交原因与 Owner 处理事项", summary, 1600);
      section("结束说明", `本次${activity}已结束，后续由 Owner 处理。`);
    } else if (task.completionReason !== undefined || task.status === "failed" || task.status === "canceled") section("结束说明", event.summary);
  }
  const heading = `${repair ? "Repair V2" : "会话自愈"}｜${title}`;
  const context = `**Bot**：${clip(task.request.target.bot_id, 150)}\n\n**Entity ID**：${clip(task.request.target.entity_id, 150)}`;
  return { title: heading, text: `## ${heading}\n\n${[context, ...sections].join("\n\n")}\n\n[查看完整任务与处理记录](${taskUrl(baseUrl, task.taskId)})` };
}

/** One optional group channel; no task state, approvals or Agent output depend on delivery. */
export class SessionRecoveryGroupNotifier implements RecoveryActionNotifier {
  constructor(private readonly deps: {
    controlPlaneEnvironment: AgentControlPlaneEnvironment;
    tasks: Pick<RecoveryTaskStore, "find" | "appendNotification">;
    config: RecoveryAppConfigStore;
    botConfigurations?: BotDiagnosisRecoveryConfigStore;
    sender: { send(input: { webhook: string; timeoutSeconds: number; title: string; text: string }): Promise<void> };
    publicBaseUrl: string;
  }) {}

  after(input: GroupNotification): void {
    setImmediate(() => {
      void this.notify(input).catch(error => logRepairEvent("session-recovery", "session_recovery_notification", "group_unavailable", {
        environment: this.deps.controlPlaneEnvironment, taskId: input.taskId, operation: input.kind, ...repairLogError(error) }));
    });
  }
  private async notify(input: GroupNotification): Promise<void> {
    const task = await this.deps.tasks.find(input.taskId);
    const context = { environment: this.deps.controlPlaneEnvironment, taskId: input.taskId,
      channel: "group_webhook", notificationKind: input.kind,
      botId: task?.request.target.bot_id, ownerId: task?.request.target.entity_id, targetEnvironment: task?.request.target.env };
    const skipped = (reason: string) => logRepairEvent("session-recovery", "session_recovery_notification", "skipped", { ...context, reason });
    if (!task) return skipped("task_missing");
    if (resolveTaskControlPlaneEnvironment(task) !== this.deps.controlPlaneEnvironment) return skipped("wrong_control_plane");
    const config = (await recoveryNotifications(this.deps.botConfigurations, task.request.target, this.deps.config, task.taskId)).group;
    if (!config) return skipped("group_disabled_or_unavailable");
    // Reuse the complete tool audit; uncertain delivery must not be treated as no intervention.
    if (input.kind === "result" && task.interventionStatus === "none") return skipped("no_intervention");
    const webhook = config.webhook;
    const source = task.timeline.find(event => event.event_id === input.eventId);
    if (!source) return skipped("source_event_missing");
    if (input.kind === "result" && (task.completionReason === "insufficient_evidence" || source.payload.failure_code === "INSUFFICIENT_EVIDENCE")) return skipped("insufficient_evidence");
    if (input.kind === "owner_card_sent" && (source.kind !== "notification" || source.payload.channel !== "owner_card"
      || source.payload.operation !== "create" || source.payload.state !== "sent" || source.payload.sent !== true)) return skipped("owner_card_not_delivered");
    const id = `notification-${input.kind}-${input.kind === "owner_card_sent" ? task.taskId : input.eventId}`;
    const phase = input.kind === "plan" ? "plan" : input.kind === "message" ? "observe" : input.kind === "execution" ? "apply" : task.phase;
    const payload = { channel: "group_webhook", kind: input.kind, source_event_id: input.eventId, phase };
    const claimed = await this.deps.tasks.appendNotification(input.taskId, {
      event_id: id, at_ms: Date.now(), kind: "notification", actor: "service",
      summary: "正在发送自愈群通知", payload: { ...payload, state: "sending" },
    });
    if (!claimed) return skipped("duplicate_notification");
    const startedAt = Date.now();
    logRepairEvent("session-recovery", "session_recovery_notification", "sending", context);
    let sent = false;
    try {
      await this.deps.sender.send({ webhook, timeoutSeconds: config.timeout_seconds,
        ...notificationContent(task, source, input.kind, this.deps.publicBaseUrl) });
      sent = true;
      logRepairEvent("session-recovery", "session_recovery_notification", "request_succeeded", { ...context,
        outcome: "succeeded", status: "accepted", elapsedMs: Date.now() - startedAt });
    } catch (error) {
      logRepairEvent("session-recovery", "session_recovery_notification", "group_unconfirmed", {
        ...context, outcome: "failed", status: "unconfirmed", elapsedMs: Date.now() - startedAt, ...repairLogError(error) });
    }
    await this.deps.tasks.appendNotification(input.taskId, {
      event_id: `${id}-result`, at_ms: Date.now(), kind: "notification", actor: "service",
      summary: sent ? "自愈群通知已发送" : "自愈群通知发送未确认，原任务继续处理",
      payload: { ...payload, state: sent ? "sent" : "failed", sent },
    });
  }
}
