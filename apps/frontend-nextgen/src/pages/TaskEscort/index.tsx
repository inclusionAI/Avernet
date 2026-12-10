import { Button, Empty } from '@/components/ui';
import { useTaskEscortHistory } from '@/contexts/TaskEscortNavigationContext';
import { useTaskEscortWorkspaceContext } from '@/hooks/taskEscortParity/useTaskEscortWorkspaceContext';
import { useTaskEscortDashboardAccess } from '@/hooks/taskEscortWorkspace/useTaskEscortDashboardAccess';
import { useTaskEscortWorkspaceScope } from '@/hooks/taskEscortWorkspace/useTaskEscortWorkspaceScope';
import { useTaskEscortWorkspace } from '@/hooks/useTaskEscortWorkspace';
import {
  clearWorkspaceDeepLinks,
  workspaceNavigationSearch,
} from '@/services/taskEscortParity/workspaceNavigation';
import { useEffect, useRef } from 'react';
import { Dashboard } from './Dashboard';
import { WorkspaceNavigation } from './Navigation';
import { WorkspaceHeader } from './WorkspaceHeader';
import { WorkspaceIntroduction } from './WorkspaceIntroduction';
import { WorkspaceViews } from './parity/WorkspaceViews';
import './styles.css';

export default function TaskEscortPage() {
  const scope = useTaskEscortWorkspaceScope();
  const history = useTaskEscortHistory();
  const legacyWorkspace = useTaskEscortWorkspace(scope.key, { ...scope, loadWorkspace: false });
  const { context, page, workflows, selectWorkflow, showIntroduction, setProductNavigation } =
    useTaskEscortWorkspaceContext(scope);
  const dashboardAccess = useTaskEscortDashboardAccess(scope);
  // 「数据大盘」是管理员专属视图：探针未决时不挂载，既避免普通身份收到无权提示，也避免未决窗口内发出管理员读请求。
  const showDashboard = dashboardAccess === 'allowed';
  const editorWorkspace = page === 'editor' && !showIntroduction;
  // 换空间后旧空间的 workflowId / runId 等深链必须失效，否则会串用上一个空间的数据或报“无权访问”。
  const previousSpaceId = useRef(scope.spaceId);
  useEffect(() => {
    if (previousSpaceId.current === scope.spaceId) return;
    previousSpaceId.current = scope.spaceId;
    const current = history.location;
    const cleaned = clearWorkspaceDeepLinks(current.search);
    if (cleaned !== current.search) history.replace(`${current.pathname}${cleaned}${current.hash}`);
  }, [scope.spaceId, history]);
  // 普通身份即使显式深链到数据大盘，也直接回到运行概览，不展示无权死胡同；replace 避免后退循环。
  useEffect(() => {
    if (page !== 'dashboard' || showIntroduction || dashboardAccess !== 'denied') return;
    const current = history.location;
    history.replace(`${current.pathname}${workspaceNavigationSearch(current.search, 'runs')}${current.hash}`);
  }, [page, dashboardAccess, showIntroduction, history]);
  // Keep the real legacy controller intact for the independently owned dashboard.
  const dashboardController = {
    ...legacyWorkspace,
    navigate: context.navigate,
    setWorkflowId: selectWorkflow,
  };
  return (
    <div className={`task-escort-workspace task-escort-workspace-root${editorWorkspace ? ' task-escort-editor' : ''}`}>
      <section
        aria-label="工作流内容"
        tabIndex={-1}
        data-detail-focus-fallback
        className={`page-scroll${showIntroduction ? ' task-escort-introduction-page' : ''}`}
      >
        <WorkspaceHeader
          page={page}
          context={context}
          workflows={workflows}
          selectWorkflow={selectWorkflow}
          showIntroduction={showIntroduction}
          setProductNavigation={setProductNavigation}
        />
        {!showIntroduction && (
          <WorkspaceNavigation page={page} navigate={context.navigate} showDashboard={showDashboard} />
        )}
        <div className="content-area">
          {showIntroduction ? (
            <WorkspaceIntroduction context={context} workflows={workflows} />
          ) : (
            <div
              key={`${scope.key}:${page}`}
              id={`task-escort-panel-${page}`}
              role={page === 'dashboard' ? 'region' : 'tabpanel'}
              aria-labelledby={page === 'dashboard' ? undefined : `task-escort-tab-${page}`}
              aria-label={page === 'dashboard' ? '数据大盘' : undefined}
              tabIndex={0}
              className="workspace-panel"
            >
              {page === 'dashboard' ? (
                dashboardAccess === 'allowed' && context.ready ? (
                  <Dashboard demo={dashboardController} scope={scope} />
                ) : dashboardAccess === 'unknown' ? (
                  <div role="status" aria-label="数据大盘权限校验中" className="p-4 text-xs text-muted-foreground">
                    正在校验数据大盘查看权限…
                  </div>
                ) : null
              ) : !scope.ready && !context.loading && !context.error ? (
                <Empty
                  title="工作区尚未就绪"
                  description="请先加载当前用户身份，再读取可访问的工作流。"
                  action={
                    <Button variant="outline" onClick={context.refreshWorkflows}>
                      刷新工作流
                    </Button>
                  }
                />
              ) : (
                <WorkspaceViews page={page} context={context} workflows={workflows} />
              )}
            </div>
          )}
        </div>
      </section>
    </div>
  );
}
