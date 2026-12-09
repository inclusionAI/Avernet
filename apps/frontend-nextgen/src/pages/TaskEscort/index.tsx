import { Button, Empty } from '@/components/ui';
import { useTaskEscortWorkspaceContext } from '@/hooks/taskEscortParity/useTaskEscortWorkspaceContext';
import { useTaskEscortWorkspaceScope } from '@/hooks/taskEscortWorkspace/useTaskEscortWorkspaceScope';
import { useTaskEscortWorkspace } from '@/hooks/useTaskEscortWorkspace';
import { Dashboard } from './Dashboard';
import { WorkspaceNavigation } from './Navigation';
import { WorkspaceHeader } from './WorkspaceHeader';
import { WorkspaceIntroduction } from './WorkspaceIntroduction';
import { WorkspaceViews } from './parity/WorkspaceViews';
import './styles.css';

export default function TaskEscortPage() {
  const scope = useTaskEscortWorkspaceScope();
  const legacyWorkspace = useTaskEscortWorkspace(scope.key, { ...scope, loadWorkspace: false });
  const { context, page, workflows, selectWorkflow, showIntroduction, setProductNavigation } =
    useTaskEscortWorkspaceContext(scope);
  const editorWorkspace = page === 'editor' && !showIntroduction;
  // Keep the real legacy controller intact for the independently owned dashboard.
  const dashboardController = {
    ...legacyWorkspace,
    navigate: context.navigate,
    setWorkflowId: selectWorkflow,
  };
  return (
    <div className={`task-escort-workspace task-escort-workspace-root${editorWorkspace ? ' task-escort-editor' : ''}`}>
      <section
        aria-label="任务护航内容"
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
        {!showIntroduction && <WorkspaceNavigation page={page} navigate={context.navigate} />}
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
              {page === 'dashboard' && context.ready ? (
                <Dashboard demo={dashboardController} scope={scope} />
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
