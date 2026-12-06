import { TASK_ESCORT_PATH } from '@/domain/taskEscortWorkspace/routes';
import type { WorkflowRunReference } from '@/domain/workflowRunCard';
import { workspaceNavigationSearch } from '@/services/taskEscortParity/workspaceNavigation';
import { createMemoryHistory } from 'history';
import { useCallback, useEffect, useMemo, useRef } from 'react';

// A memory-only route change must leave the editor, not qualify as an in-editor focus change.
const CLOSE_PATH = `${TASK_ESCORT_PATH}/__drawer_close__`;

/** One isolated history per Human/Bot/session; never inherit the chat URL or its query. */
export function useTaskEscortPanelNavigation(sessionKey: string) {
  const history = useMemo(() => createMemoryHistory({ initialEntries: [TASK_ESCORT_PATH] }), [sessionKey]);
  const currentHistory = useRef<typeof history | null>(history);
  currentHistory.current = history;
  const pending = useRef<(() => void) | null>(null);
  useEffect(() => {
    currentHistory.current = history;
    return () => {
      pending.current?.();
      pending.current = null;
      if (currentHistory.current === history) currentHistory.current = null;
    };
  }, [history]);

  const pushOnCommit = useCallback(
    (destination: string, onCommitted: () => void) => {
      if (currentHistory.current !== history) return;
      pending.current?.();
      // retry() preserves state. An independent navigation to the same URL must not claim this request.
      const token = {};
      const unlisten = history.listen(({ location }) => {
        if (location.state !== token || history.createHref(location) !== destination) return;
        unlisten();
        pending.current = null;
        if (currentHistory.current === history) onCommitted();
      });
      pending.current = unlisten;
      history.push(destination, token);
    },
    [history],
  );

  const requestClose = useCallback(
    (proceed: () => void) =>
      pushOnCommit(CLOSE_PATH, () => {
        history.replace(TASK_ESCORT_PATH);
        proceed();
      }),
    [history, pushOnCommit],
  );

  const openRun = useCallback(
    (reference: WorkflowRunReference, onCommitted: () => void) => {
      if (currentHistory.current !== history) return;
      const query = new URLSearchParams(history.location.search);
      if (
        history.location.pathname === TASK_ESCORT_PATH &&
        query.get('view') === 'runs' &&
        query.get('workflowId') === reference.workflowId &&
        query.get('runId') === reference.runId &&
        !query.has('productNavigation')
      ) {
        pending.current?.();
        pending.current = null;
        onCommitted();
        return;
      }
      const search = workspaceNavigationSearch('', 'runs', {
        workflowId: reference.workflowId,
        runId: reference.runId,
      });
      pushOnCommit(TASK_ESCORT_PATH + search, onCommitted);
    },
    [history, pushOnCommit],
  );

  return { history, requestClose, openRun };
}
