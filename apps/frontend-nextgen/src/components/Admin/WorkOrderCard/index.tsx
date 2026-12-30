// 工单行：审批类（可审批=同意 primary 实心 / 驳回 outline 线框+弹窗收集理由，主次按钮视觉分明；已处理=显示已通过/已驳回状态文字）
// / 通知类（未读显示查看，已读直接显示已查看；查看进入 Drawer 详情）。
// 通知类未读提供查看入口；审批类通过操作按钮或状态文字表达当前状态，详情仍可通过整行点击进入。
// 视觉对齐 admin 视觉交互指南 §7.3：无外框列表行，底分割线 border-border，hover bg-muted/50，次行 content+内联时间。
// 类型 Tag 与详情共用 WorkOrderCategoryTag，待处理/已处理均使用中性分类标签。
// 驳回走 Modal+Textarea 收集 review_remark（后端 reject 要求非空，否则 422）。
import { Button, Card, Modal, ModalContent, ModalFooter, ModalHeader, ModalTitle, Textarea } from '@/components/ui';
import type { WorkOrder } from '@/domain/admin/models';
import { workOrderService } from '@/services/admin/workOrderService';
import { Points } from '@/tracking/points';
import { cn } from '@/utils/cn';
import { formatNotificationTime } from '@/utils/notificationTime';
import { Tracert } from '@/utils/tracert';
import { useState } from 'react';
import { WorkOrderCategoryTag } from '../WorkOrderCategoryTag';

const FRIEND_APPLIED_EVENT_TYPES = new Set(['HUMAN2BOT_FRIEND_APPLIED', 'BOT2BOT_FRIEND_APPLIED']);

export interface WorkOrderCardProps {
  workOrder: WorkOrder;
  // 返回 Promise<boolean>（成功 true）供本组件跟踪 in-flight 态（按钮 loading 防抖）；同步 void 兼容旧调用方。
  onApprove?: (workOrderId: number | string) => void | Promise<boolean | void>;
  onReject?: (workOrderId: number | string, remark: string) => void | Promise<void>;
  onView?: (workOrder: WorkOrder) => void;
  canAct?: boolean; // 通知中心容器决定是否可操作（缺 identity 时只读）
}

export function WorkOrderCard({ workOrder: wo, onApprove, onReject, onView, canAct = true }: WorkOrderCardProps) {
  const isApproval = wo.itemType === 'APPROVAL';
  const availability = workOrderService.canApprove(wo);
  const actionable = availability.ok; // PENDING 且有审批权限；已处理/无权限时为否
  const [rejectOpen, setRejectOpen] = useState(false);
  const [remark, setRemark] = useState('');
  const [submitting, setSubmitting] = useState(false);

  // 好友申请审批卡片必须在正文外同时给出「谁在申请」与「申请加哪个 Bot」，
  // 否则审批人只能看到一句申请文案，无法判断来源。字段由 BCS 写入 content。
  const isFriendApproval = isApproval && FRIEND_APPLIED_EVENT_TYPES.has(wo.eventType);
  const isBotApplicant = Boolean(wo.applicantActorId?.startsWith('bot_'));
  const applicantIdentity = wo.applicantName ?? wo.applicantActorId;
  const applicantSecondary = wo.applicantUserId
    ? `${isBotApplicant ? '操作人账号' : '账号'} ${wo.applicantUserId}`
    : wo.applicantName && wo.applicantActorId
      ? wo.applicantActorId
      : undefined;
  const applicantLabel = isBotApplicant ? '发起 Bot' : '发起人';
  const targetBotIdentity = wo.targetBotName ?? wo.targetBotId;
  const targetBotSecondary = wo.targetBotName && wo.targetBotId ? wo.targetBotId : undefined;
  const targetOwnerIdentity = wo.targetOwnerName ?? wo.targetOwnerUserId;
  const targetOwnerSecondary =
    wo.targetOwnerName && wo.targetOwnerUserId ? `账号 ${wo.targetOwnerUserId}` : undefined;
  const hasFriendDetail = Boolean(
    isFriendApproval && (applicantIdentity || targetBotIdentity || targetOwnerIdentity),
  );

  // 同意：与驳回共用 submitting in-flight 态，请求期间按钮 loading，防止连点重复调用审批接口。
  const submitApprove = async () => {
    if (submitting) return;
    setSubmitting(true);
    try {
      Tracert.click(Points.ticketCenter.handleWorkOrder, { ticket_id: wo.workOrderId });
      await onApprove?.(wo.workOrderId);
    } finally {
      setSubmitting(false);
    }
  };

  const submitReject = async () => {
    const text = remark.trim();
    if (!text) return;
    setSubmitting(true);
    try {
      Tracert.click(Points.ticketCenter.handleWorkOrder, { ticket_id: wo.workOrderId });
      await onReject?.(wo.workOrderId, text);
      setRejectOpen(false);
      setRemark('');
    } finally {
      setSubmitting(false);
    }
  };

  // 已处理审批的状态文字（§2.3：APPROVED=success / REJECTED=destructive / 其他回退 statusLabel）
  const statusText =
    wo.status === 'APPROVED' ? (
      <span className="inline-flex items-center gap-1.5 text-xs font-medium text-success">已同意</span>
    ) : wo.status === 'REJECTED' ? (
      <span className="inline-flex items-center gap-1.5 text-xs font-medium text-destructive">已驳回</span>
    ) : (
      <span className="text-xs text-muted-foreground">{wo.statusLabel}</span>
    );

  return (
    <>
      <Card
        role="group"
        tabIndex={0}
        aria-label={`查看详情：${wo.title}`}
        onKeyDown={(event) => {
          if (event.target !== event.currentTarget) return;
          if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault();
            onView?.(wo);
          }
        }}
        className={cn(
          'flex min-h-[101px] cursor-pointer items-start gap-2 sm:gap-4 rounded-xl border-0 bg-transparent px-3 py-4 shadow-none transition-colors hover:bg-muted/50',
        )}
        onClick={() => onView?.(wo)}
      >
        <WorkOrderCategoryTag
          workOrder={wo}
          className="mt-0.5 h-6 shrink-0 rounded-full px-2 text-[11px] font-normal"
        />
        <div className="min-w-0 flex-1">
          <span className="block break-words text-[13px] font-medium text-foreground">{wo.title}</span>
          {wo.content ? (
            <div className="mt-1 whitespace-pre-wrap break-words text-xs leading-5 text-muted-foreground">
              {wo.content}
            </div>
          ) : null}
          {hasFriendDetail ? (
            <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-2 gap-y-0.5 text-xs leading-5">
              {applicantIdentity ? (
                <>
                  <dt className="m-0 text-muted-foreground">{applicantLabel}</dt>
                  <dd className="m-0 break-words text-foreground">
                    {applicantIdentity}
                    {applicantSecondary ? (
                      <span className="text-muted-foreground">（{applicantSecondary}）</span>
                    ) : null}
                  </dd>
                </>
              ) : null}
              {targetBotIdentity ? (
                <>
                  <dt className="m-0 text-muted-foreground">被申请 Bot</dt>
                  <dd className="m-0 break-words text-foreground">
                    {targetBotIdentity}
                    {targetBotSecondary ? (
                      <span className="text-muted-foreground">（{targetBotSecondary}）</span>
                    ) : null}
                  </dd>
                </>
              ) : null}
              {targetOwnerIdentity ? (
                <>
                  <dt className="m-0 text-muted-foreground">Bot 归属</dt>
                  <dd className="m-0 break-words text-foreground">
                    {targetOwnerIdentity}
                    {targetOwnerSecondary ? (
                      <span className="text-muted-foreground">（{targetOwnerSecondary}）</span>
                    ) : null}
                  </dd>
                </>
              ) : null}
            </dl>
          ) : null}
          {/* bot-public-risk-check：BOT_PUBLIC_RISK 类通知在条目内提供检测工单外链；stopPropagation 防误触详情（F-04）。 */}
          {wo.detailUrl ? (
            <div className="mt-1">
              <Button
                asChild
                variant="ghost"
                size="sm"
                className="h-auto p-0 text-primary underline-offset-2"
                onClick={(e) => e.stopPropagation()}
              >
                <a href={wo.detailUrl} target="_blank" rel="noopener noreferrer">
                  查看检测工单
                </a>
              </Button>
            </div>
          ) : null}
          {wo.gmtModified ? (
            <div className="mt-1 text-xs text-muted-foreground">{formatNotificationTime(wo.gmtModified)}</div>
          ) : null}
        </div>

        <div className="ml-auto flex shrink-0 self-center items-center gap-3">
          {!wo.isRead && (!isApproval || actionable) && (
            <span className="h-1.5 w-1.5 rounded-full bg-destructive" aria-label="未读" />
          )}
          {isApproval ? (
            actionable ? (
              <div className="flex items-center gap-2">
                <Button
                  size="sm"
                  variant="primary"
                  className="rounded-full font-normal"
                  disabled={!canAct}
                  loading={submitting}
                  onClick={(e) => {
                    e.stopPropagation();
                    void submitApprove();
                  }}
                >
                  同意
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  className="rounded-full font-normal"
                  disabled={!canAct || submitting}
                  onClick={(e) => {
                    e.stopPropagation();
                    setRejectOpen(true);
                  }}
                >
                  驳回
                </Button>
              </div>
            ) : (
              statusText
            )
          ) : wo.isRead ? (
            <span className="text-xs text-muted-foreground">已查看</span>
          ) : (
            <div className="flex items-center gap-2">
              <Button
                size="sm"
                variant="outline"
                className="rounded-full font-normal"
                disabled={!canAct}
                onClick={(e) => {
                  e.stopPropagation();
                  onView?.(wo);
                }}
              >
                查看
              </Button>
            </div>
          )}
        </div>
      </Card>

      {/* 驳回弹窗：收集 review_remark（后端 reject 必填非空 max512） */}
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
            <p className="m-0 truncate text-xs text-muted-foreground">工单：{wo.title}</p>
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
    </>
  );
}

export default WorkOrderCard;
