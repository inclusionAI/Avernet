import { notifySuccess } from '@/components/ui/notify';
import type { OverviewRun } from '@/domain/taskEscortParity/overviewTypes';
import type { RunActionScope } from '@/domain/taskEscortParity/runActions';
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { runActionsService } from '@/services/taskEscortParity/runActionsService';
import { useErrorNotifyStore } from '@/stores/errorNotifyStore';
import { extractErrorMessage } from '@/utils/requestErrorHandler';
import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { runActionAttempts, type RunActionAttempt } from './runActionAttempts';

export type RunActionKind = 'analyze' | 'rerun' | 'repair' | 'approval' | 'delete';
type AnalysisReceipt = Awaited<ReturnType<typeof runActionsService.analyze>>;
export interface RunActionSelection {
  kind: RunActionKind;
  run: OverviewRun;
  refresh?: () => void | Promise<void>;
}

/** Inline errors replace the protocol's deferred toast, including after a scope has gone stale. */
export function silenceRunActionError(error: unknown) {
  const keys = error as { toastKey?: string; notificationKey?: string } | null;
  for (const key of [keys?.toastKey, keys?.notificationKey])
    if (key) useErrorNotifyStore.getState().cancel(key);
}
function uncertain(error: unknown) {
  const failure = error as { status?: number; dispatched?: boolean; unknownOutcome?: boolean; response?: { status?: number } } | null;
  if (failure?.dispatched === false || failure?.unknownOutcome === false) return false;
  const status = failure?.status ?? failure?.response?.status;
  return status === undefined || status === 408 || status === 409 || status >= 500;
}

/** One coordinator survives row/detail navigation; no mutation is dispatched merely by opening a dialog. */
export function useRunActions(
  context: TaskEscortParityContext,
  onChanged: () => void | Promise<void>,
  onDeleted: (runId: string) => void,
) {
  const token = useMemo(
    () => ({}),
    [context.scopeKey, context.userId, context.workflowId, context.ready, context.query.runId],
  );
  const latest = useRef(token);
  latest.current = token;
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  const callbacks = useRef({ onChanged, onDeleted });
  callbacks.current = { onChanged, onDeleted };
  const [selection, setSelection] = useState<{ token: object; value: RunActionSelection } | null>(null);
  const latestSelection = useRef(selection);
  latestSelection.current = selection;
  // Session-scoped UI guard only; neither a read nor a remount proves non-delivery.
  useSyncExternalStore(runActionAttempts.subscribe, runActionAttempts.snapshot, runActionAttempts.snapshot);
  const ready = context.ready && !!context.userId?.trim() && !!context.workflowId;
  const current = () => mounted.current && latest.current === token && ready;
  const prefix = `${JSON.stringify([context.scopeKey, context.userId, context.workflowId])}|`;
  const runPrefix = (runId: string) => `${prefix}${JSON.stringify(runId)}|`;
  const key = (runId: string, kind: RunActionKind) => `${runPrefix(runId)}${kind}`;
  const active = selection?.token === token && ready ? selection.value : null;
  const attempt = active ? runActionAttempts.get(key(active.run.id, active.kind)) : undefined;
  const pending = active ? runActionAttempts.busy(runPrefix(active.run.id)) : false;
  const open = useCallback((kind: RunActionKind, run: OverviewRun, refresh?: () => void | Promise<void>) => {
    if (!current() || !run.id.trim() || run.workflowId !== context.workflowId) return;
    setSelection({ token, value: { kind, run, refresh } });
  }, [ready, context.workflowId, token]);
  const selected = () => current() && latestSelection.current === selection && !!active;
  const busy = () => !!active && runActionAttempts.busy(runPrefix(active.run.id));
  const close = () => { if (selected() && !busy()) setSelection(null); };
  const update = (id: string, value: RunActionAttempt) => { runActionAttempts.set(id, value); };
  const refresh = async () => {
    if (!selected() || !active) return;
    await callbacks.current.onChanged();
    if (selected()) await active.refresh?.();
  };
  const dispatch = async (input: { botId?: string; botEnv?: string; customPrompt?: string } = {}) => {
    if (!selected() || !active || active.kind === 'approval') return;
    const { run, kind } = active;
    const id = key(run.id, kind);
    if (runActionAttempts.get(id)?.locked || runActionAttempts.busy(runPrefix(run.id))) return;
    const scope: RunActionScope = { userId: context.userId!, workflowId: context.workflowId, runId: run.id };
    // Synchronous latch precedes dispatch, closing the same-tick double-click window.
    update(id, { busy: true });
    const canDispatch = () => {
      if (!selected()) return false;
      // A pending preflight is not an uncertain write. Persist the lock only at the write boundary.
      update(id, { busy: true, locked: true });
      return true;
    };
    let analysis: AnalysisReceipt | undefined;
    let diagnosis: Awaited<ReturnType<typeof runActionsService.diagnose>> | undefined;
    let message: string;
    try {
      if (kind === 'analyze') {
        analysis = await runActionsService.analyze(scope, input, undefined, canDispatch);
        message = '分析请求已受理，等待实际分析结果；未保存或部署任何修复。';
      } else if (kind === 'repair') {
        diagnosis = await runActionsService.diagnose(scope, { customPrompt: input.customPrompt }, undefined, canDispatch);
        message = '修复诊断已受理，等待诊断结果；未保存或部署任何修复。';
      } else if (kind === 'rerun') {
        await runActionsService.rerun(scope, undefined, canDispatch);
        message = '重跑命令已受理，尚未确认新 Run。请刷新运行列表核对。';
      } else {
        await runActionsService.deleteRun(scope, undefined, canDispatch);
        message = '运行记录已删除。';
      }
    } catch (error) {
      silenceRunActionError(error);
      const unknown = uncertain(error);
      const notDispatched = (error as { dispatched?: boolean } | null)?.dispatched === false;
      update(id, {
        busy: false,
        locked: unknown,
        error: extractErrorMessage(error, '运行操作失败，请核对当前状态。'),
        message: unknown ? '请求结果未确认，可能已执行；不会自动重发。请核对运行和服务端记录。'
          : notDispatched ? '操作尚未发送（预检失败或范围已失效）；不会自动重试。请核对后显式重试。'
            : '操作已被明确拒绝；不会自动重试。请核对后显式重试。',
      });
      return;
    }
    update(id, { busy: false, locked: true, message, analysis, diagnosis });
    if (!selected()) return;
    notifySuccess(message);
    try {
      await refresh();
    } catch (error) {
      silenceRunActionError(error);
      update(id, { busy: false, locked: true, analysis, diagnosis, message: `${message} 已提交，但刷新失败，请手动刷新核对。` });
    } finally {
      // A failed refresh cannot undo a verified deletion or leave its stale detail open.
      if (current() && kind === 'delete') {
        setSelection(null);
        callbacks.current.onDeleted(run.id);
      }
    }
  };
  return { selection: active, attempt, pending, open, close, dispatch, refresh };
}
export type RunActionsState = ReturnType<typeof useRunActions>;
