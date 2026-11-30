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
  CallbackCompensationExecutionProgress,
  CallbackCompensationPreview,
  CallbackCompensationRange,
  CallbackCompensationScope,
} from '../../models/callbackCompensationTypes';

/** One explicitly authorized browser-owned sequence. No persisted jobs or mutation replay.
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
  const progress = (patch: Partial<CallbackCompensationExecutionProgress>) => {
    const value = current.current!;
    accept({ ...value, execution: { ...value.execution!, ...patch } });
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
    accept({ ...current.current, status: 'stopped',
      execution: { ...current.current.execution!, phase: 'stopped' } });
    // Do not abort the current POST: stopping cannot undo an in-flight callback.
  };
  const execute = async (
    preview: CallbackCompensationPreview,
    itemIds: string[],
    reason?: string,
    range?: CallbackCompensationRange,
    // Independent of page/range batching; derived only from the frozen preview selection.
    resend = false,
  ) => {
    if (running.current || current.current || !alive.current || !ready.current) return;
    running.current = true;
    stopped.current = false;
    setError('');
    // Freeze the confirmed original range; a manually paged preview must not drop earlier pages.
    const input = range ? { ...range, ...(range.flowIds ? { flowIds: [...range.flowIds] } : {}) } : undefined;
    if (input) delete input.cursor;
    accept({ ...scope, batchId: preview.previewId, status: 'running', items: [], counts: {}, execution: {
      mode: input ? 'range' : 'page', phase: input ? 'previewing' : 'sending', batchNumber: 0,
      batchTotal: 0, batchProcessed: 0, scanned: 0, discovered: 0, scanComplete: false,
    } });
    const request = new AbortController();
    controller.current = request;
    const valid = () => alive.current && !request.signal.aborted;
    const canContinue = () => {
      if (!valid() || stopped.current) return false;
      if (!ready.current) { stop('EXECUTION_DISABLED'); return false; }
      return true;
    };
    const seenFlows = new Set<string>(), cursors = new Set<string>();
    let reading = false;
    try {
      let page = preview;
      if (input) {
        reading = true;
        page = await service.preview(scope, input, request.signal);
        reading = false;
      }
      while (canContinue()) {
        if (page.workflowId !== scope.workflowId || page.environment !== scope.environment ||
          page.receiver.configId !== preview.receiver.configId ||
          page.receiver.targetOrigin !== preview.receiver.targetOrigin ||
          !Number.isFinite(Date.parse(page.expiresAt)) || Date.parse(page.expiresAt) <= Date.now())
          throw new Error('预览已变化或过期，请重新预览并确认；后续发送已停止。');
        const selection = input ? page.items.filter(item => item.status === 'eligible') :
          itemIds.map(id => page.items.find(item => item.itemId === id)!).filter(Boolean);
        const items: CallbackCompensationBatchItem[] = [];
        for (const item of selection) {
          if (item.status !== 'eligible' || seenFlows.has(item.flowId)) continue;
          seenFlows.add(item.flowId);
          items.push({ itemId: item.itemId, flowId: item.flowId, runStatus: item.runStatus,
            notifyEvent: item.notifyEvent, state: 'queued', auditPending: false });
        }
        const value = current.current!;
        accept({ ...value, items: [...value.items, ...items],
          counts: { ...value.counts, queued: (value.counts.queued ?? 0) + items.length },
          execution: { ...value.execution!, phase: 'sending', batchNumber: value.execution!.batchNumber + 1,
            batchTotal: items.length, batchProcessed: 0, scanned: value.execution!.scanned + page.items.length,
            discovered: value.execution!.discovered + items.length, scanComplete: !input || !page.nextCursor } });
        for (const item of items) {
          if (!canContinue()) break;
          if (Date.parse(page.expiresAt) <= Date.now()) {
            setError('预览已过期，请重新预览；后续发送已停止。'); stop('PREVIEW_EXPIRED'); break;
          }
          updateItem(item.itemId, { state: 'sending' });
          try {
            const result = await service.execute(scope, {
              configId: page.receiver.configId, flowId: item.flowId, itemId: item.itemId, reason,
              ...(resend ? { resend: true } : {}),
            }, request.signal);
            if (!valid()) return;
            updateItem(item.itemId, result);
            progress({ batchProcessed: current.current!.execution!.batchProcessed + 1 });
            if (result.auditPending || result.state === 'unknown' || result.state === 'failed') {
              setError(result.auditPending
                ? '补偿审计未确认落库，请核实接收方和现有回调日志；后续项已停止，不会重试。'
                : '本次发送结果未确认，请核实接收方和现有回调日志；后续项已停止，不会重试。');
              stop('EXECUTION_HALTED');
            }
          } catch (failure) {
            if (!valid()) return;
            if (callbackCompensationAuthorizationDenied(failure)) {
              stopped.current = true; onDenied(); return;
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
            progress({ batchProcessed: current.current!.execution!.batchProcessed + 1 });
            setError(callbackCompensationErrorMessage(failure,
              '本次请求结果未知，可能已发送；请核实接收方和现有回调日志，不会重试。'));
            stop('EXECUTION_HALTED');
          }
        }
        if (!canContinue()) break;
        if (!input || !page.nextCursor) break;
        if (cursors.has(page.nextCursor)) throw new Error('分页游标未推进，已停止后续发送；请重新预览。');
        cursors.add(page.nextCursor);
        progress({ phase: 'previewing' });
        reading = true;
        page = await service.preview(scope, { ...input, cursor: page.nextCursor }, request.signal);
        reading = false;
      }
      if (valid()) {
        accept({ ...current.current!, status: stopped.current ? 'stopped' : 'completed',
          execution: { ...current.current!.execution!, phase: stopped.current ? 'stopped' : 'completed' } });
      }
    } catch (failure) {
      if (!valid()) return;
      if (callbackCompensationAuthorizationDenied(failure)) { stopped.current = true; onDenied(); return; }
      setError(callbackCompensationErrorMessage(failure, reading
        ? '下一批预览失败，后续发送已停止；尚未发送下一批，不会自动重试。'
        : '补偿范围处理已停止，请重新预览后确认。'));
      stop('EXECUTION_HALTED');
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
    batch, error, execute, resetResolved,
    canStartNew: callbackCompensationBatchResolved(batch) && !batch!.items.some((item) => item.auditPending) && !running.current,
    canStop: !!batch && running.current && !stopped.current,
    stop: () => stop(),
  };
}
