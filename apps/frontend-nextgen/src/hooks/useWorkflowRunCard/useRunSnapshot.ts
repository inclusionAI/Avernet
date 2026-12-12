import type { WorkflowRunSnapshotNode } from '@/domain/workflowRunCard/projection';
import { overviewService } from '@/services/taskEscortParity/overviewService';
import { useMemo, useSyncExternalStore } from 'react';

type Snapshot = WorkflowRunSnapshotNode[] | null;
interface Entry {
  data: Snapshot;
  controller: AbortController;
  listeners: Set<() => void>;
}
const subscriptions = new Map<string, Entry>();
const empty = (): Snapshot => null;

/** A topology read belongs to a live, authorized card scope, not the polling loop or a persistent cache. */
export function useRunSnapshot(
  userId: string,
  workflowId: string,
  runId: string,
  scopeKey: string,
  version: number | null,
  enabled: boolean,
) {
  const store = useMemo(() => {
    const key = JSON.stringify([userId, workflowId, runId, scopeKey, version]);
    let subscribed: Entry | undefined;
    return {
      subscribe(listener: () => void) {
        if (!enabled) return () => undefined;
        let entry = subscriptions.get(key);
        if (!entry) {
          const current: Entry = { data: null, controller: new AbortController(), listeners: new Set() };
          subscriptions.set(key, current);
          entry = current;
          const { signal } = current.controller;
          // Snapshot denial/unavailability is not a run read failure. Never try the mutable workflow endpoint.
          void (async () => {
            try {
              const nodes = await overviewService.runSnapshot(runId, userId, signal);
              if (signal.aborted) return;
              current.data = nodes;
              current.listeners.forEach((notify) => notify());
            } catch {
              // Already-authorized execution rows remain usable, including for older servers without this route.
            }
          })();
        }
        const active = entry;
        active.listeners.add(listener);
        subscribed = active;
        return () => {
          subscribed = undefined;
          active.listeners.delete(listener);
          if (!active.listeners.size) {
            active.controller.abort();
            subscriptions.delete(key);
          }
        };
      },
      getSnapshot: (): Snapshot => subscribed?.data ?? null,
    };
  }, [userId, workflowId, runId, scopeKey, version, enabled]);
  return useSyncExternalStore(store.subscribe, store.getSnapshot, empty);
}
