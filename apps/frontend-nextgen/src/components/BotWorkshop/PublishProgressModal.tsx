import { Button } from '@/components/ui/Button';
import { ConfirmDialog } from '@/components/ui/ConfirmDialog';
import { Modal, ModalContent, ModalHeader, ModalTitle } from '@/components/ui/Modal';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/Tooltip';
import { botEditorService } from '@/services/botWorkshop/botEditorService';
import type { BotDomain } from '@/services/botWorkshop';
import { useCallback, useEffect, useState } from 'react';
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
 * One action — the success-regret rollback button — surfaces only when the
 * displayed publication is SUCCESS-terminal and `GET /can-rollback` reports the
 * previous version is restorable (ADMIN-gated server-side). The button is the
 * modal's sole operation; progress remains read-only otherwise. After a rollback
 * the poll target switches to `target_publish_id` (the restored previous
 * version's ONLINE_PUB→SUCCESS deploy).
 */
export function PublishProgressModal({
  bot,
  publicationId,
  version,
  internalStatus: internalStatusProp,
  userId,
  onRollbackSuccess,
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
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [rollbackError, setRollbackError] = useState<string | undefined>();
  const handleProgress = useCallback(
    (p: { timeline?: { gmt_create?: string; gmt_modified?: string }; status?: string } | undefined) => {
      setTimeline(p?.timeline);
      setProgressStatus(p?.status);
      setProgressReady(Boolean(p));
    },
    [],
  );

  // The rollback button is for 正式运行 (publication internal_status === SUCCESS)
  // only — 试运行 (VALIDATING) publications never roll back, so the button is not
  // surfaced at all (not even disabled). Within a SUCCESS publication the eligibility
  // is decided by the domain can_rollback six-condition gate; ineligible → disabled
  // with a reason tooltip. can-rollback is fetched once BaaS progress reaches SUCCESS.
  //
  // internal_status is read fresh from the lifecycle list (not the can-rollback
  // response) so a deploy that completes while the modal is open (deploying →
  // SUCCESS) updates the gate without reopening — the caller's snapshot may lag.
  useEffect(() => {
    if (!bot?.id || !polledPublicationId || progressStatus !== 'SUCCESS') {
      setCanRollback(undefined);
      return;
    }
    let active = true;
    // Refresh internal_status from the lifecycle list before deciding eligibility:
    // a deploy that just completed moves the publication to SUCCESS even though the
    // snapshot passed when the modal opened was still a deploying/试运行 state.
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
        // Only SUCCESS (正式运行) publications are rollback-eligible; 试运行
        // never rolls back, so skip the can-rollback fetch entirely for them.
        if ((current?.internalStatus ?? '').toLowerCase() !== 'success') {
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

  const startAt = formatTime(timeline?.gmt_create);
  const TERMINAL_STATUSES = new Set(['SUCCESS', 'FAILED', 'REJECTED', 'REVOKED']);
  const isTerminal = !!progressStatus && TERMINAL_STATUSES.has(progressStatus);
  const endAt = isTerminal ? formatTime(timeline?.gmt_modified) : null;
  // The rollback button is shown only for 正式运行 (internal_status === SUCCESS) whose
  // BaaS progress has reached SUCCESS. 试运行 (VALIDATING) never surfaces it. Within a
  // SUCCESS publication: eligible → enabled; ineligible → disabled with a tooltip naming
  // the domain reason (e.g. first release has no predecessor); canRollback undefined →
  // disabled with a loading hint while the eligibility fetch is in flight.
  const isFormalRunning = (internalStatus ?? '').toLowerCase() === 'success';
  const showRollbackButton = isFormalRunning && progressStatus === 'SUCCESS';
  const rollbackEligible = Boolean(canRollback?.canRollback);
  const rollbackDisabledReason = canRollback?.reason;
  return (
    <Modal open={Boolean(bot)} onOpenChange={(open) => { if (!open) onClose(); }}>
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
          {polledPublicationId ? (
            <PublishProgressSection
              botId={bot?.id}
              ownerId={bot?.ownerId}
              userId={userId}
              publicationId={polledPublicationId}
              onProgress={handleProgress}
              rollbackSlot={
                showRollbackButton ? (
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
        title="回滚到上一版本"
        description={`确认将「${bot?.name ?? bot?.id}」当前正式版本回滚到${
          canRollback?.targetVersion !== undefined && canRollback?.targetVersion !== null
            ? ` V${canRollback.targetVersion}`
            : '上一版本'
        }？回滚后将按原分批发布重新部署上一版本，当前版本降为草稿。`}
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
    </Modal>
  );
}
