// 工单详情抽屉：头部 Tag + 已读 Tag + 时间 + 标题；正文 content；
// 详情 contentRaw（结构化对象）走 JsonBlock（着色 + 复制 + 展开/收起，key=itemId 重置折叠态），
// 纯文本 content 原样展示；content 内含 session_url 时，正文下方渲染「打开会话」外链按钮（新标签页打开）；
// 审批类附加 申请人/申请理由/审批人/审批意见/审批时间；通知类底部已读提示。
// Footer 关闭 + 下一条未读(仅通知)；审批类待处理且可审批时提供 同意(primary)/驳回(outline+理由弹窗) 操作，
// 与列表行按钮同为「同意 main / 驳回次于」样式；操作成功(回调返回 !== false)后关闭抽屉，失败留在详情页。
import { Button, Drawer, DrawerContent, DrawerHeader, DrawerTitle, Modal, ModalContent, ModalFooter, ModalHeader, ModalTitle, Skeleton, Textarea } from '@/components/ui';
import type { WorkOrder } from '@/domain/admin/models';
import { workOrderService } from '@/services/admin/workOrderService';
import { formatAbsoluteTime } from '@/utils/format';
import { ExternalLink } from 'lucide-react';
import { useState } from 'react';
import { Tag } from '../Tag';
import { WorkOrderCategoryTag } from '../WorkOrderCategoryTag';
import { JsonBlock } from './JsonBlock';

export interface WorkOrderDetailDrawerProps {
  detail: WorkOrder | null;
  open: boolean;
  loading: boolean;
  nextUnread?: WorkOrder;
  onClose: () => void;
  onNextUnread: () => void;
  // 审批操作回调（通知中心容器注入 useWorkOrders 的 approve/reject）；未注入（只读场景）时不渲染操作按钮。
  onApprove?: (workOrderId: number | string) => void | Promise<boolean | void>;
  onReject?: (workOrderId: number | string, remark: string) => void | Promise<boolean | void>;
}

export function WorkOrderDetailDrawer({
  detail,
  open,
  loading,
  nextUnread,
  onClose,
  onNextUnread,
  onApprove,
  onReject,
}: WorkOrderDetailDrawerProps) {
  const [rejectOpen, setRejectOpen] = useState(false);
  const [remark, setRemark] = useState('');
  const [submitting, setSubmitting] = useState(false);

  // 待处理且当前用户有审批权限（PENDING + can_approve），且容器注入了操作回调，才有详情页按钮。
  const actionable =
    !!detail &&
    detail.itemType === 'APPROVAL' &&
    !!onApprove &&
    !!onReject &&
    workOrderService.canApprove(detail).ok;

  // 同意：成功（返回 !== false）后关闭抽屉；失败留在详情页，错误 toast 由 approve 链路统一弹出。
  const submitApprove = async () => {
    if (!detail || !onApprove || submitting) return;
    setSubmitting(true);
    try {
      const ok = await onApprove(detail.workOrderId);
      if (ok !== false) onClose();
    } finally {
      setSubmitting(false);
    }
  };

  // 驳回：理由必填（后端 reject 非空否则 422），确认后同列表行交互，成功关闭弹窗 + 抽屉。
  const submitReject = async () => {
    const text = remark.trim();
    if (!detail || !onReject || !text || submitting) return;
    setSubmitting(true);
    try {
      const ok = await onReject(detail.workOrderId, text);
      if (ok !== false) {
        setRejectOpen(false);
        setRemark('');
        onClose();
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Drawer open={open} onOpenChange={(o) => !o && onClose()}>
      <DrawerContent side="right" size="md" className="w-[480px]">
        <DrawerHeader>
          {detail && (
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <WorkOrderCategoryTag workOrder={detail} />
                {detail.isRead && <Tag>已查看</Tag>}
              </div>
              <span className="text-xs text-muted-foreground">
                {detail.gmtModified ? formatAbsoluteTime(detail.gmtModified) : ''}
              </span>
            </div>
          )}
          <DrawerTitle className="text-lg font-semibold text-foreground">{detail?.title ?? '工单详情'}</DrawerTitle>
        </DrawerHeader>
        {loading ? (
          <Skeleton.Line />
        ) : (
          <>
            {detail?.contentRaw ? (
              <JsonBlock key={detail.itemId} raw={detail.contentRaw} />
            ) : detail?.content ? (
              <div className="whitespace-pre-wrap break-words rounded-lg bg-muted/60 p-4 text-xs leading-relaxed text-foreground">
                {detail.content}
              </div>
            ) : (
              <div className="rounded-lg bg-muted/60 p-4 text-xs text-muted-foreground">（暂无内容）</div>
            )}
            {detail?.sessionUrl ? (
              <div className="mt-3">
                <Button asChild variant="outline" size="sm">
                  <a href={detail.sessionUrl} target="_blank" rel="noopener noreferrer">
                    <ExternalLink aria-hidden className="size-3.5" />
                    打开会话
                  </a>
                </Button>
              </div>
            ) : null}
            {/* bot-public-risk-check：BOT_PUBLIC_RISK 通知的检测工单外链按钮（spec「通知详情外链按钮」）。 */}
            {detail?.detailUrl ? (
              <div className="mt-3">
                <Button asChild variant="outline" size="sm">
                  <a href={detail.detailUrl} target="_blank" rel="noopener noreferrer">
                    <ExternalLink aria-hidden className="size-3.5" />
                    查看检测工单
                  </a>
                </Button>
              </div>
            ) : null}
            {detail?.itemType === 'APPROVAL' ? (
              <dl className="mt-4 grid grid-cols-[80px_1fr] gap-x-3 gap-y-2 text-xs">
                {detail.applicantName || detail.applicantUserId ? (
                  <>
                    <dt className="text-muted-foreground">申请人</dt>
                    <dd className="m-0 text-foreground">{detail.applicantName ?? detail.applicantUserId}</dd>
                  </>
                ) : null}
                {detail.applicantActorId ? (
                  <>
                    <dt className="text-muted-foreground">发起人标识</dt>
                    <dd className="m-0 text-foreground">{detail.applicantActorId}</dd>
                  </>
                ) : null}
                {detail.targetBotName || detail.targetBotId ? (
                  <>
                    <dt className="text-muted-foreground">被申请 Bot</dt>
                    <dd className="m-0 text-foreground">
                      {detail.targetBotName ?? detail.targetBotId}
                      {detail.targetBotName && detail.targetBotId ? (
                        <span className="text-muted-foreground">（{detail.targetBotId}）</span>
                      ) : null}
                    </dd>
                  </>
                ) : null}
                {detail.targetOwnerName || detail.targetOwnerUserId ? (
                  <>
                    <dt className="text-muted-foreground">Bot 归属</dt>
                    <dd className="m-0 text-foreground">
                      {detail.targetOwnerName ?? detail.targetOwnerUserId}
                      {detail.targetOwnerName && detail.targetOwnerUserId ? (
                        <span className="text-muted-foreground">（账号 {detail.targetOwnerUserId}）</span>
                      ) : null}
                    </dd>
                  </>
                ) : null}
                {detail.applyReason ? (
                  <>
                    <dt className="text-muted-foreground">申请理由</dt>
                    <dd className="m-0 text-foreground">{detail.applyReason}</dd>
                  </>
                ) : null}
                {detail.reviewerUserName || detail.reviewerUserId ? (
                  <>
                    <dt className="text-muted-foreground">审批人</dt>
                    <dd className="m-0 text-foreground">{detail.reviewerUserName ?? detail.reviewerUserId}</dd>
                  </>
                ) : null}
                {detail.reviewRemark ? (
                  <>
                    <dt className="text-muted-foreground">审批意见</dt>
                    <dd className="m-0 text-foreground">{detail.reviewRemark}</dd>
                  </>
                ) : null}
                {detail.reviewedAt ? (
                  <>
                    <dt className="text-muted-foreground">审批时间</dt>
                    <dd className="m-0 text-foreground">{formatAbsoluteTime(detail.reviewedAt)}</dd>
                  </>
                ) : null}
              </dl>
            ) : (
              <p className="mt-4 text-xs text-muted-foreground">
                {detail?.isRead ? '此通知已标记为已读' : '此通知尚未阅读，标记已读后将移动到「已处理」'}
              </p>
            )}
          </>
        )}
        <div className="mt-6 flex items-center justify-end gap-2 border-t border-divider pt-4">
          <Button size="sm" variant="ghost" onClick={onClose}>
            关闭
          </Button>
          {nextUnread && detail?.itemType !== 'APPROVAL' && (
            <Button size="sm" variant="secondary" onClick={onNextUnread}>
              下一条未读
            </Button>
          )}
          {actionable ? (
            <>
              <Button
                size="sm"
                variant="outline"
                disabled={submitting}
                onClick={() => setRejectOpen(true)}
              >
                驳回
              </Button>
              <Button
                size="sm"
                variant="primary"
                loading={submitting}
                onClick={() => void submitApprove()}
              >
                同意
              </Button>
            </>
          ) : null}
        </div>
      </DrawerContent>

      {/* 驳回弹窗：收集 review_remark（后端 reject 必填非空 max512），交互与列表行 WorkOrderCard 保持一致 */}
      {detail ? (
        <Modal open={rejectOpen} onOpenChange={(o) => !submitting && setRejectOpen(o)}>
          <ModalContent size="md" className="max-w-[480px]">
            <ModalHeader>
              <ModalTitle>驳回工单</ModalTitle>
            </ModalHeader>
            <div className="space-y-2 py-2">
              <div className="flex items-center justify-between">
                <label className="text-xs text-muted-foreground">驳回理由（必填）</label>
                <span className="text-xs text-muted-foreground tabular-nums">{remark.length}/512</span>
              </div>
              <Textarea
                placeholder="请填写驳回理由，将告知申请人"
                value={remark}
                onChange={(e) => setRemark(e.target.value)}
                rows={3}
                maxLength={512}
                autoFocus
              />
              <p className="m-0 truncate text-xs text-muted-foreground">工单：{detail.title}</p>
            </div>
            <ModalFooter>
              <Button variant="ghost" onClick={() => setRejectOpen(false)} disabled={submitting}>
                取消
              </Button>
              <Button variant="destructive" onClick={() => void submitReject()} disabled={!remark.trim() || submitting}>
                {submitting ? '处理中…' : '确认驳回'}
              </Button>
            </ModalFooter>
          </ModalContent>
        </Modal>
      ) : null}
    </Drawer>
  );
}

export default WorkOrderDetailDrawer;
