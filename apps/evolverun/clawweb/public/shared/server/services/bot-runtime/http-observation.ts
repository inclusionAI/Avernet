import { AsyncLocalStorage } from 'node:async_hooks';
import { randomUUID } from 'node:crypto';

export type BotRuntimeHttpEvent = {
  event: 'request_started' | 'request_finished';
  source: string; operation: string; requestId: string;
  count?: 1; elapsedMs?: number; httpStatus?: number;
  outcome?: 'succeeded' | 'failed'; errorCode?: string;
};
export type BotRuntimeHttpObserver = (event: BotRuntimeHttpEvent) => void;
const observers = new AsyncLocalStorage<BotRuntimeHttpObserver>();

/** Observer lifetime follows the caller, including nested prechecks and message commands. */
export function withBotRuntimeHttpObserver<T>(observer: BotRuntimeHttpObserver, run: () => T): T {
  return observers.run(observer, run);
}

/** The callback consumes the original response body exactly once before finishing the event. */
export async function observeBotRuntimeHttp<T>(request: { source: string; operation: string },
  send: (received: (response: Response) => Response) => Promise<T>, succeeded?: (value: T) => boolean): Promise<T> {
  const observer = observers.getStore();
  if (!observer) return send(response => response);
  const requestId = randomUUID(), started = performance.now();
  let httpStatus: number | undefined;
  const emit = (fields: Partial<BotRuntimeHttpEvent> & Pick<BotRuntimeHttpEvent, 'event'>) => {
    try { observer({ ...request, requestId, ...fields }); } catch { /* Observation never changes transport outcomes. */ }
  };
  emit({ event: 'request_started', count: 1 });
  try {
    const result = await send(response => { httpStatus = response.status; return response; });
    let ok = httpStatus !== undefined && httpStatus >= 200 && httpStatus < 300;
    try { if (succeeded) ok = succeeded(result); } catch { ok = false; }
    emit({ event: 'request_finished', httpStatus, outcome: ok ? 'succeeded' : 'failed', elapsedMs: Math.round(performance.now() - started) });
    return result;
  } catch (error) {
    const code = (error as { code?: unknown } | null)?.code;
    emit({ event: 'request_finished', httpStatus, outcome: 'failed', elapsedMs: Math.round(performance.now() - started),
      errorCode: typeof code === 'string' && /^[A-Za-z][A-Za-z0-9_]{0,63}$/.test(code) ? code
        : error instanceof Error && /^[A-Za-z][A-Za-z0-9_]{0,63}$/.test(error.name) ? error.name : 'HTTP_REQUEST_FAILED' });
    throw error;
  }
}

/** Log protocol results only, never inspect or log request/response content. */
export function runtimeHttpSucceeded(status: number, value: unknown): boolean {
  const body = value && typeof value === 'object' ? value as Record<string, unknown> : {};
  return status >= 200 && status < 300 && body.success !== false
    && (body.code == null || Number(body.code) === 0)
    && (body.buserviceErrorCode == null || [0, '0', ''].includes(body.buserviceErrorCode as string | number));
}

/** Only declared route shapes enter logs; queries and unknown path contents never do. */
export function runtimeHttpOperation(method: string, path: string): string {
  const clean = path.split('?', 1)[0];
  if (/^\/api(?:\/v1)?\/file\/(?:read|list|upload|remove)$/.test(clean)
    || /^\/api\/engine\/(?:status|restart)$/.test(clean)
    || ['/api/mcp', '/api/cron', '/api/cron/running', '/api/v1/bot/cron'].includes(clean)) return `${method} ${clean}`;
  const cron = /^(\/api(?:\/v1\/bot)?\/cron)\/[^/]+(\/(?:runs|run|enable|disable))?$/.exec(clean);
  if (cron) return `${method} ${cron[1]}/{id}${cron[2] ?? ''}`;
  if (/^\/api\/mcp\/[^/]+$/.test(clean)) return `${method} /api/mcp/{code}`;
  return `${method} /{other}`;
}
