import { isRecoveryRelease } from "../../monitoring/bot-config-contracts.js";
import { outputOperation } from "../common/teclaw-output-limit.js";
import type { RecoveryPlan, RecoveryTaskState, RecoveryStoredTask } from "./task-contracts.js";

// Use the exact Bot release frozen at task creation, including on resume after approval.
export function allowOutputChange(task: RecoveryTaskState & Pick<RecoveryStoredTask, "recoveryRelease">) {
  return task.controlPlaneEnvironment === "pre" && isRecoveryRelease(task.recoveryRelease)
    && task.request.target.engine === "TE" && task.runtimeTarget?.target.activeEngine === "teclaw"
    && !task.simulation && !task.execution?.effectRecheck && task.level !== "debug";
}

export function outputPlan(plan: RecoveryPlan) {
  return plan.actions.some(action => action.operationScope?.operation === outputOperation);
}
