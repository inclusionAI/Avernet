import {
  callbackCompensationCanExecute,
  callbackCompensationDefaultRange,
  callbackCompensationExecutionReady,
  callbackCompensationRange,
} from '../../models/callbackCompensation';
import {
  callbackCompensationErrorMessage,
  callbackCompensationAuthorizationDenied,
} from '../../models/callbackCompensationErrors';
import type {
  CallbackCompensationCapabilities,
  CallbackCompensationExecutionMode,
  CallbackCompensationPreview,
  CallbackCompensationRange,
} from '../../models/callbackCompensationTypes';
import type { CallbackCompensationContext } from '../../models/callbackCompensationTypes';
import { callbackCompensationService as service } from '../../api/callback-compensation';
import { useEffect, useRef, useState } from 'react';
import { useCallbackCompensationBatch } from './useCallbackCompensationBatch';

export function useCallbackCompensation(
  context: CallbackCompensationContext,
  capabilities: CallbackCompensationCapabilities,
  onDenied: () => void,
) {
  const scope = { workflowId: context.workflowId, environment: capabilities.environment };
  const [open, setOpen] = useState(false);
  const [range, setRange] = useState(callbackCompensationDefaultRange);
  const [configId, setConfigId] = useState(capabilities.configs[0]?.configId ?? '');
  const [runIds, setRunIds] = useState('');
  const [mode, setMode] = useState<'time' | 'ids'>('time');
  const [preview, setPreview] = useState<CallbackCompensationPreview | null>(null);
  const [previewRange, setPreviewRange] = useState<CallbackCompensationRange | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [executionMode, setExecutionModeValue] = useState<CallbackCompensationExecutionMode>('page');
  const [confirming, setConfirming] = useState(false);
  const [reason, setReason] = useState(''),
    [acknowledged, setAcknowledged] = useState(false);
  const [receiptAcknowledged, setReceiptAcknowledged] = useState(false);
  const [busy, setBusy] = useState<'preview' | null>(null),
    busyRef = useRef(false);
  const [error, setError] = useState('');
  const [now, setNow] = useState(Date.now);
  const alive = useRef(true),
    controller = useRef<AbortController | null>(null);
  const executionReady = callbackCompensationExecutionReady(capabilities);
  const batch = useCallbackCompensationBatch(scope, executionReady, onDenied);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      controller.current?.abort();
    };
  }, []);
  useEffect(() => {
    if (!preview) return;
    const remaining = Date.parse(preview.expiresAt) - Date.now();
    if (remaining <= 0) {
      if (now < Date.parse(preview.expiresAt)) setNow(Date.now());
      return;
    }
    const timer = window.setTimeout(() => setNow(Date.now()), Math.min(remaining + 1, 2147483647));
    return () => window.clearTimeout(timer);
  }, [preview, now]);
  const expired = !!preview && Date.parse(preview.expiresAt) <= now;
  const canExecute = callbackCompensationCanExecute({
    capabilities,
    preview,
    itemIds: selected,
    reason,
    acknowledged: acknowledged && receiptAcknowledged,
    now, executionMode,
  });
  const clearPreview = () => {
    setPreview(null);
    setPreviewRange(null);
    setSelected([]);
    setConfirming(false);
    setReason('');
    setAcknowledged(false);
    setReceiptAcknowledged(false);
    setError('');
  };
  const startNew = () => {
    if (busyRef.current || !batch.resetResolved()) return;
    clearPreview();
    // Keep the entered range/config; each new preview applies its own ID/time log policy.
    setNow(Date.now());
  };
  const editable = () => !busyRef.current && !batch.batch;
  const updateRange = (
    patch: Partial<typeof range> & { configId?: string; runIds?: string; mode?: 'time' | 'ids' },
  ) => {
    if (!editable()) return;
    clearPreview();
    if (patch.from !== undefined || patch.to !== undefined)
      setRange((current) => ({ from: patch.from ?? current.from, to: patch.to ?? current.to }));
    if (patch.configId !== undefined) setConfigId(patch.configId);
    if (patch.runIds !== undefined) setRunIds(patch.runIds);
    if (patch.mode !== undefined) setMode(patch.mode);
  };
  const generatePreview = async (nextPage = false) => {
    if (capabilities.canPreview !== true || !editable() || !capabilities.configs.some((config) => config.configId === configId)) return;
    let input: CallbackCompensationRange;
    try {
      if (nextPage) {
        if (!preview?.nextCursor || !previewRange) return;
        input = { ...previewRange, cursor: preview.nextCursor };
      } else {
        input = callbackCompensationRange(configId, range.from, range.to, runIds, mode);
        if (mode === 'time') input = { ...input, limit: 20 };
      }
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : '请检查范围');
      return;
    }
    busyRef.current = true;
    setBusy('preview');
    // Keep the current page visible while loading; a failed read can be explicitly retried.
    setSelected([]);
    setConfirming(false);
    setReason('');
    setAcknowledged(false);
    setReceiptAcknowledged(false);
    setError('');
    const request = new AbortController();
    controller.current = request;
    try {
      const value = await service.preview(scope, input, request.signal);
      if (!alive.current || request.signal.aborted) return;
      setPreview(value);
      setPreviewRange(input);
      if (executionMode === 'range') setSelected(value.items.filter(item => item.status === 'eligible').map(item => item.itemId));
      setNow(Date.now());
    } catch (failure) {
      if (!alive.current || request.signal.aborted) return;
      if (callbackCompensationAuthorizationDenied(failure)) onDenied();
      else setError(callbackCompensationErrorMessage(failure, '预览暂时不可用，请稍后重试。'));
    } finally {
      if (alive.current && !request.signal.aborted) {
        busyRef.current = false;
        setBusy(null);
      }
    }
  };
  const execute = () => {
    if (busyRef.current || batch.batch || !confirming || !preview || !previewRange ||
      !callbackCompensationCanExecute({
        capabilities, preview, itemIds: selected, reason,
        acknowledged: acknowledged && receiptAcknowledged, now: Date.now(), executionMode,
      })) return;
    // The batch hook locks synchronously before the first await; rapid clicks cannot double-send.
    // Preview fingerprints bind this policy. Never infer it from editable mode or batching scope.
    void batch.execute(preview, [...selected], reason.trim() || undefined,
      executionMode === 'range' ? previewRange : undefined, !!previewRange.flowIds?.length);
  };
  return {
    open,
    setOpen,
    range,
    configId,
    runIds,
    mode,
    updateRange,
    preview,
    previewRange,
    selected,
    executionMode,
    setExecutionMode: (value: CallbackCompensationExecutionMode) => {
      if (!editable()) return;
      setExecutionModeValue(value);
      setConfirming(false);
      setAcknowledged(false);
      setReceiptAcknowledged(false);
      if (value === 'range' && preview) setSelected(preview.items.filter(item => item.status === 'eligible').map(item => item.itemId));
    },
    confirming,
    reason,
    acknowledged,
    setReason,
    setAcknowledged,
    receiptAcknowledged,
    setReceiptAcknowledged,
    busy,
    error,
    batch,
    expired,
    executionReady,
    canPreview: capabilities.canPreview,
    canExecute: canExecute && !busy && !batch.batch,
    canStartNew: batch.canStartNew && !busy,
    startNew,
    generatePreview: () => void generatePreview(),
    nextPreview: () => void generatePreview(true),
    execute: () => void execute(),
    select: (id: string, checked: boolean) => {
      if (
        !editable() ||
        executionMode === 'range' ||
        !executionReady ||
        expired ||
        !preview?.items.some((item) => item.itemId === id && item.status === 'eligible')
      )
        return;
      setSelected((items) => (checked ? [...new Set([...items, id])] : items.filter((item) => item !== id)));
    },
    selectAll: (checked: boolean) => {
      if (!editable() || executionMode === 'range' || !executionReady || expired || !preview) return;
      setSelected(checked ? preview.items.filter((item) => item.status === 'eligible').map((item) => item.itemId) : []);
    },
    modifyRange: () => {
      if (editable()) clearPreview();
    },
    confirm: () => {
      if (
        editable() &&
        executionReady &&
        !expired &&
        !!preview &&
        (selected.length || executionMode === 'range') &&
        selected.every((id) => preview?.items.some((item) => item.itemId === id && item.status === 'eligible'))
      )
        setConfirming(true);
    },
    back: () => {
      if (editable()) setConfirming(false);
    },
  };
}
export type CallbackCompensationState = ReturnType<typeof useCallbackCompensation>;
