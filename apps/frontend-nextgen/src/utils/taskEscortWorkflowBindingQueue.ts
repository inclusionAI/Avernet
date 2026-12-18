// One pool per binding panel/scope. DAG requests never enter it.
const MAX_IN_FLIGHT = 3;

export function createBindingRequestQueue(signal: AbortSignal) {
  let inFlight = 0;
  const reads = new Set<() => void>();
  const saves = new Set<() => void>();
  signal.addEventListener(
    'abort',
    () => {
      for (const queue of [reads, saves]) {
        for (const wake of queue) wake();
        queue.clear();
      }
    },
    { once: true },
  );

  return async function run<T>(request: () => Promise<T>, kind: 'read' | 'save' = 'read'): Promise<T> {
    signal.throwIfAborted();
    if (inFlight < MAX_IN_FLIGHT) inFlight++;
    else {
      await new Promise<void>((wake) => {
        (kind === 'save' ? saves : reads).add(wake);
      });
    }
    signal.throwIfAborted();
    try {
      return await request();
    } finally {
      // Hand this slot directly to a waiter. User saves (including read-back)
      // need not wait for every background release summary on a large page.
      const queue = saves.size ? saves : reads;
      const next = queue.values().next().value;
      if (next) {
        queue.delete(next);
        next();
      } else inFlight--;
    }
  };
}
