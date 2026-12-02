import { SessionRecoveryError } from './errors.js';
import { RecoveryAdmissionError, type RecoveryAdmissionConfiguration } from './quota.js';

type WaitingCreation = { start: () => void };
const canceled = () => new SessionRecoveryError(503, 'recovery_creation_canceled', '创建请求已取消');

/** One active creation, including preparation and result verification. No DB work while waiting. */
export class RecoveryCreationQueue {
  private active = false;
  private readonly waiting: WaitingCreation[] = [];

  run<T>(options: RecoveryAdmissionConfiguration, work: (queueWaitMs: number) => Promise<T>, signal?: AbortSignal): Promise<T> {
    const entered = performance.now(), deadline = entered + options.wait_timeout_ms;
    if (signal?.aborted) return Promise.reject(canceled());
    if (this.active && this.waiting.length >= options.max_waiting)
      return Promise.reject(new RecoveryAdmissionError('queue_full'));
    return new Promise<T>((resolve, reject) => {
      let pending = true, timer: ReturnType<typeof setTimeout> | undefined;
      const cleanup = () => { if (timer) clearTimeout(timer); signal?.removeEventListener('abort', abort); };
      const failWaiting = (error: unknown) => {
        if (!pending) return;
        pending = false;
        cleanup();
        const index = this.waiting.indexOf(entry);
        if (index >= 0) this.waiting.splice(index, 1);
        reject(error);
      };
      const abort = () => failWaiting(canceled());
      const entry: WaitingCreation = {
        start: () => {
          if (!pending) return;
          if (signal?.aborted) { failWaiting(canceled()); return; }
          if (performance.now() >= deadline) {
            failWaiting(new RecoveryAdmissionError('queue_timeout', Math.round(performance.now() - entered)));
            return;
          }
          pending = false;
          cleanup();
          this.active = true;
          const finish = () => { this.active = false; this.next(); };
          // No timeout races an active creation. Await work/rollback/verification before the next request.
          void Promise.resolve().then(() => work(Math.round(performance.now() - entered))).then(
            value => { finish(); resolve(value); }, error => { finish(); reject(error); });
        },
      };
      signal?.addEventListener('abort', abort, { once: true });
      if (!this.active) entry.start();
      else {
        this.waiting.push(entry);
        timer = setTimeout(() => failWaiting(new RecoveryAdmissionError('queue_timeout',
          Math.round(performance.now() - entered))), options.wait_timeout_ms);
      }
    });
  }

  private next(): void {
    while (!this.active && this.waiting.length) this.waiting.shift()!.start();
  }
}

/** All recovery stores and entry points in this process share this worker. */
export const recoveryCreationQueue = new RecoveryCreationQueue();
