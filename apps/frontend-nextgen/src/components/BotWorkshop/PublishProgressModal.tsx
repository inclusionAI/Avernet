import { Button } from '@/components/ui/Button';
import { ConfirmDialog } from '@/components/ui/ConfirmDialog';
import { Modal, ModalContent, ModalHeader, ModalTitle } from '@/components/ui/Modal';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/Tooltip';
import { restartPublishStageOf } from '@/domain/botWorkshop';
import { botEditorService } from '@/services/botWorkshop/botEditorService';
import type { BotDomain } from '@/services/botWorkshop';
import { useCallback, useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';
import { PublishProgressSection } from './PublishProgressSection';

function formatTime(value?: string): string | null {
  if (!value) return null;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return null;
  return date.toLocaleString('zh-CN', { hour12: false });
}

/**
 * Batched publish progress modal for a service Bot's online publish.
 * Triggered from the bot status dropdown while deploying (or running for quick
 * verification). Shows the online publication's BaaS progress (overall bar,
 * per-stage, per-device).
 *
 * One action — the rollback button — surfaces in two terminal shapes:
 *  - 成功回滚: publication is SUCCESS-terminal and `GET /can-rollback` reports
 *    the previous version is restorable (ADMIN-gated server-side). Reverses a
 *    successful v2 take-over.
 *  - 失败回滚: publication is FAILED-terminal (灰度在线发布失败) and
 *    `GET /can-rollback` reports the predecessor is restorable. Re-deploys v1 on
 *    every device (BaaS destroys+re-creates, including already-destroyed ones).
 * The button is the modal's sole operation; progress remains read-only otherwise.
 * After a rollback the poll target switches to `target_publish_id` (the restored
 * previous version's ONLINE_PUB→SUCCESS deploy).
 */
export function PublishProgressModal({
  bot,
  publicationId,
  version,
  internalStatus: internalStatusProp,
  userId,
  onRollbackSuccess,
  onRestartPublish,
  onClose,
}: {
  bot?: BotDomain;
  publicationId?: number;
  /** Service Bot version from the lifecycle list. */
  version?: number;
  /** Publication internal_status snapshot when the modal opened (case-insensitive).
   *  Refreshed from can-rollback responses while the modal is open. Only success
   *  (正式运行) surfaces the rollback button — staging/试运行 never roll back. */
  internalStatus?: string;
  /** Current logged-in user id — needed to fetch associated container instances. */
  userId?: string;
  /** Invoked after a rollback is accepted (202); the modal closes and the caller
   *  refreshes the page/list so the restored version's deploy progress is visible. */
  onRollbackSuccess?: () => void;
  /** Invoked after 重新发布 is submitted; the modal closes and the caller refreshes
   *  so the 部署中 status (parked by the backend) shows on the bot row. */
  onRestartPublish?: () => void;
  onClose: () => void;
}) {
  // After a rollback the poll target is the restored previous version; until
  // then it tracks the publication used to open the modal.
  const [polledPublicationId, setPolledPublicationId] = useState<number | undefined>(publicationId);
  useEffect(() => {
    setPolledPublicationId(publicationId);
  }, [publicationId]);

  const [timeline, setTimeline] = useState<{ gmt_create?: string; gmt_modified?: string } | undefined>();
  const [progressReady, setProgressReady] = useState(false);
  const [progressStatus, setProgressStatus] = useState<string | undefined>();
  // internalStatus starts from the snapshot passed when the modal opened, but is
  // refreshed from each can-rollback response so a deploy that completes while the
  // modal is open (deploying → SUCCESS) updates the gate without reopening.
  const [internalStatus, setInternalStatus] = useState<string | undefined>(internalStatusProp);
  useEffect(() => {
    setInternalStatus(internalStatusProp);
  }, [internalStatusProp]);
  const [canRollback, setCanRollback] = useState<
    { canRollback: boolean; targetVersion?: number; reason?: string } | undefined
  >();
  const [rollbackPending, setRollbackPending] = useState(false);
  const [restartPending, setRestartPending] = useState(false);
  const [approvePending, setApprovePending] = useState(false);
  const [progressRefreshToken, setProgressRefreshToken] = useState(0);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [restartConfirmOpen, setRestartConfirmOpen] = useState(false);
  const [restartBlocking, setRestartBlocking] = useState(false);
  const [rollbackError, setRollbackError] = useState<string | undefined>();
  // 稳定化回调,防止父 re-render 时 inline 函数新 identity 导致 blocking effect 重触发。
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const onRestartPublishRef = useRef(onRestartPublish);
  onRestartPublishRef.current = onRestartPublish;
  const handleProgress = useCallback(
    (p: { timeline?: { gmt_create?: string; gmt_modified?: string }; status?: string } | undefined) => {
      setTimeline(p?.timeline);
      setProgressStatus(p?.status);
      setProgressReady(Boolean(p));
    },
    [],
  );

  // The rollback button surfaces for two terminal shapes — never for 试运行:
  //  - 成功回滚 (正式运行): internal_status === SUCCESS && BaaS progress SUCCESS.
  //    Reverses a successful v2 take-over: v2 SUCCESS→DRAFT, predecessor
  //    UPGRADED→SUCCESS, re-deploy v1 artifact on the shared bot_uuid.
  //  - 失败回滚 (灰度在线失败): internal_status === FAILED && BaaS progress FAILED.
  //    v2 灰度在线失败时部分沙箱已销毁,把所有实例全部重打回 v1: v2 FAILED→DRAFT,
  //    predecessor SUCCESS stays (asymmetric flip), execute_rollback re-deploys
  //    v1; BaaS update_device destroys+re-creates every device regardless of state.
  // Eligibility within those shapes is decided by the domain can_rollback gate;
  // ineligible → disabled with a reason tooltip. can-rollback is fetched once BaaS
  // progress reaches a rollback-eligible terminal (SUCCESS or FAILED).
  //
  // internal_status is read fresh from the lifecycle list (not the can-rollback
  // response) so a deploy that completes while the modal is open (deploying →
  // SUCCESS/FAILED) updates the gate without reopening — the caller's snapshot
  // may lag.
  useEffect(() => {
    if (
      !bot?.id ||
      !polledPublicationId ||
      (progressStatus !== 'SUCCESS' && progressStatus !== 'FAILED')
    ) {
      setCanRollback(undefined);
      return;
    }
    let active = true;
    // Refresh internal_status from the lifecycle list before deciding eligibility:
    // a deploy that just completed moves the publication to SUCCESS/FAILED even
    // though the snapshot passed when the modal opened was still a deploying state.
    botEditorService
      .listLifecycle(bot.id, bot.ownerId)
      .then((items) => {
        if (!active) return;
        const current = items.find((item) => item.publicationId === polledPublicationId);
        if (current?.internalStatus) {
          setInternalStatus(current.internalStatus);
        }
        return current;
      })
      .then((current) => {
        if (!active) return;
        // Only SUCCESS (正式运行) or FAILED (灰度在线失败) publications are
        // rollback-eligible; 试运行/部署中 never rolls back, so skip the
        // can-rollback fetch entirely for them.
        const status = (current?.internalStatus ?? '').toLowerCase();
        if (status !== 'success' && status !== 'failed') {
          setCanRollback(undefined);
          return null;
        }
        return botEditorService.canRollbackPublication(bot.id!, polledPublicationId!, bot.ownerId);
      })
      .then((result) => {
        if (!active || !result) {
          if (active) setCanRollback(undefined);
          return;
        }
        setCanRollback({
          canRollback: result.canRollback,
          targetVersion: result.targetVersion,
          // Keep the domain reason even when eligible=false so the disabled
          // button's tooltip can name the blocker (e.g. "没有可回滚的目标版本").
          reason: result.reason,
        });
      })
      .catch(() => {
        if (!active) setCanRollback(undefined);
      });
    return () => {
      active = false;
    };
  }, [bot?.id, bot?.ownerId, polledPublicationId, progressStatus]);

  // 阻塞弹窗:重启提交后锁住弹窗(X 不可关),轮询生命周期列表直到记录变为
  // online_pub/validate_pub(部署中) → 自动解锁关闭。30s 超时兜底。
  useEffect(() => {
    if (!restartBlocking || !bot?.id || !polledPublicationId) return;
    let active = true;
    const startedAt = Date.now();
    const poll = async () => {
      if (!active) return;
      if (Date.now() - startedAt > 30_000) {
        setRestartBlocking(false);
        toast.error('重新发布状态更新超时，请刷新列表查看');
        return;
      }
      try {
        const items = await botEditorService.listLifecycle(bot.id!, bot.ownerId);
        if (!active) return;
        const current = items.find((i) => i.publicationId === polledPublicationId);
        const status = (current?.internalStatus ?? '').toLowerCase();
        if (status === 'online_pub' || status === 'validate_pub') {
          setRestartBlocking(false);
          onRestartPublishRef.current?.();
          onCloseRef.current();
          return;
        }
      } catch {
        // 忽略,继续轮询
      }
      setTimeout(poll, 1500);
    };
    poll();
    return () => {
      active = false;
    };
  }, [restartBlocking, bot?.id, bot?.ownerId, polledPublicationId]);

  const startAt = formatTime(timeline?.gmt_create);
  const TERMINAL_STATUSES = new Set(['SUCCESS', 'FAILED', 'REJECTED', 'REVOKED']);
  const isTerminal = !!progressStatus && TERMINAL_STATUSES.has(progressStatus);
  const endAt = isTerminal ? formatTime(timeline?.gmt_modified) : null;
  // The rollback button is shown for 正式运行 (internal_status === SUCCESS, BaaS
  // progress SUCCESS) or 灰度在线失败 (internal_status === FAILED, BaaS progress
  // FAILED). 试运行/部署中 never surfaces it.
  // - 成功回滚:露出后由后端 can_rollback 决定 enabled/disabled(false → disabled +
  //   tooltip,因为成功态只有"无前驱"等条件性拒绝,用户应看到为何不可)。
  // - 失败回滚:只有后端 can_rollback===true 才露;false 不露(verify 环境失败也落
  //   FAILED,但后端据 ext.source_status==ONLINE_PUB 守门拒掉,前端不该让用户看到
  //   灰色的试运行失败按钮,故 fetch 完不露)。canRollback undefined(fetch 在途)不露,
  //   等结果确定后再决定显示(避免闪现 disabled 后又消失)。
  const statusLower = (internalStatus ?? '').toLowerCase();
  const isFormalRunning = statusLower === 'success';
  const isFailedRollback = statusLower === 'failed';
  const rollbackEligible = Boolean(canRollback?.canRollback);
  // 回滚按钮的权限沿用原 can-rollback 门控（ADMIN-gated + 前驱可恢复），失败回滚
  // （FAILED-terminal）与成功回滚（SUCCESS-terminal）均可点击——失败回滚把所有
  // 实例重打回上一版本，是合法的恢复动作，后端对 FAILED 不下发 restart_publish，
  // 故不能以 restart_publish 授权作为回滚的前置门禁。
  const showRollbackButton =
    (isFormalRunning && progressStatus === 'SUCCESS') ||
    (isFailedRollback && progressStatus === 'FAILED' && rollbackEligible);
  const rollbackDisabledReason = canRollback?.reason;
  // 重新发布 lives in the 查看发布单 modal, ahead of 回滚. Enabling mirrors the
  // publication-menu gating: backend _actions emits restart_publish only for
  // SUCCESS/VALIDATING (a stable terminal — not mid-deploy *_PUB, not FAILED),
  // plus teclaw is unsupported and an explicit bot.actions grant is required.
  // Blue text always; bold only when the button is clickable (enabled).
  const restartStage = bot ? restartPublishStageOf(bot.lifecycle) : undefined;
  const restartPublishGranted = Boolean(bot?.actions.includes('restart_publish'));
  const teclawRestartUnsupported = bot?.runtime?.engine === 'teclaw';
  const stableRestartable = isFormalRunning || statusLower === 'validating';
  const showRestartPublishButton = stableRestartable && Boolean(restartStage) && !teclawRestartUnsupported;
  const restartPublishEnabled = showRestartPublishButton && restartPublishGranted && !restartPending;
  const restartPublishDisabledReason = teclawRestartUnsupported
    ? 'TeClaw 暂不支持重启操作'
    : !restartPublishGranted
    ? '当前用户无重新发布权限'
    : undefined;
  const submitRestartPublish = async () => {
    if (!bot || !restartStage || !restartPublishEnabled) return false;
    setRestartPending(true);
    try {
      await botEditorService.restartLifecycle(bot.id, restartStage, bot.ownerId);
      toast.success('重新发布请求已提交');
      setRestartConfirmOpen(false);
      // 锁住弹窗,轮询直到部署中(online_pub/validate_pub)再自动解锁关闭。
      setRestartBlocking(true);
      return true;
    } catch (cause) {
      toast.error(cause instanceof Error ? cause.message : '重新发布失败，请稍后重试');
      return false;
    } finally {
      setRestartPending(false);
    }
  };
  // 手动模式：确认推进下一批。BaaS 负责 APPROVING→ACTIVE 及末批收尾，
  // 后端只做授权代理；批准后重新拉取进度，让下一批或终态立刻可见。
  const approveBatch = async () => {
    if (!bot?.id || !polledPublicationId) return;
    setApprovePending(true);
    try {
      await botEditorService.approvePublication(bot.id, polledPublicationId, bot.ownerId);
      toast.success('已确认推进下一批');
      setProgressRefreshToken((value) => value + 1);
      window.setTimeout(() => setProgressRefreshToken((value) => value + 1), 1500);
    } catch (cause) {
      toast.error(cause instanceof Error ? cause.message : '确认推进失败，请稍后重试');
    } finally {
      setApprovePending(false);
    }
  };
  return (
    <Modal open={Boolean(bot)} onOpenChange={(open) => { if (!open && !restartBlocking) onClose(); }}>
      <ModalContent size="xl" className="max-h-[85vh] max-w-[720px] p-0">
        <ModalHeader className="border-b border-divider px-6 py-5">
          <ModalTitle>发布进度 · {bot?.name ?? bot?.id}</ModalTitle>
          {polledPublicationId && progressReady ? (
            <div className="mt-2 flex flex-wrap items-start gap-x-8 gap-y-1 text-left text-xs text-muted-foreground">
              <span className="flex flex-col gap-0.5">
                <span>版本</span>
                <span className="whitespace-nowrap font-medium text-foreground">V{version ?? polledPublicationId}</span>
              </span>
              <span className="flex flex-col gap-0.5">
                <span>发布单</span>
                <span className="whitespace-nowrap font-medium text-foreground">{polledPublicationId}</span>
              </span>
              <span className="flex flex-col gap-0.5">
                <span>开始时间</span>
                <span className="whitespace-nowrap font-medium text-foreground">{startAt ?? '—'}</span>
              </span>
              <span className="flex flex-col gap-0.5">
                <span>结束时间</span>
                <span className="whitespace-nowrap font-medium text-foreground">{endAt ?? '—'}</span>
              </span>
            </div>
          ) : null}
        </ModalHeader>
        <div className="min-h-40 px-6 pt-1 pb-5">
          {restartBlocking ? (
            <div className="flex flex-col items-center justify-center gap-3 py-12">
              <div className="size-6 animate-spin rounded-full border-2 border-muted border-t-foreground" />
              <p className="text-sm text-muted-foreground">正在重新发布，等待状态更新…</p>
            </div>
          ) : polledPublicationId ? (
            <PublishProgressSection
              botId={bot?.id}
              ownerId={bot?.ownerId}
              userId={userId}
              publicationId={polledPublicationId}
              onProgress={handleProgress}
              onApprove={approveBatch}
              approvePending={approvePending}
              refreshToken={progressRefreshToken}
              rollbackSlot={
                showRestartPublishButton || showRollbackButton ? (
                  <div className="flex items-center justify-end gap-1">
                    {showRestartPublishButton ? (
                      <TooltipProvider>
                        <Tooltip>
                          <TooltipTrigger asChild>
                            <span tabIndex={restartPublishEnabled ? undefined : 0}>
                              <Button
                                variant="ghost"
                                size="sm"
                                className={`min-w-[64px] justify-center text-blue-600 hover:text-blue-600 ${
                                  restartPublishEnabled ? 'font-bold' : ''
                                }`}
                                disabled={!restartPublishEnabled}
                                onClick={() => setRestartConfirmOpen(true)}
                              >
                                重新发布
                              </Button>
                            </span>
                          </TooltipTrigger>
                          {restartPublishDisabledReason ? (
                            <TooltipContent>{restartPublishDisabledReason}</TooltipContent>
                          ) : null}
                        </Tooltip>
                      </TooltipProvider>
                    ) : null}
                    {showRollbackButton ? (
                      <TooltipProvider>
                        <Tooltip>
                          <TooltipTrigger asChild>
                            {/* span wrapper so the tooltip fires on a disabled button
                                (disabled buttons swallow pointer events in some browsers). */}
                            <span
                              tabIndex={canRollback === undefined || !rollbackEligible ? 0 : undefined}
                            >
                              <Button
                                variant="ghost"
                                size="sm"
                                className="min-w-[64px] justify-center font-bold text-destructive hover:text-destructive"
                                disabled={!rollbackEligible || rollbackPending}
                                onClick={() => {
                                  setRollbackError(undefined);
                                  setConfirmOpen(true);
                                }}
                              >
                                回滚
                              </Button>
                            </span>
                          </TooltipTrigger>
                          {canRollback === undefined ? (
                            <TooltipContent>正在检查是否可回滚…</TooltipContent>
                          ) : !rollbackEligible ? (
                            <TooltipContent>
                              {rollbackDisabledReason || '当前版本不可回滚'}
                            </TooltipContent>
                          ) : null}
                        </Tooltip>
                      </TooltipProvider>
                    ) : null}
                  </div>
                ) : null
              }
            />
          ) : (
            <p className="text-sm text-muted-foreground">当前没有正在部署的 online 发布。</p>
          )}
        </div>
        {rollbackError ? (
          <div className="px-6 pb-4">
            <p className="m-0 text-xs text-destructive">{rollbackError}</p>
          </div>
        ) : null}
      </ModalContent>
      <ConfirmDialog
        open={confirmOpen}
        loading={rollbackPending}
        title={isFailedRollback ? '回滚失败版本到上一版本' : '回滚到上一版本'}
        description={
          isFailedRollback
            ? `「${bot?.name ?? bot?.id}」灰度在线发布失败，确认将所有实例回滚到${
                canRollback?.targetVersion !== undefined && canRollback?.targetVersion !== null
                  ? ` V${canRollback.targetVersion}`
                  : '上一正式版本'
              }？所有实例（含已销毁的）将重新部署上一版本，当前失败版本降为草稿。`
            : `确认将「${bot?.name ?? bot?.id}」当前正式版本回滚到${
                canRollback?.targetVersion !== undefined && canRollback?.targetVersion !== null
                  ? ` V${canRollback.targetVersion}`
                  : '上一版本'
              }？回滚后将按原分批发布重新部署上一版本，当前版本降为草稿。`
        }
        confirmText="回滚"
        confirmVariant="destructive"
        onCancel={() => setConfirmOpen(false)}
        onConfirm={async () => {
          if (!bot?.id || !polledPublicationId) return;
          setRollbackPending(true);
          setRollbackError(undefined);
          try {
            await botEditorService.rollbackPublication(bot.id, polledPublicationId, bot.ownerId);
            setConfirmOpen(false);
            // Close the modal and let the caller refresh the page/list so the
            // restored previous version's deploy progress shows on the bot row.
            onClose();
            onRollbackSuccess?.();
          } catch (cause) {
            const message = cause instanceof Error ? cause.message : '回滚失败，请稍后重试。';
            setRollbackError(message);
          } finally {
            setRollbackPending(false);
          }
        }}
      />
      <ConfirmDialog
        open={restartConfirmOpen}
        loading={restartPending}
        title="重新发布"
        description={
          restartStage
            ? `确认对「${bot?.name ?? bot?.id}」当前版本（${
                restartStage === 'online' ? '正式运行' : '试运行'
              }）执行重新发布？将重新部署该版本运行时，进行中的服务会话可能短暂中断；草稿机器与草稿数据不受影响。`
            : '当前发布状态不支持重新发布，请刷新后重试。'
        }
        confirmText="重新发布"
        confirmVariant="primary"
        onCancel={() => setRestartConfirmOpen(false)}
        onConfirm={async () => {
          const ok = await submitRestartPublish();
          // On success submitRestartPublish already closed the confirm; on error
          // leave it open for retry (toast shows the server message).
          if (!ok) return;
        }}
      />
    </Modal>
  );
}
