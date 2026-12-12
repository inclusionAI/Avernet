import type { RunActionCapabilities, RunActionPolicyPorts, RunActionPrincipal, RunActionRun } from '../contracts/run-actions.js';
import { RECOVERY_SAFE_ID } from './run-recovery-provenance.js';

export class RunActionError extends Error {
  constructor(readonly status: number, readonly code: string) { super(code); }
}

/** Exact owner-qualified Run scope precedes every action, including duplicates. */
export function createRunActionPolicy(ports: RunActionPolicyPorts) {
  async function authorize(flowId: string, actor: RunActionPrincipal): Promise<RunActionRun> {
    if (!RECOVERY_SAFE_ID.test(flowId)) throw new RunActionError(400, 'INVALID_RUN_ID');
    const run = await ports.readRun(flowId);
    if (!run || run.flow_id !== flowId) throw new RunActionError(404, 'RUN_NOT_FOUND');
    if (actor.isAdmin !== true) {
      const scope = await ports.permissions.resolveRunViewScope(run.workflow_id, actor.actorId);
      const pair = /^([^:\s]+):([^:\s]+)$/.exec(run.origin_bot_id ?? '');
      if (scope !== 'all' && !(scope !== 'deny' && pair && scope.bots.some(bot =>
        bot.botId === pair[1] && (bot.ownerId === '*' || bot.ownerId === pair[2])))) {
        throw new RunActionError(404, 'RUN_NOT_FOUND');
      }
    }
    return run;
  }
  async function canHeal(run: RunActionRun, actor: RunActionPrincipal) {
    return ports.diagnosisAvailable && (actor.isAdmin === true
      || await ports.permissions.hasEditPermission(run.workflow_id, actor.actorId));
  }
  async function canExecute(run: RunActionRun, actor: RunActionPrincipal) {
    const pair = /^([^:\s*]+):([^:\s*]+)$/.exec(run.origin_bot_id ?? '');
    return actor.isAdmin === true || !!pair && pair[2] === actor.actorId
      && await ports.permissions.hasExecutePermission(run.workflow_id, actor.actorId, pair[1]);
  }
  async function capabilities(run: RunActionRun, actor: RunActionPrincipal): Promise<RunActionCapabilities> {
    const canAnalyze = await ports.canAnalyze(run, actor);
    const canAutoHeal = ['failed', 'blocked', 'waiting'].includes(run.status) && await canHeal(run, actor);
    const execute = await canExecute(run, actor);
    const recovery = execute && ports.recoveryCapabilities ? await ports.recoveryCapabilities(run, actor)
      : { canRetry: false, canRerun: false, retryProtocol: null, reason: 'RECOVERY_UNAVAILABLE_OR_FORBIDDEN' };
    const reasons: Record<string, string> = {};
    if (!canAnalyze) reasons.analyze = 'NO_ELIGIBLE_ANALYSIS_BOT';
    if (!canAutoHeal) reasons.autoHeal = !ports.diagnosisAvailable ? 'DIAGNOSIS_UNAVAILABLE'
      : !['failed', 'blocked', 'waiting'].includes(run.status) ? 'RUN_NOT_DIAGNOSABLE' : 'WORKFLOW_EDIT_REQUIRED';
    if (!recovery.canRetry) reasons.retry = recovery.reason ?? 'RETRY_NOT_READY';
    if (!recovery.canRerun) reasons.rerun = recovery.reason ?? 'RERUN_NOT_READY';
    if (actor.isAdmin !== true) reasons.delete = 'ADMIN_REQUIRED';
    // The legacy auto-heal/run delivery has no metadata readiness contract. Use verified rerun instead.
    reasons.autoHealRun = 'USE_VERIFIED_RERUN';
    return { flowId: run.flow_id, workflowId: run.workflow_id, canView: true, canAnalyze, canAutoHeal,
      canAutoHealRun: false, canDelete: actor.isAdmin === true, canRetry: recovery.canRetry, canRerun: recovery.canRerun,
      retryProtocol: recovery.retryProtocol, approvalPolicy: 'assigned-only', reasons };
  }
  return { authorize, canHeal, canExecute, capabilities, canAnalyze: ports.canAnalyze };
}
