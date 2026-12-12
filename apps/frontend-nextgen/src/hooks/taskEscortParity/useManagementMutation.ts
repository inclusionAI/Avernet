import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { ManagementWriteError } from '@/services/taskEscortParity/managementWrites';
import { useEffect, useMemo, useRef, useState } from 'react';

type Result = { pending: boolean; error: string | null; success: string | null };
const idle: Result = { pending: false, error: null, success: null };

export function useManagementMutation(context: TaskEscortParityContext) {
  const scope = useMemo(() => ({}), [context.scopeKey, context.ready, context.workflowId, context.userId]);
  const [state, setState] = useState<{ scope: object; result: Result } | null>(null);
  const active = useRef<{ scope: object; controller: AbortController } | null>(null);
  useEffect(
    () => () => {
      if (active.current?.scope === scope) {
        active.current.controller.abort();
        active.current = null;
      }
    },
    [scope],
  );
  const set = (result: Result) => setState({ scope, result });

  async function run(
    operation: (signal: AbortSignal) => Promise<void>,
    success: string,
    onSuccess?: () => void,
    onConflict?: () => void,
  ): Promise<boolean> {
    if (!context.ready || !context.userId?.trim() || !context.workflowId || active.current) return false;
    const controller = new AbortController();
    active.current = { scope, controller };
    set({ ...idle, pending: true });
    try {
      await operation(controller.signal);
    } catch (error) {
      if (!controller.signal.aborted) {
        active.current = null;
        const known = error instanceof ManagementWriteError;
        set({ ...idle, error: known ? error.message : '未能确认操作结果，请先刷新查看服务端状态' });
        if (known && error.status === 409) onConflict?.();
      }
      return false;
    }
    if (controller.signal.aborted) return false;
    active.current = null;
    set({ ...idle, success });
    onSuccess?.();
    return true;
  }

  return {
    ...(state?.scope === scope ? state.result : idle),
    run,
    clear: () => {
      if (!active.current) set(idle);
    },
  };
}
