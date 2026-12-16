import type { RecoveryStoredTask, RecoveryEffectRecheckAck, RecoveryJudgment, RecoveryTaskResult, RecoveryOwnerHandoffContent } from './task-contracts.js';
import type { RecoveryTermination, RecoveryExecutionView, RecoveryRequest } from './contracts.js';

export interface RecoveryAgentExecutor {
  start(task: RecoveryStoredTask): Promise<void>;
  release(task: RecoveryStoredTask): Promise<void>;
  startEffectRecheck?(task: RecoveryStoredTask, requestId: string): Promise<RecoveryEffectRecheckAck>;
  terminate(task: RecoveryStoredTask): Promise<RecoveryTermination>;
  cancelEffectRecheck?(task: RecoveryStoredTask): Promise<void>;
  listExecutions(taskId: string): Promise<RecoveryExecutionView[]>;
  effectResumeJobEnded?(jobId: string): Promise<boolean>;
}
export interface RecoveryTaskNotifier {
  /** Same card instance across request revisions; false means disabled/unconfigured. */
  notifyOwnerRequest?(input: { task: RecoveryStoredTask; updateOnly: boolean }): Promise<boolean>;
  /** Idempotent partial update of an existing card, independent of current notification settings. */
  notifyOwnerRequestExpired?(taskId: string): Promise<boolean>;
  /** False means notification is disabled; do not record a delivery attempt. */
  notify(input: { ownerId: string; botId: string; targetEnvironment: RecoveryRequest["target"]["env"];
    taskId: string; sessionKey: string; repairTicket?: boolean; planDigest?: string; kind: "plan" | "result"; summary: string; handoff?: RecoveryOwnerHandoffContent; effect?: RecoveryJudgment["effect"] }): Promise<boolean>;
}
export interface RecoveryTaskReporter { report(result: RecoveryTaskResult): Promise<void> }
