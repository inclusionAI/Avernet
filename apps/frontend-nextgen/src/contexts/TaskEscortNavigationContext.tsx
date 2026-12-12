import { history as umiHistory } from '@umijs/max';
import type { History, Location } from 'history';
import type { ReactNode } from 'react';
import { createContext, useCallback, useContext, useSyncExternalStore } from 'react';

const TaskEscortNavigationContext = createContext<History | null>(null);

/** Standalone pages use Umi; embedded workspaces supply their own history. */
export function TaskEscortNavigationProvider({ history, children }: { history: History; children: ReactNode }) {
  return <TaskEscortNavigationContext.Provider value={history}>{children}</TaskEscortNavigationContext.Provider>;
}

export function useTaskEscortHistory(): History {
  return useContext(TaskEscortNavigationContext) ?? umiHistory;
}

export function useTaskEscortLocation(): Location {
  const history = useTaskEscortHistory();
  const subscribe = useCallback((notify: () => void) => history.listen(() => notify()), [history]);
  const getSnapshot = useCallback(() => history.location, [history]);
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}
