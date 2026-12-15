import type { BotTargetResolver } from "@avernet/clawweb-shared/server/services/bot-runtime";
import { containsSecret } from "@avernet/clawweb-shared/server/services/redaction";
import type { IDatabase } from "@avernet/clawweb-shared/server/db";
import type { AgentControlPlaneEnvironment } from "../common/task-control-plane.js";
import type { RecoveryActor, SessionRecoveryTaskApi } from "../session-recovery/contracts.js";
import { SessionRecoveryError } from "../session-recovery/errors.js";
import { recoveryTargetFingerprint } from "../session-recovery/runtime-target.js";
import { appendOwnerReconciliation } from "../../../repositories/repair/owner-reconciliation.js";

/** Owner attestation only. Never resume an execution or dispatch an operation. */
export function stoppedWriteReconciler(db: IDatabase, plane: AgentControlPlaneEnvironment,
  targets: BotTargetResolver, tasks: Pick<SessionRecoveryTaskApi, "detail">) {
  return async (taskId: string, actor: RecoveryActor, input: unknown) => {
    const { sourceToolCallId, evidenceToolCallId, outcome, summary } = (input ?? {}) as Record<string, unknown>;
    if (typeof sourceToolCallId !== "string" || !/^tc-[a-f0-9-]{36}$/.test(sourceToolCallId)
      || typeof evidenceToolCallId !== "string" || !/^tc-[a-f0-9-]{36}$/.test(evidenceToolCallId)
      || (outcome !== "applied" && outcome !== "not_applied")
      || typeof summary !== "string" || !summary.trim() || summary.length > 1000 || containsSecret(summary)) {
      throw new SessionRecoveryError(422, "invalid_reconciliation", "请指定原写入、后续现场读取回执、确定结果与核实依据");
    }
    const task = await tasks.detail(taskId, actor);
    const target = task.request.target;
    if (actor.userId !== target.entity_id) throw new SessionRecoveryError(403, "owner_required", "仅原 Bot Owner 可核实");
    if (task.simulation || task.controlPlaneEnvironment !== plane || !task.runtimeTarget
      || !["canceled", "failed", "completed"].includes(task.status)
      || (task.status === "canceled" && task.termination?.status !== "remote_stopped")) {
      throw new SessionRecoveryError(409, "write_not_stopped", "仅可核实当前控制面已停止执行的真实任务");
    }
    const live = await targets.resolve({ ownerId: target.entity_id, botId: target.bot_id, environment: target.env,
      ...(target.runtime_identity ? { runtimeIdentity: target.runtime_identity } : {}) });
    const fingerprint = recoveryTargetFingerprint(live);
    if (live.ownerId !== actor.userId || fingerprint !== task.runtimeTarget.fingerprint)
      throw new SessionRecoveryError(409, "target_changed", "原运行实例已变化");
    return appendOwnerReconciliation(db, { taskId, plane, fingerprint, ownerId: actor.userId, botId: target.bot_id,
      sourceToolCallId, evidenceToolCallId, outcome, summary: summary.trim() });
  };
}
