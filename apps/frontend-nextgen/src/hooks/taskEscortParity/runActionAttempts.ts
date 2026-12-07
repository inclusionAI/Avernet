import type { RunAnalysisReceipt, RunDiagnosisReceipt } from '@/domain/taskEscortParity/runActions';

export interface RunActionAttempt {
  busy: boolean;
  message?: string;
  error?: string;
  locked?: boolean;
  analysis?: RunAnalysisReceipt;
  diagnosis?: RunDiagnosisReceipt;
}
const UNKNOWN = '请求结果未确认，可能已执行；不会自动重发。请核对运行和服务端记录。';
const ACCEPTED = '操作已受理，实际结果仍需核对；不会自动重发。请刷新运行和服务端记录。';
const MEMORY_ONLY = '浏览器会话存储不可用，防重记录仅保留在当前页面内存；刷新后无法恢复，请勿重复提交，先核对服务端记录。';
const STORAGE_PREFIX = 'task-escort:run-action:v1:';
// Shared across coordinator unmounts. Not server idempotency, and never cleared by a read or timeout.
const attempts = new Map<string, RunActionAttempt>();
const listeners = new Set<() => void>();
let revision = 0;

export const runActionAttempts = {
  subscribe(listener: () => void) { listeners.add(listener); return () => { listeners.delete(listener); }; },
  snapshot: () => revision,
  get(key: string): RunActionAttempt | undefined {
    const existing = attempts.get(key);
    if (existing) return existing;
    try {
      const stored = window.sessionStorage.getItem(STORAGE_PREFIX + key);
      if (stored === null) return undefined;
      // Only an outcome marker is persisted: no error payload, credentials, diagnosis or candidate data.
      // Unexpected stored values fail closed, not into an implicit retry.
      const restored = { busy: false, locked: true, message: stored === 'accepted' ? ACCEPTED : UNKNOWN };
      attempts.set(key, restored);
      return restored;
    } catch { return undefined; } // Disabled/unavailable storage still retains the shared in-memory latch.
  },
  busy(prefix: string) { return [...attempts].some(([key, value]) => key.startsWith(prefix) && value.busy); },
  set(key: string, value: RunActionAttempt) {
    let next = value;
    try {
      if (value.locked) {
        // Set at the actual dispatch boundary, never for a read-only preflight still in progress.
        window.sessionStorage.setItem(STORAGE_PREFIX + key, value.busy || value.error ? 'unknown' : 'accepted');
      } else {
        window.sessionStorage.removeItem(STORAGE_PREFIX + key);
      }
    } catch {
      if (value.locked) next = { ...value, message: `${value.message || UNKNOWN} ${MEMORY_ONLY}` };
    }
    attempts.set(key, next);
    revision += 1;
    listeners.forEach(listener => listener());
  },
};
