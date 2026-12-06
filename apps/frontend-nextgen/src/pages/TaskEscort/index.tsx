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
  // Global approvals use identity readiness only, never the selected workflow collection.
  const showProductIntroduction = page === 'workbench' ? context.query.productNavigation === '1' : showIntroduction;
  const editorWorkspace = page === 'editor' && !showProductIntroduction;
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
        className={`page-scroll${showProductIntroduction ? ' task-escort-introduction-page' : ''}`}
      >
        {page === 'workbench' ? (
          <header className="workspace-page-header">
            <div className="workspace-page-title">
              <h1>任务护航</h1>
              <p className="workspace-page-description">全局审批 · 不受当前工作流选择影响</p>
            </div>
            <Button variant="outline" size="sm" onClick={() => setProductNavigation(!showProductIntroduction)}>
              {showProductIntroduction ? '工作区' : '产品导航'}
            </Button>
          </header>
        ) : (
          <WorkspaceHeader
            page={page}
            context={context}
            workflows={workflows}
            selectWorkflow={selectWorkflow}
            showIntroduction={showProductIntroduction}
            setProductNavigation={setProductNavigation}
          />
        )}
        {!showProductIntroduction && <WorkspaceNavigation page={page} navigate={context.navigate} />}
        <div className="content-area">
          {showProductIntroduction ? (
            <WorkspaceIntroduction context={context} />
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
              {page === 'workbench' ? (
                <WorkspaceViews page={page} context={context} scope={scope} />
              ) : page === 'dashboard' && context.ready ? (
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
                <WorkspaceViews page={page} context={context} scope={scope} />
              )}
            </div>
          )}
        </div>
      </section>
    </div>
  );
}
