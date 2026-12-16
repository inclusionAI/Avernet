import { AgentExecutionService } from "./agent-execution.js";
import { RuntimeTaskError } from "./runtime-error.js";
import type { RecoveryExecutionControl, ExecutionStore, ExecutionTask } from "./execution-contracts.js";

function fail(status: number, message: string): never { throw new RuntimeTaskError(status, "recovery_execution_conflict", message); }

export function verifyRecoveryExecution(task: RecoveryExecutionControl, executionId: string, ticket: string,
  executions: AgentExecutionService, control = false): void {
  if (!control && task.status === "canceled" && !task.execution?.effectRecheck) fail(409, "任务已停止");
  if (!task.execution || task.execution.executionId !== executionId) fail(401, "执行身份已失效");
  try {
    if (control && task.execution.state === "ended") {
      // Permit a valid ended worker to learn it must exit; never renew this execution.
      executions.assertActive({ ...task.execution, state: "running", invalidatedAt: null, leaseExpiresAt: Number.MAX_SAFE_INTEGER }, ticket);
    } else executions.assertActive(task.execution, ticket);
  } catch { fail(401, "执行票据已失效或作用域不匹配"); }
}

export async function heartbeatRecoveryExecution(tasks: Pick<ExecutionStore<ExecutionTask>, "updateExecution">, executions: AgentExecutionService,
  taskId: string, executionId: string, ticket: string, sessionId?: string) {
  const saved = await tasks.updateExecution(taskId, current => {
    verifyRecoveryExecution(current, executionId, ticket, executions, true);
    if ((current.status === "canceled" && !current.execution?.effectRecheck) || current.execution?.state === "ended") return undefined;
    if (sessionId !== undefined && (typeof sessionId !== "string" || !/^[A-Za-z0-9_.:-]{1,255}$/.test(sessionId))) fail(422, "观察会话 ID 无效");
    return executions.heartbeat(current.execution!, sessionId);
  });
  if (!saved) fail(404, "任务不存在");
  if ((saved.status === "canceled" && !saved.execution?.effectRecheck) || saved.execution?.state === "ended") return { state: "ended" };
  return { state: saved.execution!.state, leaseExpiresAt: saved.execution!.leaseExpiresAt };
}
