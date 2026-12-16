import { withBotRuntimeHttpObserver } from '@avernet/clawweb-shared/server/services/bot-runtime';
import type { ExecutionTask } from './execution-contracts.js';
import type { AgentControlPlaneEnvironment } from './task-control-plane.js';
import { logRepairEvent } from './logging.js';

/** Only session recovery opts into request logging; no policy or transport changes. */
export function withRecoveryHttpLogging<T>(task: ExecutionTask & {teamKey?: string;quotaPool?:string}, environment: AgentControlPlaneEnvironment,
  toolCallId: string, run: () => T, scope: 'session-recovery' | 'runtime-repair' = 'session-recovery'): T {
  return withBotRuntimeHttpObserver(({ event, ...fields }) => {
    logRepairEvent(scope, scope.replace('-', '_') + '_http', event, {
      ...fields, environment, targetEnvironment: task.request.target.env, taskId: task.taskId,
      executionId: task.execution?.executionId, toolCallId, botId: task.request.target.bot_id,
      ownerId: task.request.target.entity_id, teamKey: task.teamKey, pool: task.quotaPool,
    });
  }, run);
}
