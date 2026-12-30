import type { EditorSpec } from '@/domain/taskEscortParity/editorTypes';
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { workflowAuthoringSignature } from '@/domain/taskEscortParity/workflowAuthoring';
import {
  WorkflowAuthoringBaselineDriftError,
  WorkflowAuthoringOutcomeError,
  type WorkflowAuthoringBaseline,
  type WorkflowAuthoringBaselineRecovery,
} from '@/domain/taskEscortParity/workflowAuthoringTypes';
import { workflowAuthoringService } from '@/services/taskEscortParity/workflowAuthoringService';
import { useCallback, useEffect, useRef, useState } from 'react';

type BaselineState =
  | { kind: 'idle' | 'loading' }
  | { kind: 'ready'; baseline: WorkflowAuthoringBaseline; recovered: boolean }
  | { kind: 'drift' | 'recovering'; review: WorkflowAuthoringBaselineRecovery }
  | { kind: 'error' | 'recovery-error' | 'uncertain'; error: string };

const staleDraft = '保存基线已变化：数据库草稿与本会话最后确认的规格不同，不能在当前会话恢复保存基线。当前编辑已保留。';
const uncertainRecovery = '无法确认保存基线是否已恢复，数据库或 Git 可能已变更。请勿重试。';
const RECOVERY_TIMEOUT_MS = 45_000;

function matchesOriginal(spec: EditorSpec, signature: string) {
  try {
    return workflowAuthoringSignature(spec) === signature;
  } catch {
    // Some legacy specs are displayable but do not qualify for authoring.
    return false;
  }
}

/** The CAS baseline must match the stored draft that initialized this editor session. */
export function useEditorAuthoringBaseline(context: TaskEscortParityContext, original: EditorSpec, canEdit: boolean) {
  const { scopeKey, userId, workflowId } = context;
  const [state, setState] = useState<BaselineState>({ kind: canEdit ? 'loading' : 'idle' });
  const [revision, setRevision] = useState(0);
  // WorkflowEditorPage remounts the entire session on scope, identity or workflow changes.
  const verifiedDraft = useRef(original);
  const active = useRef<AbortController | null>(null);
  const isActive = (pending: AbortController) => active.current === pending && !pending.signal.aborted;
  const finish = (pending: AbortController) => {
    if (active.current === pending) active.current = null;
  };
  const acceptDrift = useCallback((review: WorkflowAuthoringBaselineRecovery) => {
    if (review.workflowId === workflowId && matchesOriginal(verifiedDraft.current, review.draftSignature))
      setState({ kind: 'drift', review });
    else setState({ kind: 'error', error: staleDraft });
  }, [workflowId]);

  useEffect(() => {
    if (!canEdit || !userId) {
      setState({ kind: 'idle' });
      return;
    }
    const pending = new AbortController();
    active.current = pending;
    setState({ kind: 'loading' });
    void workflowAuthoringService
      .readBaseline(workflowId, { user_id: userId }, pending.signal)
      .then((baseline) => {
        if (!isActive(pending)) return;
        if (!matchesOriginal(verifiedDraft.current, workflowAuthoringSignature(baseline.spec))) {
          setState({ kind: 'error', error: staleDraft });
          return;
        }
        setState({ kind: 'ready', baseline, recovered: false });
      })
      .catch((cause: unknown) => {
        if (!isActive(pending)) return;
        if (cause instanceof WorkflowAuthoringBaselineDriftError) {
          acceptDrift(cause.review);
        } else {
          setState({ kind: 'error', error: cause instanceof Error ? cause.message : '无法读取工作流保存基线' });
        }
      })
      .finally(() => finish(pending));
    return () => {
      active.current?.abort();
      active.current = null;
    };
  }, [scopeKey, userId, workflowId, canEdit, revision, acceptDrift]);

  async function recover(review: WorkflowAuthoringBaselineRecovery) {
    if (!canEdit || !userId || active.current || state.kind !== 'drift' || state.review !== review) return;
    if (review.workflowId !== workflowId || !matchesOriginal(verifiedDraft.current, review.draftSignature)) {
      setState({ kind: 'error', error: staleDraft });
      return;
    }
    const pending = new AbortController();
    active.current = pending;
    setState({ kind: 'recovering', review });
    const deadline = setTimeout(() => {
      if (!isActive(pending)) return;
      pending.abort();
      finish(pending);
      // Stop blocking the editor, but do not infer that an issued write rolled back.
      setState({ kind: 'uncertain', error: `恢复保存基线超时。${uncertainRecovery}` });
    }, RECOVERY_TIMEOUT_MS);
    pending.signal.addEventListener('abort', () => clearTimeout(deadline), { once: true });
    try {
      const baseline = await workflowAuthoringService.recoverBaseline(review, { user_id: userId }, pending.signal);
      if (isActive(pending)) setState({ kind: 'ready', baseline, recovered: true });
    } catch (cause) {
      if (!isActive(pending)) return;
      if (cause instanceof WorkflowAuthoringOutcomeError) {
        setState({ kind: 'uncertain', error: uncertainRecovery });
      } else {
        setState({
          kind: 'recovery-error',
          error: cause instanceof Error ? `未能恢复保存基线：${cause.message}` : '未能恢复保存基线。',
        });
      }
    } finally {
      clearTimeout(deadline);
      finish(pending);
    }
  }

  const canRetry = canEdit && (state.kind === 'error' || state.kind === 'recovery-error');
  return {
    baseline: canEdit && state.kind === 'ready' ? state.baseline : null,
    setBaseline: (baseline: WorkflowAuthoringBaseline) => {
      verifiedDraft.current = baseline.spec;
      setState({ kind: 'ready', baseline, recovered: false });
    },
    loading: canEdit && state.kind === 'loading',
    error: canEdit && 'error' in state ? state.error : null,
    review: canEdit && 'review' in state ? state.review : null,
    recovering: canEdit && state.kind === 'recovering',
    recovered: canEdit && state.kind === 'ready' && state.recovered,
    canRetry,
    retry: () => {
      if (!canRetry || active.current) return;
      setState({ kind: 'loading' });
      setRevision((value) => value + 1);
    },
    acceptDrift,
    recover,
  };
}
