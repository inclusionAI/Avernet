import type { TerminalNotifyEvent } from './types.js';

const callbacks = {
  succeeded: { status: 'succeeded', notifyEvent: 'workflow_succeeded' },
  failed: { status: 'failed', notifyEvent: 'workflow_failed' },
  cancelled: { status: 'cancelled', notifyEvent: 'workflow_cancelled' },
} as const satisfies Record<string, { status: string; notifyEvent: TerminalNotifyEvent }>;

/** ClawWeb terminal aliases map only to events accepted by the existing dispatcher. */
export function terminalCallback(status: unknown) {
  switch (status) {
    case 'succeeded': case 'completed': return callbacks.succeeded;
    case 'failed': return callbacks.failed;
    case 'cancelled': case 'canceled': case 'aborted': return callbacks.cancelled;
    default: return null;
  }
}

/** Fixed, trusted literals shared by the existence read and the final read-only checkpoint. */
export const terminalCallbackEventsSql = Object.values(callbacks).map(c => `'${c.notifyEvent}'`).join(', ');
