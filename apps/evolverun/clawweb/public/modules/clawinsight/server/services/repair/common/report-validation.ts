import { BotEngineOperations } from "@avernet/clawweb-shared/server/services/bot-runtime";
import type { ExecutionTask, RecoveryPlan, RecoveryOwnerHandoffContent } from "./execution-contracts.js";
import { RuntimeTaskError as SessionRecoveryError } from "./runtime-error.js";
import { outputLimitOperation } from "./agent-tools/teclaw-model.js";
import { validateRecoveryAction } from "../common/action-scope.js";
import { containsSecret, redactPersistableText } from "@avernet/clawweb-shared/server/services/redaction";
function invalid(message: string): never {
  throw new SessionRecoveryError(422, "invalid_recovery_result", message);
}
import type { AgentToolCall } from "../../../repositories/repair/agent-tool-call-repository.js";
import { cronJobId } from "../common/session-identity.js";
function object(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) invalid("需要 JSON 对象");
  return value as Record<string, unknown>;
}
function text(value: unknown, field: string, max: number): string {
  if (typeof value !== "string" || !value.trim() || Array.from(value).length > max || value.includes("\0"))
    invalid(`${field} 无效`);
  if (containsSecret(value)) invalid(`${field} 不得包含凭据`);
  return value;
}
export function parseOwnerHandoffContent(raw: unknown): RecoveryOwnerHandoffContent {
  const value = object(raw);
  if (Object.keys(value).some((key) => !["summary", "instructions", "reason"].includes(key)))
    invalid("Owner 交接说明只能包含 summary、instructions 和 reason");
  if (value.reason !== undefined && value.reason !== "owner_material_needed") invalid("未知的 Owner 转交原因");
  const summary = text(value.summary, "handoff.summary", 1024).trim();
  const instructions = text(value.instructions, "handoff.instructions", 1024).trim();
  if ([summary, instructions].some((item) => Buffer.byteLength(item) > 1024))
    invalid("Owner 交接说明的每项文本最多 1024 字节；简洁保留问题、完整处理事项和入口，调查经过留在原 summary 中");
  return { summary, instructions, ...(value.reason === "owner_material_needed" ? { reason: value.reason } : {}) };
}
export async function validateCronWaitEvidence(
  task: ExecutionTask,
  findCall: (id: string) => Promise<AgentToolCall | null>,
): Promise<void> {
  const cronId = task.request.target.engine === "OC" ? cronJobId(task.request.session_key) : undefined;
  const faultAt = task.request.fault_at_ms;
  if (!cronId || typeof faultAt !== "number" || !Number.isSafeInteger(faultAt) || faultAt <= 0) return;
  const path = `/api/cron/${cronId}`;
  const reads = task.timeline.filter((event) => {
    const request = event.payload.request as { operation?: string; request?: { method?: string; path?: string } } | undefined;
    return (
      event.kind === "operation" &&
      event.payload.tool_name === "runtime_inspect" &&
      event.payload.status === "succeeded" &&
      request?.operation === "engine_read" &&
      request.request?.method === "GET" &&
      ["/api/cron/running", path].includes(request.request.path ?? "")
    );
  });
  const latest = reads.at(-1);
  const id = latest?.payload.raw_tool_call_id ?? latest?.payload.tool_call_id;
  if (typeof id !== "string") return;
  const call = await findCall(id);
  if (
    !call ||
    call.taskId !== task.taskId ||
    call.toolName !== "runtime_inspect" ||
    call.isWrite ||
    call.status !== "succeeded"
  )
    return;
  const result = call.result as {
    body?: {
      data?: { running?: Array<{ id?: string; running_at_ms?: number }>; id?: string; state?: { running_at_ms?: number } };
    };
  } | null;
  const data = result?.body?.data;
  const request = call.request as { request?: { path?: string } };
  const startedAt =
    request.request?.path === "/api/cron/running"
      ? Array.isArray(data?.running)
        ? data.running.find((job) => job?.id === cronId)?.running_at_ms
        : undefined
      : data?.id === cronId
        ? data.state?.running_at_ms
        : undefined;
  if (typeof startedAt === "number" && Number.isSafeInteger(startedAt) && startedAt > faultAt) {
    throw new SessionRecoveryError(
      422,
      "cron_run_mismatch",
      "运行中的 Cron 启动时间晚于原故障，属于后续轮次，不能据此 wait_cron。核实原故障轮次的实际输出及剩余步骤；原会话仍不可续接时按真实限制收口，不绕过发送并发或会话定位校验。",
    );
  }
}
/** Evidence references are opaque IDs, not abbreviations or model-generated aliases. */
export function validateRecoveryEvidenceReferences(state: Pick<ExecutionTask, "evidence">, ids: string[]): void {
  const saved = new Set(state.evidence.map((item) => item.evidence_id));
  const missing = ids.filter((id) => !saved.has(id));
  if (missing.length)
    invalid(
      `证据 ID 未留存：${redactPersistableText(JSON.stringify(missing.slice(0, 5)), 1000)}。请原样使用工具返回的完整 evidenceId，不要省略或改写 UUID；只纠正引用，保留已核实的业务判断。`,
    );
}
export function validatePlan(plan: RecoveryPlan, deviceUuid: string | undefined) {
  if (
    !plan ||
    typeof plan !== "object" ||
    [plan.summary, plan.basis, plan.scope, plan.verification].some(
      (value) => typeof value !== "string" || value.length > 8000,
    ) ||
    !Array.isArray(plan.actions) ||
    plan.actions.length > 50 ||
    !Array.isArray(plan.owner_cooperation) ||
    plan.owner_cooperation.length > 20 ||
    plan.owner_cooperation.some(
      (item) =>
        !item ||
        typeof item.request !== "string" ||
        !item.request.trim() ||
        typeof item.basis !== "string" ||
        !item.basis.trim(),
    )
  )
    invalid("方案格式无效");
  for (const action of plan.actions) {
    if (
      !action ||
      typeof action.actionId !== "string" ||
      !/^[A-Za-z0-9_-]{1,128}$/.test(action.actionId) ||
      [action.summary, action.risk, action.verification].some(
        (value) => typeof value !== "string" || !value.trim() || value.length > 8000,
      ) ||
      (action.type !== undefined && !["container_command", "engine_operation", "ocb_operation"].includes(action.type)) ||
      (action.command !== undefined &&
        (typeof action.command !== "string" ||
          !action.command.trim() ||
          action.command.length > 16384 ||
          action.command.includes("\0"))) ||
      (action.engineOperation !== undefined &&
        (!action.engineOperation ||
          typeof action.engineOperation.path !== "string" ||
          !["GET", "POST", "PUT", "PATCH", "DELETE"].includes(action.engineOperation.method))) ||
      (action.operation !== undefined && (!action.operation || typeof action.operation.type !== "string")) ||
      [action.command, action.engineOperation, action.operation].filter((value) => value !== undefined).length > 1
    )
      invalid("方案操作格式无效");
    validateRecoveryAction(action, deviceUuid);
  }
  if (!plan.summary.trim() || !plan.basis.trim() || !plan.scope.trim() || !plan.verification.trim())
    invalid("方案必须说明依据、范围与验证方法");
  if (containsSecret(JSON.stringify(plan))) invalid("方案不得包含凭据");
  const ids = plan.actions.map((action) => action.actionId);
  if (new Set(ids).size !== ids.length) invalid("方案 actionId 必须唯一");
}
export function validatePlanTransport(task: ExecutionTask, plan: RecoveryPlan) {
  function fail(status: number, message: string): never {
    throw new SessionRecoveryError(status, "invalid_plan", message);
  }
  if (Array.isArray(plan?.actions))
    for (const action of plan.actions) {
      if (!action || typeof action !== "object") fail(422, "方案操作格式无效");
      if (action.operationScope?.operation === outputLimitOperation && (task.request.target.engine !== "TE" || !("tc_fault_label" in task.request) || task.simulation || task.execution?.effectRecheck))
        fail(422, "仅 TE 方案支持调整模型输出上限");
      if (task.request.target.engine === "TE" && (action.type === "container_command" || action.command !== undefined))
        fail(422, "TE 不提供 Shell，需使用声明接口或在方案中说明 Owner 配合事项");
      if (task.request.target.engine === "TE" && !action.engineOperation && !action.operationScope)
        fail(422, "TE 方案动作必须声明 operationScope 或参考 Engine 请求");
      if (action.engineOperation)
        BotEngineOperations.validate(
          task.runtimeTarget?.target.activeEngine ??
            ({ OC: "openclaw", CC: "claude_code", TE: "teclaw" }[task.request.target.engine] as
              | "openclaw"
              | "claude_code"
              | "teclaw"),
          action.engineOperation,
          true,
        );
    }
}
