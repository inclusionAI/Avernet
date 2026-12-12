import type { RunActionScope } from '@/domain/taskEscortParity/runActions';
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { runActionsService } from '@/services/taskEscortParity/runActionsService';
import { useCallback, useMemo, useState } from 'react';
import { silenceRunActionError } from './useRunActions';
import { useTaskEscortRead } from './useTaskEscortRead';

/** Reads are cancelled on dialog/scope changes; the service revalidates capabilities before every write. */
export function useRunActionResources(context: TaskEscortParityContext, runId: string, kind: string) {
  const scope: RunActionScope = useMemo(() => ({ userId: context.userId!, workflowId: context.workflowId, runId }), [context.userId, context.workflowId, runId]);
  const pageScope = useMemo(() => ({}), [context.scopeKey, context.userId, context.workflowId, runId, kind]);
  const [page, setPage] = useState<{ scope: object; cursor?: string }>();
  const cursor = page?.scope === pageScope ? page.cursor : undefined;
  const setCursor = (next: string | undefined) => setPage({ scope: pageScope, cursor: next });
  const capabilityRead = useCallback(async (signal: AbortSignal) => {
    try { return await runActionsService.capabilities(scope, signal); }
    catch (error) { silenceRunActionError(error); throw error; }
  }, [scope]);
  const capabilities = useTaskEscortRead(context, `run-action:capabilities:${runId}`, capabilityRead);
  const canView = capabilities.data?.canView === true;
  const botsRead = useCallback(async (signal: AbortSignal) => {
    try { return await runActionsService.eligibleBots(scope, signal); }
    catch (error) { silenceRunActionError(error); throw error; }
  }, [scope]);
  const bots = useTaskEscortRead({ ...context, ready: context.ready && canView && capabilities.data?.canAnalyze === true && kind === 'analyze' }, `run-action:bots:${runId}`, botsRead);
  const approvalsRead = useCallback(async (signal: AbortSignal) => {
    try { return await runActionsService.approvals(scope, signal, cursor); }
    catch (error) { silenceRunActionError(error); throw error; }
  }, [scope, cursor]);
  const approvals = useTaskEscortRead({ ...context, ready: context.ready && canView && kind === 'approval' }, `run-action:approvals:${runId}`, approvalsRead);
  return { scope, capabilities, bots, approvals, cursor, setCursor };
}
