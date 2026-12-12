import type { ApprovalDetail } from '@/domain/approvalWorkbench';
import type { ReactNode } from 'react';
import {
  ApprovalPeople,
  ApprovalSection,
  ApprovalSnapshot,
  ApprovalStatus,
  approvalTime,
} from './ApprovalWorkbenchFields';

export function ApprovalWorkbenchDetailBody({
  detail,
  subtitle,
  canAct,
  children,
}: {
  detail: ApprovalDetail;
  subtitle?: string;
  canAct: boolean;
  children: ReactNode;
}) {
  return (
    <>
      <div className="space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          <ApprovalStatus status={detail.taskStatus} />
          <span className="text-xs text-muted-foreground">{subtitle}</span>
        </div>
        <h3 className="text-base font-semibold">{detail.workflowTitle || '工作流名称未记录'}</h3>
        <p className="whitespace-pre-wrap break-words text-sm leading-6">{detail.message ?? '审批内容未记录'}</p>
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-xs">
          <dt className="text-muted-foreground">工作流 ID</dt>
          <dd className="break-all font-mono">{detail.workflowId}</dd>
          <dt className="text-muted-foreground">运行 ID</dt>
          <dd className="break-all font-mono">{detail.flowId}</dd>
          <dt className="text-muted-foreground">节点 ID</dt>
          <dd className="break-all font-mono">{detail.nodeId}</dd>
        </dl>
      </div>
      {detail.cardFields.length > 0 && (
        <ApprovalSection title="审批内容">
          <dl className="space-y-3">
            {detail.cardFields.map((field, index) => (
              <div key={index}>
                <dt className="mb-1 text-xs text-muted-foreground">{field.label}</dt>
                <dd className="whitespace-pre-wrap break-words text-sm leading-6">{field.value}</dd>
              </div>
            ))}
          </dl>
        </ApprovalSection>
      )}
      <ApprovalSection title="人员与审批策略">
        <dl className="space-y-4 text-xs">
          <div>
            <dt className="mb-2 text-muted-foreground">审批人及已记录决定</dt>
            <dd>
              <ApprovalPeople
                ids={detail.approverIds}
                names={detail.approverNames}
                approvedBy={detail.approvedBy}
                rejectedBy={detail.rejectedBy}
              />
            </dd>
          </div>
          <div>
            <dt className="mb-2 text-muted-foreground">通知人</dt>
            <dd>
              <ApprovalPeople ids={detail.notificationIds} names={detail.notificationNames} />
            </dd>
          </div>
          <div className="flex justify-between gap-3">
            <dt className="text-muted-foreground">审批策略</dt>
            <dd>
              {detail.approvalPolicy === 'all'
                ? '任一驳回即终止，全部同意通过'
                : detail.approvalPolicy === 'any'
                ? '首个有效决定生效'
                : detail.approvalPolicy === 'majority'
                ? '多数同意通过；任一驳回即终止'
                : detail.approvalPolicy}
            </dd>
          </div>
          <div className="flex justify-between gap-3">
            <dt className="text-muted-foreground">创建时间</dt>
            <dd>{approvalTime(detail.createdAt)}</dd>
          </div>
          {detail.resolvedAt !== null && (
            <div className="flex justify-between gap-3">
              <dt className="text-muted-foreground">处理时间</dt>
              <dd>{approvalTime(detail.resolvedAt)}</dd>
            </div>
          )}
        </dl>
      </ApprovalSection>
      <ApprovalSection title="审批卡创建时采集的输入快照">
        <p className="text-xs leading-5 text-muted-foreground">
          仅展示已保存且当前有权查看的快照，不补全为当前运行输入。
        </p>
        <ApprovalSnapshot label="运行参数" value={detail.paramsJson} />
        <ApprovalSnapshot label="工作流输入" value={detail.inputJson} />
        {detail.inputSnapshotAt !== null && (
          <p className="text-xs text-muted-foreground">采集于 {approvalTime(detail.inputSnapshotAt)}</p>
        )}
      </ApprovalSection>
      {children}
      <ApprovalSection title="卡片意见（最后非空意见）">
        <p className="whitespace-pre-wrap break-words text-sm leading-6">{detail.note ?? detail.comment ?? '未记录'}</p>
      </ApprovalSection>
      {detail.detail && (
        <ApprovalSection title="已记录的结构化处理详情">
          <pre className="approval-workbench-json max-h-96 overflow-auto rounded-lg bg-muted p-3 text-xs leading-5">
            {JSON.stringify(detail.detail, null, 2)}
          </pre>
        </ApprovalSection>
      )}
      {!canAct && (
        <p className="rounded-lg bg-muted p-3 text-xs leading-5 text-muted-foreground">
          当前审批为只读。查看权限、管理员查询范围和审批操作权限相互独立。
        </p>
      )}
    </>
  );
}
