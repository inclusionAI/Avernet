import type { TaskPanelBootstrapHook } from '@/extensions/contracts/taskPanelBootstrap';
import { createGroupTaskHistoryReader } from '@/services/tasks/panel/taskPanelHistoryAdapter';
import { useMemo } from 'react';
import { useSessionTaskPanelBootstrap } from './useSessionTaskPanelBootstrap';

/** Open 装配持有任务历史读取器；collab 的空槽位不会加载任务运行时。 */
export const useGroupTaskPanelBootstrap: TaskPanelBootstrapHook = (options) => {
  // 历史读取视角随切群身份切换重建；scope 未就绪（null）时不构建 reader，恢复器自行早退。
  const history = useMemo(
    () => (options.historyScope ? createGroupTaskHistoryReader(options.historyScope) : null),
    [options.sessionId, options.historyScope],
  );
  return useSessionTaskPanelBootstrap({ ...options, kind: 'group', history });
};
