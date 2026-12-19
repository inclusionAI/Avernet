import { groupRoute } from "../common/group-route.js";
import type { DingTalkWebhookSender } from "../../notifications/dingtalk-webhook-sender.js";
import type { DingTalkNotificationSender } from "../../notifications/dingtalk-sender.js";
import { cardText, ownerCardText } from "../common/card-text.js";
import { cardConfiguration, type RecoveryAppConfigStore } from "../common/card-configuration.js";
import { logRepairEvent, repairLogError } from "../common/logging.js";
import type { RepairTask } from "./contracts.js";

export type RepairCardSender = Partial<Pick<DingTalkNotificationSender, "sendCard" | "updateCard">>;
export type SessionLink = (input: { botId: string; ownerId: string; sessionKey: string; env?: "pre" | "prod" }) => string | undefined;

type Notice = "permission" | "materials" | "plan";
const titles = { permission: "任务修复需要权限", materials: "请补充任务材料", plan: "请确认任务修复方案" };

export class RepairNotifier {
  constructor(
    private config: RecoveryAppConfigStore,
    private baseUrl: string,
    private sender?: RepairCardSender | null,
    private sessionLink?: SessionLink,
    private groupSender?: Pick<DingTalkWebhookSender, "send">,
  ) {}

  async notify(task: RepairTask, kind: Notice, updateOnly = false) {
    await Promise.all([this.card(task, kind, updateOnly), !updateOnly && this.group(task, kind)]);
  }

  private async group(task: RepairTask, kind: Notice) {
    const { taskId, controlPlaneEnvironment: environment } = task;
    const context = { taskId, environment, notificationKind: kind, channel: "group_webhook" };
    if (!this.groupSender) return;
    try {
      const config = await this.config.findByKey("runtime_repair_notification_routes");
      if (config?.enabled !== 1) return;
      const route = groupRoute(config.config_json, environment);
      if (!route) return;
      const title = titles[kind];
      const detail = new URL("/evolve/repair-runs/" + taskId, this.baseUrl);
      await this.groupSender.send({
        webhook: route.webhook,
        timeoutSeconds: route.timeout_seconds,
        title,
        text: title + "\n\n[查看任务修复详情](" + detail.href + ")",
      });
      logRepairEvent("runtime-repair", "runtime_repair_notification", "sent", context);
    } catch (error) {
      logRepairEvent("runtime-repair", "runtime_repair_notification", "group_unconfirmed", {
        ...context,
        ...repairLogError(error),
      });
    }
  }

  private async card(task: RepairTask, kind: Notice, updateOnly: boolean) {
    const { taskId, controlPlaneEnvironment: plane, request, ownerRequest: todo } = task;
    const context = { taskId, environment: plane, notificationKind: kind, ownerId: request.target.entity_id };
    try {
      const row = await this.config.findByKey("runtime_repair_cards");
      const card = row?.enabled === 1 && cardConfiguration(JSON.parse(row.config_json))[plane];
      if (!card || !this.sender?.sendCard || !card.callback_route_key) {
        logRepairEvent("runtime-repair", "runtime_repair_notification", "unavailable", { ...context, outcome: "failed" });
        return;
      }
      const permission = kind === "permission";
      const pending = permission && task.status === "waiting_owner" && todo?.status === "pending";
      const handoff = task.timeline.findLast((e) => e.kind === "termination")?.payload.handoff as
        | { summary: string; instructions: string }
        | undefined;
      const title = titles[kind];
      const summary = permission ? todo?.summary : kind === "plan" ? task.plan?.summary : handoff?.summary;
      const instructions = permission
        ? todo?.instructions
        : kind === "plan"
          ? "请进入任务修复详情查看方案，确认后再执行。"
          : handoff?.instructions;
      const sessionUrl = request.session_key
        ? this.sessionLink?.({
            botId: request.target.bot_id,
            ownerId: request.target.entity_id,
            sessionKey: request.session_key,
          })
        : undefined;
      const cardParamMap = {
        task_id: taskId,
        control_plane: plane,
        request_id: permission ? todo!.requestId : "",
        bot_id: cardText(request.target.bot_id),
        session_key: cardText(request.session_key),
        title,
        summary: ownerCardText(summary ?? title, "完整事项请查看任务修复详情。"),
        instructions: ownerCardText(instructions ?? "", "请打开任务修复详情查看完整处理事项。"),
        task_url: new URL("/evolve/repair-runs/" + taskId, this.baseUrl).href,
        session_url: ownerCardText(sessionUrl ?? "", ""),
        status: "",
        confirm_visible: String(permission),
        confirm_enabled: String(pending),
        confirm_status: pending ? "normal" : "disabled",
        confirm_label: pending ? "已处理，继续任务" : todo?.status === "confirmed" ? "已处理" : "已结束",
      };
      const outTrackId = permission
        ? "rr-owner:" + plane + ":" + taskId
        : "rr-" + kind + ":" + plane + ":" + taskId + ":" + task.resultVersion;
      if (updateOnly) await this.sender.updateCard?.({ outTrackId, cardParamMap });
      else
        await this.sender.sendCard({
          outTrackId,
          cardParamMap,
          templateId: card.template_id,
          callbackRouteKey: card.callback_route_key,
          recipientUserId: request.target.entity_id,
        });
      logRepairEvent("runtime-repair", "runtime_repair_notification", "sent", context);
    } catch (error) {
      logRepairEvent("runtime-repair", "runtime_repair_notification", "failed", { ...context, ...repairLogError(error) });
    }
  }
}
