import { Empty } from '@/components/ui/Empty';
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { useManagementMutation } from '@/hooks/taskEscortParity/useManagementMutation';
import { useTaskEscortManagement } from '@/hooks/taskEscortParity/useTaskEscortManagement';
import { managementWrites } from '@/services/taskEscortParity/managementWrites';
import { toast } from 'sonner';
import { ManagementHistory } from './ManagementHistory';
import { ConfirmManagementWrite, ManagementWriteFeedback, ReadState } from './ManagementPrimitives';
import { ManagementSettings } from './ManagementSettings';

function ManagementContent({ context }: { context: TaskEscortParityContext }) {
  const { access, history, canEdit } = useTaskEscortManagement(context);
  const write = useManagementMutation(context);
  if (!context.ready || !context.userId || !context.workflowId)
    return <Empty compact title="请选择可访问的工作流并确认登录身份" />;
  return (
    <div className="min-w-0 space-y-4 text-xs text-foreground">
      <ReadState resource={access} />
      {access.data?.canView === false && <Empty compact title="当前账号无权查看此工作流" />}
      {access.data?.canView === true && (
        <>
          <ManagementHistory context={context} resource={history} canEdit={canEdit} />
          {canEdit ? (
            <ManagementSettings context={context} />
          ) : (
            <p className="rounded-lg border border-border bg-muted p-4 text-muted-foreground">
              当前账号拥有查看权限；配置、回滚和删除需要工作流编辑权限。
            </p>
          )}
          {canEdit && (
            <details className="rounded-xl border border-border bg-card">
              <summary className="cursor-pointer p-4 font-medium">高级操作</summary>
              <div className="space-y-3 border-t border-border p-4">
                <p>此处仅可删除未部署且未关联 Pack 的工作流。已部署或关联 Pack 的工作流必须先走正式下线流程。</p>
                <ConfirmManagementWrite
                  label="删除工作流"
                  description={`将删除「${context.workflow?.title ?? context.workflowId}」（${
                    context.workflowId
                  }）及其权限、命令、通知和回调配置。仅未部署且未关联 Pack 的工作流可删除；不会删除历史运行。`}
                  destructive
                  pending={write.pending}
                  confirm={() =>
                    void write.run(
                      (signal) => managementWrites.deleteWorkflow(context.workflowId, context.userId!, signal),
                      '工作流已删除',
                      () => {
                        toast.success('工作流已删除');
                        context.navigate('runs', { workflowId: undefined, runId: undefined, approvalId: undefined });
                        context.refreshWorkflows();
                      },
                    )
                  }
                />
                <ManagementWriteFeedback {...write} />
              </div>
            </details>
          )}
        </>
      )}
    </div>
  );
}
export function ManagementPage({ context }: { context: TaskEscortParityContext }) {
  // Remount nested selections on every actor/workflow/space boundary, not just after an effect.
  return (
    <ManagementContent
      key={`${context.scopeKey}:${context.userId}:${context.workflowId}:${context.ready}`}
      context={context}
    />
  );
}
export default ManagementPage;
