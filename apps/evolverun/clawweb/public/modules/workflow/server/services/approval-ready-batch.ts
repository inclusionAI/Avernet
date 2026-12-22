import type { ReaderService } from './approval-ready-polling.js';

export const MAX_PENDING_READY_KEYS = 256;

/** One ready-mode router; only reads waiting for this turn's I/O to finish may join. */
export function batchReadyPolls(read: ReaderService): ReaderService {
  const pending = new Map<string, ReturnType<ReaderService>>();
  let batchStart: Promise<void> | undefined;

  return async (limit, botId) => {
    const key = JSON.stringify([botId ?? null, limit]);
    const queued = pending.get(key);
    if (queued) return queued;
    if (pending.size >= MAX_PENDING_READY_KEYS) return read(limit, botId);

    batchStart ??= new Promise<void>(start => setImmediate(() => {
      // Detach every key before waking any reader, even one that re-enters synchronously.
      pending.clear();
      batchStart = undefined;
      start();
    }));
    const result = batchStart.then(() => read(limit, botId));
    pending.set(key, result);
    return result;
  };
}
