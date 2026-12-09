import { Button } from '@/components/ui/Button';
import { Segmented } from '@/components/ui/Segmented';
import type { TaskEscortParityContext, TaskEscortWorkflowSummary } from '@/domain/taskEscortParity/types';
import type { PageId } from '@/domain/taskEscortWorkspace/types';
import { Plus, RefreshCw, Workflow } from 'lucide-react';
import { useEffect, useState } from 'react';
import { WorkflowCreationDialog } from './parity/WorkflowCreationDialog';
import { WorkspaceWorkflowPicker } from './parity/WorkspaceWorkflowPicker';

interface WorkspaceHeaderProps {
  page: PageId;
  context: TaskEscortParityContext;
  workflows: TaskEscortWorkflowSummary[];
  selectWorkflow: (id: string) => void;
  showIntroduction?: boolean;
  setProductNavigation?: (open: boolean) => void;
}

export function WorkspaceHeader({
  page,
  context,
  workflows,
  selectWorkflow,
  showIntroduction = false,
  setProductNavigation,
}: WorkspaceHeaderProps) {
  const workflow = context.workflow;
  const creationScope = JSON.stringify([context.scopeKey, context.userId]);
  const creationReady = (context.creationReady ?? context.ready) && !!context.userId?.trim();
  const [openScope, setOpenScope] = useState<string | null>(null);
  useEffect(() => setOpenScope(null), [creationScope, creationReady, showIntroduction]);
  // The independently rendered Dashboard retains its own h1 and authorization controls.
  const Title = page === 'dashboard' && context.ready && !showIntroduction ? 'p' : 'h1';
  return (
    <>
      <header className="workspace-page-header">
        <div className="workspace-page-title">
          <Title>任务护航</Title>
          <p className="workspace-page-description">围绕工作流的每一次执行，完成「观测 → 诊断 → 优化 → 验证」</p>
        </div>
        <div className="workspace-context-actions">
          {setProductNavigation && (
            <Segmented
              aria-label="任务护航视图"
              value={showIntroduction ? 'productNavigation' : 'workspace'}
              options={[
                { value: 'productNavigation', label: '产品导航' },
                {
                  value: 'workspace',
                  label: '工作区',
                  disabledReason: showIntroduction && !workflow ? '创建工作流后即可进入工作区' : undefined,
                },
              ]}
              onChange={(value) => setProductNavigation(value === 'productNavigation')}
            />
          )}
          {!showIntroduction && (
            <>
              <Button
                size="sm"
                disabled={!creationReady}
                onClick={() => setOpenScope(creationScope)}
                aria-describedby={!creationReady ? 'workspace-create-unavailable' : undefined}
              >
                <Plus size={14} aria-hidden />
                新建工作流
              </Button>
              <Button variant="outline" size="sm" disabled={context.loading} onClick={context.refreshWorkflows}>
                <RefreshCw size={14} aria-hidden />
                刷新数据
              </Button>
              {!creationReady && (
                <p id="workspace-create-unavailable" className="workspace-create-unavailable">
                  请先加载当前用户身份后再新建工作流。
                </p>
              )}
            </>
          )}
        </div>
      </header>
      {!showIntroduction && (
        <section className="workspace-context-header" aria-label="当前工作流">
          <div className="workspace-current-workflow">
            <span className="workspace-workflow-icon">
              <Workflow size={18} aria-hidden />
            </span>
            <div className="workspace-workflow-identity">
              <WorkspaceWorkflowPicker
                workflows={workflows}
                selected={workflow}
                onSelect={selectWorkflow}
                loading={context.loading}
              />
              {workflow && <p className="workspace-workflow-id">{workflow.id}</p>}
            </div>
          </div>
          {workflow && (
            <div className="workspace-metadata">
              {workflow.ownerId && (
                <span>
                  负责人 <span className="font-mono">{workflow.ownerId}</span>
                </span>
              )}
              <span>{workflow.runCount === null ? '运行次数未知' : `${workflow.runCount} 次运行`}</span>
              <span>{workflow.lastStatus ?? '最近状态未知'}</span>
            </div>
          )}
        </section>
      )}
      {!showIntroduction && creationReady && openScope === creationScope && (
        <WorkflowCreationDialog key={creationScope} context={context} workflows={workflows} onClose={() => setOpenScope(null)} />
      )}
    </>
  );
}
