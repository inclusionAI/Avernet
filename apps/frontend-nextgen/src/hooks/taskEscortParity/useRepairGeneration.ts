import {
  sameRepairGenerationTarget,
  type RepairGenerationInput,
  type RepairGenerationTarget,
} from '@/domain/taskEscortParity/repairTypes';
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { repairGenerationFailure, repairService } from '@/services/taskEscortParity/repairService';
import { useLayoutEffect, useRef, useState, useSyncExternalStore } from 'react';

type Status = 'creating' | 'unknown' | 'checking' | 'retryable';
type PendingRequest = { input: RepairGenerationInput; targetLabel: string; status: Status; message: string };
type Operation = 'create' | 'lookup' | 'retry';

// Tab-local only: retain unresolved IDs/payloads through route changes, never persist repair instructions.
// The key includes the human identity, space scope and workflow; each request is fenced to its deployment and content.
const requestsByScope = new Map<string, readonly PendingRequest[]>();
const empty: readonly PendingRequest[] = [];
const listeners = new Set<() => void>();
const read = (scope: string) => requestsByScope.get(scope) ?? empty;
function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => void listeners.delete(listener);
}
function update(scope: string, requestId: string, value: PendingRequest | null) {
  const old = read(scope);
  const next = old.some((entry) => entry.input.requestId === requestId)
    ? old.flatMap((entry) => (entry.input.requestId !== requestId ? [entry] : value ? [value] : []))
    : value
    ? [...old, value]
    : old;
  if (next.length) requestsByScope.set(scope, next);
  else requestsByScope.delete(scope);
  for (const listener of listeners) listener();
}
const isBusy = ({ status }: PendingRequest) => status === 'creating' || status === 'checking';
const canCreateAt = (entries: readonly PendingRequest[], target: RepairGenerationTarget | null) =>
  !!target && !entries.some((entry) => isBusy(entry) || sameRepairGenerationTarget(entry.input, target));
const lookupFailed = '无法核对原生成请求，请重试核对。';

export function useRepairGeneration(
  { scopeKey, userId, workflowId }: Pick<TaskEscortParityContext, 'scopeKey' | 'userId' | 'workflowId'>,
  canEdit: boolean,
  openTask: (id: string) => void,
) {
  const scope = JSON.stringify([scopeKey, userId, workflowId]);
  const requests = useSyncExternalStore(
    subscribe,
    () => read(scope),
    () => empty,
  );
  const [message, setMessage] = useState('');
  const inFlight = useRef<{ controller: AbortController; cancel: () => void } | null>(null);

  useLayoutEffect(() => () => inFlight.current?.cancel(), [scope, canEdit]);

  async function run(entry: PendingRequest, operation: Operation) {
    const { input } = entry;
    const lookup = operation === 'lookup';
    if (inFlight.current || !userId || !canEdit || input.workflowId !== workflowId || read(scope).some(isBusy)) return;
    const controller = new AbortController();
    const settle = (status: Status, detail: string) =>
      update(scope, input.requestId, { ...entry, status, message: detail });
    let timeout: ReturnType<typeof setTimeout>;
    const stop = (detail: string) => {
      if (inFlight.current?.controller !== controller) return;
      inFlight.current = null;
      clearTimeout(timeout);
      controller.abort();
      settle('unknown', detail);
    };
    timeout = setTimeout(() => stop(lookup ? lookupFailed : '生成请求超时，结果未确认，请先核对。'), 45_000);
    inFlight.current = {
      controller,
      cancel: () => stop(lookup ? lookupFailed : '已离开提交页面，原生成结果未确认，请先核对。'),
    };
    setMessage('');
    settle(lookup ? 'checking' : 'creating', '');
    let receipt: Awaited<ReturnType<typeof repairService.lookup>>;
    try {
      receipt = lookup
        ? await repairService.lookup(input.workflowId, input.requestId, userId, controller.signal)
        : await repairService.create(input, userId, controller.signal);
      if (inFlight.current?.controller !== controller) return;
    } catch (error) {
      if (inFlight.current?.controller !== controller) return;
      if (lookup) {
        settle('unknown', lookupFailed);
      } else {
        const failure = repairGenerationFailure(error);
        if (failure.outcome === 'rejected' && operation === 'create') {
          update(scope, input.requestId, null);
          setMessage(failure.message);
        } else {
          // A rejection of a replay does not settle the original timed-out POST.
          settle('unknown', operation === 'retry' ? `重试未能确认原请求：${failure.message}` : failure.message);
        }
      }
      return;
    } finally {
      clearTimeout(timeout);
      if (inFlight.current?.controller === controller) inFlight.current = null;
    }
    if (receipt) {
      update(scope, input.requestId, null);
      openTask(receipt.taskId);
    } else {
      settle('retryable', '暂未查到此请求对应的任务，原请求结果仍未确认。');
    }
  }

  return {
    requests,
    message,
    busy: requests.some(isBusy),
    canCreate: (target: RepairGenerationTarget | null) => !!userId && canEdit && canCreateAt(requests, target),
    create: (input: RepairGenerationInput, targetLabel: string) => {
      if (canCreateAt(read(scope), input)) void run({ input, targetLabel, status: 'creating', message: '' }, 'create');
    },
    lookup: (id: string) => {
      const entry = read(scope).find((value) => value.input.requestId === id);
      if (entry && !isBusy(entry)) void run(entry, 'lookup');
    },
    retry: (id: string, target: RepairGenerationTarget | null) => {
      const entry = read(scope).find((value) => value.input.requestId === id);
      if (entry?.status === 'retryable' && target && sameRepairGenerationTarget(entry.input, target))
        void run(entry, 'retry');
    },
    clearMessage: () => setMessage(''),
  };
}
