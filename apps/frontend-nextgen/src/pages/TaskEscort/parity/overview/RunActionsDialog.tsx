import { Button } from '@/components/ui/Button';
import { Modal, ModalContent, ModalDescription, ModalFooter, ModalHeader, ModalTitle } from '@/components/ui/Modal';
import type { TaskEscortParityContext } from '@/domain/taskEscortParity/types';
import { useRunActionResources } from '@/hooks/taskEscortParity/useRunActionResources';
import type { RunActionsState } from '@/hooks/taskEscortParity/useRunActions';
import { useDetailFocusRestore } from '@/hooks/taskEscortWorkspace/useDetailFocus';
import { ApprovalWorkbenchDetail } from '@/pages/TaskEscort/ApprovalWorkbenchDetail';
import { useState } from 'react';
import { ReadFeedback } from './OverviewShared';
import { RunActionsDiagnosis } from './RunActionsDiagnosis';
import { RunActionsAnalysis } from './RunActionsAnalysis';
import { RunActionsApprovals } from './RunActionsApprovals';
import { runActionLabels } from './RunActionsBar';

/** One active dialog per workspace. Its resources unmount on close or any identity/run transition. */
export function RunActionsDialog({ context, actions }: { context: TaskEscortParityContext; actions: RunActionsState }) {
  const selection = actions.selection!;
  const resources = useRunActionResources(context, selection.run.id, selection.kind);
  const focus = useDetailFocusRestore();
  const [approvalId, setApprovalId] = useState<number | null>(null);
  const capability = resources.capabilities.data;
  const canDispatch = selection.kind === 'delete' ? capability?.canDelete === true : capability?.canRerun === true;
  const simple = selection.kind === 'delete' || selection.kind === 'rerun';
  const disabled = actions.pending || !!actions.attempt?.locked || capability?.canView !== true || !canDispatch || !!resources.capabilities.error || resources.capabilities.loading;
  return (
    <>
      <Modal open={approvalId === null} onOpenChange={(open) => { if (!open) actions.close(); }}>
        <ModalContent size="lg" showClose={!actions.pending} closeLabel="关闭运行操作" {...focus}
          onEscapeKeyDown={(event) => { if (actions.pending) event.preventDefault(); }}
          onPointerDownOutside={(event) => { if (actions.pending) event.preventDefault(); }}>
          <ModalHeader>
            <ModalTitle>{selection.kind === 'repair' ? '自动修复 · 诊断与修复审阅' : `${runActionLabels[selection.kind]}运行`}</ModalTitle>
            <ModalDescription>工作流 {context.workflowId} · Run {selection.run.id}{selection.run.botId ? ` · 发起 Bot ${selection.run.botId}` : ''}</ModalDescription>
          </ModalHeader>
          <ReadFeedback state={resources.capabilities} label="操作权限" />
          {actions.attempt?.error && <p role="alert" className="text-xs text-destructive">{actions.attempt.error}</p>}
          {actions.attempt?.message && <p role="status" className="rounded-lg border border-border bg-muted p-3 text-xs text-muted-foreground">{actions.attempt.message}</p>}
          {simple ? (
            <div className="space-y-3 text-sm">
              <p>{selection.kind === 'rerun' ? '重跑将重新执行整个工作流，可能重复已有业务操作。使用服务端保存的原始启动信息和发起 Bot，不从页面重建参数。' : '删除此运行及其关联记录不可撤销。请确认 Run ID；服务端会再次核验管理员权限和运行约束。'}</p>
              {capability && !canDispatch && <p className="text-xs text-muted-foreground">{capability.reasons[selection.kind] || '当前会话没有执行此操作的权限。'}</p>}
              <ModalFooter>
                <Button variant="outline" disabled={actions.pending} onClick={actions.close}>取消</Button>
                <Button variant={selection.kind === 'delete' ? 'destructive' : 'default'} disabled={disabled} onClick={() => void actions.dispatch()}>
                  {actions.pending ? '处理中…' : selection.kind === 'delete' ? '确认删除运行' : '确认重跑整个工作流'}
                </Button>
              </ModalFooter>
            </div>
          ) : selection.kind === 'approval' ? <RunActionsApprovals resources={resources} onSelect={setApprovalId} /> : selection.kind === 'repair' ? <RunActionsDiagnosis context={context} actions={actions} resources={resources} /> : <RunActionsAnalysis context={context} actions={actions} resources={resources} />}
          {!simple && <ModalFooter><Button variant="outline" disabled={actions.pending} onClick={actions.close}>关闭</Button></ModalFooter>}
        </ModalContent>
      </Modal>
      {approvalId !== null && <ApprovalWorkbenchDetail key={`${selection.run.id}:${approvalId}`} scope={{ key: context.scopeKey, userId: context.userId, workflowId: context.workflowId, flowId: selection.run.id, ready: context.ready }} id={approvalId} onClose={() => setApprovalId(null)} onResolved={async () => { resources.approvals.refresh(); await actions.refresh(); }} />}
    </>
  );
}
