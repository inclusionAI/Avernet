import type { RunActionScope } from '@/domain/taskEscortParity/runActions';
import { runActionsService } from '@/services/taskEscortParity/runActionsService';
import { extractErrorMessage } from '@/utils/requestErrorHandler';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { silenceRunActionError } from './useRunActions';

type Diagnosis = Awaited<ReturnType<typeof runActionsService.diagnosis>>;
export function useRunActionDiagnosis(scope: RunActionScope, diagnosisId?: string) {
  const [revision, setRevision] = useState(0);
  const refresh = useCallback(() => setRevision((value) => value + 1), []);
  const token = useMemo(() => ({}), [scope.userId, scope.workflowId, scope.runId, diagnosisId, revision]);
  const [state, setState] = useState<{ token: object; data: Diagnosis | null; loading: boolean; error: string | null }>();
  useEffect(() => {
    if (!diagnosisId) return;
    const controller = new AbortController();
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    setState({ token, data: null, loading: true, error: null });
    const poll = async () => {
      try {
        const data = await runActionsService.diagnosis(scope, diagnosisId, controller.signal);
        if (!active) return;
        setState({ token, data, loading: false, error: null });
        if (data.status === 'pending' || data.status === 'running') timer = setTimeout(() => void poll(), 3000);
      } catch (error) {
        silenceRunActionError(error);
        if (active) setState({ token, data: null, loading: false, error: extractErrorMessage(error, '诊断状态读取失败；可重试读取，不会重新发起诊断。') });
      }
    };
    void poll();
    return () => { active = false; controller.abort(); if (timer) clearTimeout(timer); };
  }, [token, diagnosisId]);
  return state?.token === token && diagnosisId ? { ...state, refresh } : { data: null, loading: !!diagnosisId, error: null, refresh };
}
