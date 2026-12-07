import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

export interface ApprovalReadScope {
  active: boolean;
}

/** Ref replacement happens during render, not in an effect: A → B → A is three generations. */
export function useApprovalReadScope(key: unknown) {
  const scopeLifetime = useMemo<ApprovalReadScope>(() => ({ active: true }), [key]);
  const current = useRef(scopeLifetime);
  current.current = scopeLifetime;
  useEffect(() => {
    scopeLifetime.active = true;
    return () => {
      scopeLifetime.active = false;
    };
  }, [scopeLifetime]);
  const isCurrent = useCallback(() => current.current === scopeLifetime && scopeLifetime.active, [scopeLifetime]);
  return { token: scopeLifetime, isCurrent };
}

interface ReadState<T> {
  token: object;
  data: T | null;
  error: unknown;
  isLoading: boolean;
}

/** Aborts are an optimization; identity + request generations are the correctness boundary. */
export function useApprovalRead<T>(
  parent: ReturnType<typeof useApprovalReadScope>,
  enabled: boolean,
  key: string,
  read: (signal: AbortSignal) => Promise<T>,
) {
  const target = useMemo(() => ({}), [parent.token, enabled, key]);
  const latest = useRef(target);
  latest.current = target;
  const pending = useRef<{ target: object; controller: AbortController; data: T | null; error: unknown } | null>(null);
  const [state, setState] = useState<ReadState<T>>({ token: target, data: null, error: null, isLoading: enabled });
  const current = useCallback(
    () => enabled && parent.isCurrent() && latest.current === target,
    [enabled, parent.isCurrent, target],
  );
  const peek = useCallback(
    () =>
      current() && pending.current?.target === target && !pending.current.controller.signal.aborted
        ? pending.current.data
        : null,
    [current, target],
  );

  const readError = useCallback(
    () => (current() && pending.current?.target === target ? pending.current.error : null),
    [current, target],
  );

  const reload = useCallback(async (): Promise<boolean> => {
    if (!current()) return false;
    pending.current?.controller.abort();
    const request = { target, controller: new AbortController(), data: null as T | null, error: null as unknown };
    pending.current = request;
    const valid = () => current() && pending.current === request && !request.controller.signal.aborted;
    setState({ token: target, data: null, error: null, isLoading: true });
    try {
      const data = await read(request.controller.signal);
      if (!valid()) return false;
      request.data = data;
      setState({ token: target, data, error: null, isLoading: false });
      return true;
    } catch (error) {
      if (valid()) {
        request.error = error;
        setState({ token: target, data: null, error, isLoading: false });
      }
      return false;
    }
  }, [current, read, target]);

  useEffect(() => {
    if (enabled) void reload();
    return () => {
      if (pending.current?.target === target) pending.current.controller.abort();
    };
  }, [enabled, reload, target]);

  const visible = current() && state.token === target;
  return {
    generation: pending.current,
    data: visible ? state.data : null,
    error: visible ? state.error : null,
    isLoading: enabled && (!visible || state.isLoading),
    reload,
    peek,
    readError,
    isCurrent: current,
  };
}
