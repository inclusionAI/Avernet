import { DingTalkCardNotDispatchedError } from "../../notifications/dingtalk-sender.js";
import { planCardDay, type PlanNotificationMode, type PlanRecord, type SessionRecoveryPlanObservations } from "../../../repositories/repair/session-recovery-plan-observation.js";
import { cardText, ownerCardText } from "../common/card-text.js";
import type { AgentControlPlaneEnvironment } from "../common/task-control-plane.js";
import { recoveryCardConfiguration } from "./bot-configuration.js";
import type { RecoveryAppConfigStore } from "./configuration-contracts.js";
import type { RecoveryNotificationSender } from "./notification.js";
import type { RecoveryStoredTask, RecoveryTaskStore } from "./task-contracts.js";

export const PLAN_NOTIFICATIONS_KEY = "session_recovery_plan_notifications";

export type PlanCardDeps = {
  environment: AgentControlPlaneEnvironment;
  config: RecoveryAppConfigStore;
  sender?: RecoveryNotificationSender | null;
  tasks: Pick<RecoveryTaskStore, "find" | "appendNotification">;
  enabled: (task: RecoveryStoredTask) => Promise<boolean>;
  taskPageUrl: string;
  now: () => number;
};

export async function planNotificationMode({ config, environment }: PlanCardDeps): Promise<PlanNotificationMode> {
  try {
    const row = await config.findByKey(PLAN_NOTIFICATIONS_KEY);
    if (row?.enabled !== 1) return "observe";
    const settings = JSON.parse(row.config_json);
    for (const [key, entry] of Object.entries(settings)) {
      if ((key !== "pre" && key !== "prod") || !entry || typeof entry !== "object" ||
          Object.keys(entry).length !== 1 || !("mode" in entry) ||
          (entry.mode !== "observe" && entry.mode !== "send")) return "observe";
    }
    return settings[environment]?.mode === "send" ? "send" : "observe";
  } catch {
    return "observe";
  }
}

function link(base: string, taskId: string) {
  const url = new URL(base);
  url.searchParams.set("recoveryTaskId", taskId);
  return url.href;
}

const receiptId = (id: string) => "plan-card-" + id;

type CardMember = { issue_id: string; session_hash: string; bot_id: string; task_id: string; targetKey: string };

async function cardContents(records: SessionRecoveryPlanObservations, deps: PlanCardDeps,
  task: RecoveryStoredTask, record: PlanRecord) {
  const members = await records.cardMembers(record, deps.now());
  const target = task.request.target;
  const allowed = new Map<string, RecoveryStoredTask | null>();
  const eligible: CardMember[] = [];
  let firstNotified: string | undefined;
  let created = false;
  for (const member of members) {
    const current = member.task_id === task.taskId;
    const sameIssue = member.issue_id === record.issue_id;
    if (!member.pending && !member.create_slot && (!sameIssue || firstNotified)) continue;
    const previous = current ? task : await deps.tasks.find(member.task_id);
    if (!previous || previous.controlPlaneEnvironment !== deps.environment ||
        previous.request.target.entity_id !== target.entity_id) continue;
    if (!current) {
      const confirmed = previous.timeline.some(event => event.event_id === receiptId(member.task_id)
        && event.payload.channel === "plan_card" && event.payload.sent === true);
      if (!confirmed) continue;
      if (sameIssue) firstNotified ??= member.task_id;
    }
    if (member.create_slot) created = true;
    if (!member.pending) continue;
    const { bot_id, env } = previous.request.target;
    const key = JSON.stringify([env, bot_id]);
    if (bot_id !== target.bot_id || env !== target.env) {
      if (!allowed.has(key)) allowed.set(key, await deps.enabled(previous) ? previous : null);
      if (!allowed.get(key)) continue;
    }
    eligible.push({ ...member, bot_id, targetKey: key });
  }
  if (!created || !eligible.some(member => member.task_id === task.taskId)) return;
  return { eligible, firstNotified, allowed };
}

function cardInstructions(members: CardMember[], taskPageUrl: string) {
  // Newest pending member supplies the link, even when a newer sibling has just closed.
  const groups = new Map<string, { bot_id: string; task_id: string; sessions: Set<string> }>();
  for (const member of members) {
    const sessions = groups.get(member.issue_id)?.sessions ?? new Set<string>();
    sessions.add(member.session_hash);
    groups.delete(member.issue_id);
    groups.set(member.issue_id, { bot_id: member.bot_id, task_id: member.task_id, sessions });
  }
  const issues = [...groups.values()].reverse();
  const links: string[] = [];
  for (const item of issues) {
    const bot = item.bot_id.replace(/[^\p{L}\p{N}_.-]/gu, " ");
    const line = `[${bot} · ${item.sessions.size} 个会话](${link(taskPageUrl, item.task_id)})`;
    if (Buffer.byteLength([...links, line].join("\n")) > 800) break;
    links.push(line);
  }
  if (links.length < issues.length) links.push(`[查看全部待处理任务](${taskPageUrl})`);
  return ownerCardText([`待确认问题 ${issues.length} 项`, ...links].join("\n"), "请在自愈任务列表查看待确认方案。");
}

/** Only confirmed delivery creates history. Never infer delivery from a grouping decision. */
export async function deliverPlanCard(records: SessionRecoveryPlanObservations, deps: PlanCardDeps,
  task: RecoveryStoredTask, record: PlanRecord, templateId: string, assertHeld: () => void) {
  let dispatched = false;
  try {
    const { environment, tasks, sender, taskPageUrl } = deps;
    const creation = record.operation === "create";
    const contents = await cardContents(records, deps, task, record);
    if (!contents) return "skipped";
    const { eligible, firstNotified } = contents;
    const outTrackId = "sr-plan-" + record.card_id;
    const title = "会话自愈方案待确认";
    const summary = ownerCardText(task.plan!.summary, "请在任务详情查看完整方案。");
    const instructions = cardInstructions(eligible, taskPageUrl);
    const cardParamMap = { title, summary, instructions, task_id: task.taskId, task_url: link(taskPageUrl, task.taskId),
      bot_id: cardText(task.request.target.bot_id), control_plane: environment, request_id: "", session_key: "",
      session_url: "", status: "", confirm_visible: "false", confirm_enabled: "false", confirm_status: "disabled", confirm_label: "" };
    if (!sender?.sendCard || !sender.updateCard) return "skipped";
    if (!await deps.enabled(task) || await planNotificationMode(deps) !== "send") return "skipped";
    if (!await records.stillPending(task.taskId, deps.now())) return "skipped";
    if (planCardDay(record.observed_at_ms) !== planCardDay(deps.now())) return "rollover";
    assertHeld();
    let rollover = false;
    // Token acquisition may wait on the network. Recheck eligibility at the actual HTTP boundary.
    const beforeDispatch = async () => {
      const disabled = new Set<string>();
      for (const [key, previous] of contents.allowed) {
        if (previous && !await deps.enabled(previous)) disabled.add(key);
      }
      if (!await deps.enabled(task) || await planNotificationMode(deps) !== "send") throw new Error("Plan card disabled");
      const cards = await recoveryCardConfiguration(deps.config, environment);
      if (!cards || cards.template_id !== templateId) throw new Error("Plan card template no longer available");
      const latest = await records.cardMembers(record, deps.now());
      const pending = new Set(latest.filter(item => item.pending).map(item => item.task_id));
      if (!pending.has(task.taskId)) throw new Error("Plan no longer pending");
      cardParamMap.instructions = cardInstructions(eligible.filter(item =>
        pending.has(item.task_id) && !disabled.has(item.targetKey)), taskPageUrl);
      assertHeld();
      rollover = planCardDay(record.observed_at_ms) !== planCardDay(deps.now());
      if (rollover) throw new Error("Plan card day changed");
    };
    dispatched = true;
    try {
      if (creation) await sender.sendCard({ outTrackId, cardParamMap, templateId,
        recipientUserId: task.request.target.entity_id, beforeDispatch });
      else await sender.updateCard({ outTrackId, cardParamMap, beforeDispatch, confirmUpdate(body) {
        if (body.success !== true || body.result !== true) throw new Error("Plan card update is unconfirmed");
      } });
    } catch (error) {
      if (!(error instanceof DingTalkCardNotDispatchedError)) throw error;
      dispatched = false;
      return rollover ? "rollover" : "skipped";
    }
    await tasks.appendNotification(task.taskId, {
      event_id: receiptId(task.taskId), at_ms: deps.now(), kind: "notification", actor: "service",
      summary: creation ? "方案卡片已发送" : "当天的方案卡片已更新",
      payload: { channel: "plan_card", kind: "plan", sent: true, operation: creation ? "create" : firstNotified ? "merge" : "append",
        source_event_id: task.timeline.findLast(event => event.kind === "plan")?.event_id,
        ...(creation ? { card_content: [title, summary, cardParamMap.instructions].join("\n\n") } : {}),
        ...(firstNotified ? { first_task_id: firstNotified } : {}) },
    });
    return "delivered";
  } finally {
    // A missing response cannot establish non-delivery. Keep that slot even if saving the receipt failed.
    if (!dispatched) await records.discardUnsent(record);
  }
}
