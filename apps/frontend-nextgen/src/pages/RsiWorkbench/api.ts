import { list, request } from '@/services/rsi/workbench';
import { createRsiRequestKey } from '@/utils/rsiRequestKey';
import { useEffect, useRef, useState } from 'react';

export { esc } from '@/services/rsi/workbench';
export type { Capabilities, Config, Page, Preset, Row, Score, Task } from '@/services/rsi/workbench';
export const message = (err: unknown) => (err instanceof Error ? err.message : '请求失败，请稍后重试');
export function useRead<T>(path: string, refresh = 0, collection = false, retainOnError = false) {
  const [state, set] = useState<{ path: string; data?: T; error?: string }>({ path: '' });
  useEffect(() => {
    if (!path) return;
    const ctrl = new AbortController();
    const work = collection ? (list(path, ctrl.signal) as Promise<T>) : request<T>(path, { signal: ctrl.signal });
    work.then(
      (data) => {
        if (!ctrl.signal.aborted) set({ path, data });
      },
      (err) => {
        if (!ctrl.signal.aborted)
          set((prev) => ({
            path,
            error: message(err),
            data: retainOnError && prev.path === path ? prev.data : undefined,
          }));
      },
    );
    return () => ctrl.abort();
  }, [path, refresh, collection, retainOnError]);
  return state.path === path ? state : { path };
}
// Keep the same key for a lost response. A deliberate change gets a new key.
export function useWrite() {
  const pending = useRef<{ fingerprint: string; key: string; file?: File }>();
  const busy = useRef(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  async function send<T>(path: string, body: unknown, success: (value: T) => void, etag?: string, file?: File) {
    if (busy.current) return;
    busy.current = true;
    setSaving(true);
    setError('');
    try {
      const fingerprint = JSON.stringify([path, body, etag]);
      if (!pending.current || pending.current.fingerprint !== fingerprint || pending.current.file !== file)
        pending.current = { fingerprint, key: createRsiRequestKey(), file };
      const headers: Record<string, string> = { 'Idempotency-Key': pending.current.key };
      if (etag) headers['If-Match'] = etag;
      const form = new FormData();
      if (file) {
        form.append('manifest', JSON.stringify(body));
        form.append('bundle', file);
      }
      const result = await request<T>(path, {
        method: 'POST',
        headers,
        ...(file ? { rawBody: form } : { data: body }),
      });
      pending.current = undefined;
      success(result);
    } catch (err) {
      setError(message(err));
    } finally {
      busy.current = false;
      setSaving(false);
    }
  }
  return { send, saving, error, setError };
}
