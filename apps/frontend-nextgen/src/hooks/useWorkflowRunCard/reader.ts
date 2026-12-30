import type { OverviewRunDetail } from '@/domain/taskEscortParity/overviewTypes';
import type { WorkflowRunReference } from '@/domain/workflowRunCard';
import { isWorkflowRunActive } from '@/domain/workflowRunCard';
import { overviewService } from '@/services/taskEscortParity/overviewService';
import { extractFriendlyErrorMessage, getErrorStatus } from '@/utils/requestErrorHandler';

export interface RunSnapshot {
  data: OverviewRunDetail | null;
  loading: boolean;
  error: string | null;
}
export interface RunReader {
  snapshot: RunSnapshot;
  listeners: Map<() => void, boolean>;
  controller: AbortController | null;
  timer: ReturnType<typeof setTimeout> | null;
  disposed: boolean;
  read: () => void;
}
export const pendingRunSnapshot: RunSnapshot = { data: null, loading: true, error: null };
const readers = new Map<string, RunReader>();
const POLL_MS = 5000;
const notify = (entry: RunReader) => entry.listeners.forEach((_, listener) => listener());
function cancelTimer(entry: RunReader) {
  if (entry.timer !== null) clearTimeout(entry.timer);
  entry.timer = null;
}
function schedule(entry: RunReader) {
  cancelTimer(entry);
  if (
    !entry.disposed &&
    !entry.controller &&
    !entry.snapshot.error &&
    entry.snapshot.data &&
    isWorkflowRunActive(entry.snapshot.data.run.status) &&
    [...entry.listeners.values()].some(Boolean)
  )
    entry.timer = setTimeout(entry.read, POLL_MS);
}

/** One caller/workflow/run reader. Last unsubscribe evicts data and aborts; no persistent/global user cache. */
export function subscribeRunReader(
  reference: WorkflowRunReference,
  userId: string,
  poll: boolean,
  listener: () => void,
): { entry: RunReader; unsubscribe: () => void } {
  const key = JSON.stringify([userId, reference.workflowId, reference.runId]);
  let entry = readers.get(key);
  if (!entry) {
    const current: RunReader = {
      snapshot: pendingRunSnapshot,
      listeners: new Map(),
      controller: null,
      timer: null,
      disposed: false,
      read: () => {
        if (current.disposed || current.controller) return;
        cancelTimer(current);
        const controller = new AbortController();
        current.controller = controller;
        current.snapshot = { ...current.snapshot, loading: true, error: null };
        notify(current);
        void (async () =>
          overviewService.runDetail(reference.workflowId, reference.runId, { user_id: userId }, controller.signal))()
          .then(
            (data) => {
              if (!current.disposed && !controller.signal.aborted) {
                current.snapshot = { data, loading: false, error: null };
                notify(current);
              }
            },
            (error: unknown) => {
              if (!current.disposed && !controller.signal.aborted) {
                const status = getErrorStatus(error);
                const message = extractFriendlyErrorMessage(error, '运行进度读取失败，请重试');
                const fatal =
                  (error instanceof Error && error.name === 'AceLoginRedirectError') ||
                  (status !== undefined && status >= 400 && status < 500 && status !== 408 && status !== 429);
                current.snapshot = {
                  data: fatal ? null : current.snapshot.data,
                  loading: false,
                  error: status === 404 && message === 'Run not found' ? '未找到这次工作流的运行记录。' : message,
                };
                notify(current);
              }
            },
          )
          .finally(() => {
            current.controller = null;
            schedule(current);
          });
      },
    };
    entry = current;
    readers.set(key, entry);
  }
  const active = entry;
  active.listeners.set(listener, poll);
  if (active.snapshot === pendingRunSnapshot) active.read();
  else schedule(active);
  return {
    entry: active,
    unsubscribe: () => {
      active.listeners.delete(listener);
      if (active.listeners.size === 0) {
        active.disposed = true;
        cancelTimer(active);
        active.controller?.abort();
        if (readers.get(key) === active) readers.delete(key);
      } else schedule(active);
    },
  };
}
