import { useEffect, useRef, useState } from 'react';
import { callbackCompensationService as service } from '../../api/callback-compensation';
import { callbackCompensationBatchResolved } from '../../models/callbackCompensation';
import {
  callbackCompensationAuthorizationDenied,
  callbackCompensationErrorMessage,
  callbackCompensationErrorCode,
  callbackCompensationErrorStatus,
} from '../../models/callbackCompensationErrors';
import type {
  CallbackCompensationBatch,
  CallbackCompensationBatchItem,
  CallbackCompensationPreview,
  CallbackCompensationScope,
} from '../../models/callbackCompensationTypes';

/** One browser-owned sequential run. No jobs, polling, persistence or mutation replay.
 * The keyed actor/workflow/environment boundary disposes this hook on any scope change. */
export function useCallbackCompensationBatch(
  scope: CallbackCompensationScope,
  executionReady: boolean,
  onDenied: () => void,
) {
  const [batch, setBatch] = useState<CallbackCompensationBatch | null>(null);
  const current = useRef<CallbackCompensationBatch | null>(null);
  const [error, setError] = useState('');
  const running = useRef(false), stopped = useRef(false), alive = useRef(true);
  const ready = useRef(executionReady);
  ready.current = executionReady;
  const controller = useRef<AbortController | null>(null);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      stopped.current = true;
      controller.current?.abort();
    };
  }, []);
  const accept = (value: CallbackCompensationBatch) => {
    current.current = value;
    if (alive.current) setBatch(value);
  };
  const updateItem = (itemId: string, patch: Partial<CallbackCompensationBatchItem>) => {
    const value = current.current!;
    const items = value.items.map((item) => item.itemId === itemId ? { ...item, ...patch } : item);
    const counts: Record<string, number> = {};
    for (const item of items) counts[item.state] = (counts[item.state] ?? 0) + 1;
    accept({ ...value, items, counts });
  };
  const stop = (reason = 'ADMIN_STOP') => {
    stopped.current = true;
    if (!current.current) return;
    for (const item of current.current.items)
      if (item.state === 'queued') updateItem(item.itemId, { state: 'skipped', reason });
    accept({ ...current.current, status: 'stopped' });
    // Deliberately do not abort the current POST: stopping cannot undo an in-flight callback.
  };
  const execute = async (preview: CallbackCompensationPreview, itemIds: string[], reason?: string) => {
    if (running.current || current.current || !alive.current || !ready.current) return;
    running.current = true;
    stopped.current = false;
    setError('');
    const items: CallbackCompensationBatchItem[] = itemIds.map((id) => {
      const item = preview.items.find((candidate) => candidate.itemId === id)!;
      return { itemId: id, flowId: item.flowId, runStatus: item.runStatus, notifyEvent: item.notifyEvent,
        state: 'queued', auditPending: false };
    });
    // batchId is just the preview's display identifier, never a server batch or idempotency key.
    accept({ ...scope, batchId: preview.previewId, status: 'running', items, counts: { queued: items.length } });
    const request = new AbortController();
    controller.current = request;
    const valid = () => alive.current && !request.signal.aborted;
    try {
      for (const item of items) {
        if (!valid() || stopped.current) break;
        if (!ready.current) { stop('EXECUTION_DISABLED'); break; }
        updateItem(item.itemId, { state: 'sending' });
        try {
          const result = await service.execute(scope, {
            configId: preview.receiver.configId, flowId: item.flowId, itemId: item.itemId, reason,
          }, request.signal);
          if (!valid()) return;
          updateItem(item.itemId, result);
          if (result.auditPending) {
            setError('补偿审计未确认落库，请人工核实接收方和现有回调日志；后续项已停止，不会重试。');
            stop('EXECUTION_HALTED');
          }
        } catch (failure) {
          if (!valid()) return;
          if (callbackCompensationAuthorizationDenied(failure)) {
            stopped.current = true;
            onDenied();
            return;
          }
          const status = callbackCompensationErrorStatus(failure);
          const code = callbackCompensationErrorCode(failure);
          const preflightSkip = status === 409 && (code === 'CALLBACK_LOG_EXISTS' || code === 'ITEM_SNAPSHOT_DRIFT');
          const securityRejection = status === 403;
          updateItem(item.itemId, {
            state: preflightSkip ? 'skipped' : securityRejection ? 'failed' : 'unknown',
            reason: preflightSkip ? code : securityRejection ? undefined : 'HTTP_OUTCOME_UNKNOWN',
            auditPending: !preflightSkip && !securityRejection,
          });
          setError(callbackCompensationErrorMessage(failure,
            '本次请求结果未知，可能已发送；请人工核实接收方和现有回调日志，不会重试。'));
          // An ambiguous POST or request-security rejection never causes a replay or more sends.
          stop('EXECUTION_HALTED');
        }
      }
      if (valid()) accept({ ...current.current!, status: stopped.current ? 'stopped' : 'completed' });
    } finally {
      running.current = false;
    }
  };
  const resetResolved = () => {
    if (running.current || !callbackCompensationBatchResolved(current.current) ||
      current.current!.items.some((item) => item.auditPending)) return false;
    current.current = null;
    setBatch(null);
    setError('');
    return true;
  };
  return {
    batch,
    error,
    execute,
    resetResolved,
    canStartNew: callbackCompensationBatchResolved(batch) && !batch!.items.some((item) => item.auditPending) && !running.current,
    canStop: !!batch && !stopped.current && batch.items.some((item) => item.state === 'queued'),
    stop: () => stop(),
  };
}
