import { APPROVAL_READY_POLLING_KEY, resolveReadyPollPolicy, type ReadyPollConfigRow, type ReadyPollPolicy } from './approval-ready-polling.js';

interface ConfigReader {
  findByKey(key: string): Promise<ReadyPollConfigRow | null>;
}

/** Owned by one host lifecycle. current() never does I/O; its identity fences legacy caches. */
export function createReadyPollPolicyProvider(repo: ConfigReader) {
  let policy: ReadyPollPolicy = { mode: 'unknown' };
  let timer: NodeJS.Timeout | undefined;
  let inFlight = false;
  let epoch = 0;

  async function refresh() {
    if (inFlight) return; // A slow read is not evidence that the switch was turned off.
    inFlight = true;
    const generation = epoch;
    try {
      const row = await repo.findByKey(APPROVAL_READY_POLLING_KEY);
      if (generation !== epoch) return;
      const next = resolveReadyPollPolicy(row);
      // Keep the same identity through equivalent refreshes. A real switch
      // gets a new identity, even if no request saw the intervening state.
      if (next.mode !== policy.mode) policy = next;
    } catch {
      // A failed read says nothing about the persisted switch. Keep the
      // unknown state or the last confirmed value until a successful read.
    } finally {
      inFlight = false;
    }
  }

  return {
    current: () => policy,
    start() {
      if (timer) return;
      timer = setInterval(refresh, 10_000);
      timer.unref();
      void refresh();
    },
    stop() {
      clearInterval(timer);
      timer = undefined;
      ++epoch;
      policy = { mode: 'unknown' };
      // The host owns the DB connection. A late or stalled query cannot block shutdown or publish.
    },
  };
}
