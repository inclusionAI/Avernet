import { TASK_ESCORT_PATH } from '@/domain/taskEscortWorkspace/routes';
import { createMemoryHistory } from 'history';
import { useCallback, useEffect, useMemo, useRef } from 'react';

// A memory-only route change must leave the editor, not qualify as an in-editor focus change.
const CLOSE_PATH = `${TASK_ESCORT_PATH}/__drawer_close__`;

/** One isolated history per Bot/session; never inherit the chat URL or its query. */
export function useTaskEscortPanelNavigation(sessionKey: string) {
  const history = useMemo(() => createMemoryHistory({ initialEntries: [TASK_ESCORT_PATH] }), [sessionKey]);
  const pending = useRef<(() => void) | null>(null);
  useEffect(
    () => () => {
      pending.current?.();
      pending.current = null;
    },
    [history],
  );

  const requestClose = useCallback(
    (proceed: () => void) => {
      pending.current?.();
      const token = {};
      const unlisten = history.listen(({ location }) => {
        if (location.pathname !== CLOSE_PATH || location.state !== token) return;
        unlisten();
        pending.current = null;
        // Only a committed transition permits unmount. A blocked/cancelled close keeps the draft.
        history.replace(TASK_ESCORT_PATH);
        proceed();
      });
      pending.current = unlisten;
      history.push(CLOSE_PATH, token);
    },
    [history],
  );

  return { history, requestClose };
}
