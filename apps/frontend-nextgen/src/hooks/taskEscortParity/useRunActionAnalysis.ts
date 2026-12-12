import type { RunActionScope } from '@/domain/taskEscortParity/runActions';
import { runActionsService } from '@/services/taskEscortParity/runActionsService';
import { extractErrorMessage } from '@/utils/requestErrorHandler';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { silenceRunActionError } from './useRunActions';

type Result = Awaited<ReturnType<typeof runActionsService.analysisResult>>['analysis'];
type Progress = Awaited<ReturnType<typeof runActionsService.analysisProgress>>;
const running = new Set(['created', 'dispatching', 'analyzing', 'dispatched', 'pending', 'queued', 'running']);
export function useRunActionAnalysis(scope: RunActionScope, enabled: boolean, analysisId?: string, receiptStatus?: string, taskId?: string, stepId?: string) {
  const [revision, setRevision] = useState(0);
  const refresh = useCallback(() => setRevision((value) => value + 1), []);
  const token = useMemo(() => ({}), [scope.userId, scope.workflowId, scope.runId, enabled, analysisId, receiptStatus, taskId, stepId, revision]);
  const [state, setState] = useState<{ token: object; loading: boolean; analysis: Result; progress: Progress | null; error: string | null }>();
  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    setState({ token, loading: true, analysis: null, progress: null, error: null });
    const poll = async () => {
      try {
        const [result, progress] = await Promise.all([
          runActionsService.analysisResult(scope, analysisId, controller.signal),
          runActionsService.analysisProgress(scope, controller.signal),
        ]);
        if (!active) return;
        // An older completed analysis cannot settle a newly accepted task/step-only receipt.
        const progressMatches = analysisId ? progress.analysisId === analysisId : taskId && stepId ? progress.taskId === taskId && progress.stepId === stepId : true;
        const matchingProgress = progressMatches ? progress : null;
        const resultId = analysisId ?? (taskId && stepId ? matchingProgress?.analysisId : undefined);
        const analysis = resultId ? result.analysis?.analysisId === resultId ? result.analysis : null : taskId || stepId ? null : result.analysis;
        setState({ token, loading: false, analysis, progress: matchingProgress, error: null });
        const status = analysis?.status ?? matchingProgress?.status ?? receiptStatus;
        const awaitingResult = !analysis && !!(analysisId || taskId && stepId) && status !== 'failed' && status !== 'cancelled' && status !== 'canceled';
        if ((status && running.has(status)) || awaitingResult) timer = setTimeout(() => void poll(), 3000);
      } catch (error) {
        silenceRunActionError(error);
        if (active) setState((previous) => ({ token, loading: false, analysis: previous?.token === token ? previous.analysis : null, progress: previous?.token === token ? previous.progress : null, error: extractErrorMessage(error, '分析状态读取失败，请重试读取；不会重新发送分析。') }));
      }
    };
    void poll();
    return () => { active = false; controller.abort(); if (timer) clearTimeout(timer); };
  }, [token, enabled]);
  return state?.token === token && enabled ? { ...state, refresh } : { loading: enabled, analysis: null, progress: null, error: null, refresh };
}
