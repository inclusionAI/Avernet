import { BotEngineOperations } from "@avernet/clawweb-shared/server/services/bot-runtime";
import { redactPersistableText } from "@avernet/clawweb-shared/server/services/redaction";
import { supportsBcsLookup } from "./bcs-session.js";
import { recoveryActionOperations } from "./action-scope.js";
import type { ExecutionTask, RecoveryTimelineEvent } from "./execution-contracts.js";

export function redactLead(text: string) {
  // Upstream also supplies partially masked addresses. Remove the whole address before general redaction.
  const hint = text.replace(/(?<![A-Z0-9._%+*-])[A-Z0-9._%+*-]+@[A-Z0-9.*-]+\.[A-Z]{2,}\b/gi, "[REDACTED_EMAIL]");
  return redactPersistableText(hint);
}

/** Bound the agent view and retain the latest send receipt. Raw tool payloads remain in the audit. */
export function bootstrapTimeline(events: RecoveryTimelineEvent[],
  created: (event: RecoveryTimelineEvent) => RecoveryTimelineEvent, keep?: RecoveryTimelineEvent) {
  const latestMessage = [...events].reverse().find(event => event.kind === "operation"
    && typeof (event.payload.result as Record<string, unknown> | undefined)?.initial_message === "boolean");
  const timeline = events.filter(event => event.payload.channel !== "group_webhook").slice(-60);
  const pinned = [latestMessage, keep].filter((event): event is RecoveryTimelineEvent => !!event);
  for (const event of pinned) {
    if (!timeline.includes(event)) timeline.splice(timeline.findIndex(item => !pinned.includes(item)), 1, event);
  }
  return timeline.map(created).map(event => {
    if (event.kind !== "operation") return event;
    const { tool_call_id, status, evidence_id, result } = event.payload;
    const fields = ["status", "delivery_key", "initial_message", "dry_run", "dispatched"];
    return { ...event, payload: { tool_call_id, status, evidence_id,
      ...(event === latestMessage ? { result: Object.fromEntries(fields.map(key => [key, (result as Record<string, unknown>)[key]])) } : {}),
    } };
  });
}

export const planProtocol = {
  allowedOperations: recoveryActionOperations,
  operationScope: "所有 Agent 执行动作需在方案内提供参考 Engine 请求或结构化 operationScope: { operation, target? }。operation 必须取自 allowedOperations，不自行构造动作名；定时任务启用和禁用使用 cron.update，target 填定时任务ID，文件操作的 target 填绝对路径。合法动作名不代表目标支持该操作，实际接口与工具以 tools.engine 和 supportedActionTypes 为准。参数内容可调整，主要动作和对象不可更换。MCP 和用户 Skill 的全部变更交给 Owner，写入 owner_cooperation；无需 Agent 操作时 actions 用空数组。Owner 完成配合后再继续验证和重试。Cron 必须使用声明的接口工具。Shell 仅承载其余获批环境动作，不得绕过接口或变更 MCP／Skill；服务不解析完整 Shell 业务语义。",
  unknownWrite: "未知写入先读取现场，用 reconcile_write 提交 applied / not_applied 和后续读取证据。原调用记录保持不可变；核实后可继续方案，不会自动重放。",
};

export function bootstrapTools(task: ExecutionTask, deps: { bcsSessionLookup?: unknown; logs?: unknown; nasRoots?: readonly string[] },
  { hasSession, canWrite, canReadTrajectory, readOnly }: {
    hasSession: boolean; canWrite: boolean; canReadTrajectory: boolean; readOnly: boolean;
  }) {
  const engine = task.runtimeTarget?.target.activeEngine ?? { OC: "openclaw", CC: "claude_code", TE: "teclaw" }[task.request.target.engine] as "openclaw" | "claude_code" | "teclaw";
  const nativeSession = hasSession && task.request.target.engine !== "TE";
  return {
    logs_search: !!deps.logs, knowledge_read: true, runtime_inspect: true,
    ...(hasSession && deps.bcsSessionLookup && supportsBcsLookup(task) ? { bcs_session: true } : {}),
    session_read: nativeSession, trajectory_read: hasSession && canReadTrajectory,
    nasSessionRead: nativeSession, nasRoots: deps.nasRoots ?? [], ocb_operation: false,
    supportedActionTypes: readOnly ? [] : task.request.target.engine === "TE" ? ["engine_operation"] : ["container_command", "engine_operation"],
    engine: BotEngineOperations.capabilities(engine),
    apply_action: canWrite && task.plan?.approvedAt != null, retry_message: hasSession && canWrite, reconcile_write: canWrite,
  };
}
