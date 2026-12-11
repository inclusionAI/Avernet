import { getCapabilities } from '@/capabilities';
import { Button, Spin, Textarea } from '@/components/ui';
import type { WorkflowApprovalDetail } from '@/domain/workflowApproval';
import type { ApprovalWaitCard } from '@/domain/workflowWaitCards';
import { MarkdownRenderer } from '@tc-chat/ui/es/MarkdownRender';
import { useId, useState, type ChangeEvent } from 'react';
import { ApprovalCardDetails } from './ApprovalCardDetails';
import { useWorkflowApprovalCard } from './useWorkflowApprovalCard';
import { WorkflowCardError, WorkflowCardFrame } from './WorkflowCardFrame';

function identityHint(data: WorkflowApprovalDetail): { text: string; voted: boolean } {
  try {
    const result = getCapabilities().getHumanIdentity();
    const user = result.status === 'available' ? result.value : null;
    if (user) {
      const voted = data.approvedBy.includes(user.userId) || data.rejectedBy.includes(user.userId);
      return {
        voted,
        text: voted
          ? '当前登录身份已投票；请等待后端最终结果。'
          : data.approverIds.includes(user.userId)
          ? '当前登录身份在审批人名单中，实际权限仍由后端校验。'
          : '当前登录身份不在审批人名单中；实际权限由后端校验。',
      };
    }
  } catch {
    /* Identity is a display hint, never an authorization prerequisite. */
  }
  return { voted: false, text: '使用当前登录会话提交，实际审批权限由后端校验。' };
}

function statusPresentation(data: WorkflowApprovalDetail | null) {
  const status = data?.status ?? '';
  const display = data?.display;
  const labels: Record<string, string> = {
    pending: display?.pendingText || '待审批',
    approved: display?.approvedText || '已通过',
    rejected: display?.rejectedText || '已驳回',
    expired: '已过期',
    cancelled: '已取消',
  };
  const tone =
    status === 'pending' ? 'pending' : status === 'approved' ? 'success' : status === 'rejected' ? 'error' : 'muted';
  return { label: labels[status] || (status ? `状态：${status}` : '等待加载'), tone } as const;
}

export function ApprovalWorkflowCard({ card }: { card: ApprovalWaitCard }) {
  const controller = useWorkflowApprovalCard(card);
  const { data, loading, submitting, error, notice, voted } = controller;
  const [comment, setComment] = useState('');
  const noteId = useId();
  const presentation = statusPresentation(data);
  const hint = data ? identityHint(data) : null;
  const actionable = data?.status === 'pending' && !data.sections?.length;
  const locked = submitting || voted || hint?.voted;
  return (
    <WorkflowCardFrame
      title={data?.display?.title || data?.title || card.title}
      kind="approval"
      status={presentation.label}
      tone={presentation.tone}
    >
      {loading && !data ? <Spin tip="正在读取审批" className="py-4" /> : null}
      {data ? (
        <>
          {data.workflowTitle || data.display?.subtitle ? (
            <p className="text-xs text-muted-foreground">{data.display?.subtitle || data.workflowTitle}</p>
          ) : null}
          {data.message ? (
            <div className="break-words">
              <MarkdownRenderer content={data.message} />
            </div>
          ) : null}
          <ApprovalCardDetails data={data} />
          <div className="space-y-1 text-xs text-muted-foreground">
            <p>审批人：{data.approverIds.map((id, index) => data.approverNames[index] || id).join('、') || '未指定'}</p>
            <p>
              已同意 {data.approvedBy.length} / 已驳回 {data.rejectedBy.length}；规则：
              {data.approvalPolicy === 'all'
                ? '全员会签'
                : data.approvalPolicy === 'majority'
                ? '多数同意'
                : '任一同意'}
            </p>
            <p>{hint?.text}</p>
          </div>
          {actionable ? (
            <>
              <div className="space-y-1.5">
                <label htmlFor={noteId} className="text-xs font-medium">
                  审批意见（选填）
                </label>
                <Textarea
                  id={noteId}
                  value={comment}
                  disabled={locked}
                  maxLength={12000}
                  placeholder={data.display?.notePlaceholder || '补充审批意见（可选）'}
                  onChange={(event: ChangeEvent<HTMLTextAreaElement>) => setComment(event.target.value)}
                />
                <p className="text-xs text-muted-foreground">{comment.length}/12000</p>
              </div>
              <div className="flex flex-wrap gap-2">
                <Button
                  size="sm"
                  loading={submitting}
                  disabled={locked}
                  onClick={() => void controller.submit('approve', comment)}
                >
                  {data.display?.confirmLabel || '同意'}
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={locked}
                  onClick={() => void controller.submit('reject', comment)}
                >
                  {data.display?.rejectLabel || '拒绝'}
                </Button>
              </div>
            </>
          ) : null}
          <p className="text-xs text-muted-foreground">
            {data.display?.footer || '工作流审批'} · {card.nodeId}
          </p>
        </>
      ) : null}
      {notice ? (
        <p role="status" className="text-xs text-primary">
          {notice}
        </p>
      ) : null}
      {error ? (
        <div className="space-y-2">
          <WorkflowCardError message={error} />
          {!data ? (
            <Button size="sm" variant="outline" disabled={loading} onClick={controller.refresh}>
              重试读取审批
            </Button>
          ) : null}
        </div>
      ) : null}
    </WorkflowCardFrame>
  );
}
