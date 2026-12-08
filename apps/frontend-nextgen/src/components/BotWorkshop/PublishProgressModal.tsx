import { Modal, ModalContent, ModalHeader, ModalTitle } from '@/components/ui/Modal';
import type { BotDomain } from '@/services/botWorkshop';
import { useCallback, useState } from 'react';
import { PublishProgressSection } from './PublishProgressSection';

function formatTime(value?: string): string | null {
  if (!value) return null;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return null;
  return date.toLocaleString('zh-CN', { hour12: false });
}

/**
 * Read-only batched publish progress modal for a service Bot's online publish.
 * Triggered from the bot status dropdown while deploying (or running for quick
 * verification). Shows the online publication's BaaS progress (overall bar,
 * per-stage, per-device). No actions.
 *
 * `publicationId` 是发布单号(发版流水号),`version` 是该发布单对应的服务 Bot
 * 版本号(v2/v3,来自 lifecycle 列表);两者是不同量。头部「版本」展示后者,
 * 「发布单」展示前者——避免把发布单号当成版本号展示。`version` 缺省时回退展示
 * 发布单号,维持旧行为可见。
 */
export function PublishProgressModal({
  bot,
  publicationId,
  version,
  onClose,
}: {
  bot?: BotDomain;
  publicationId?: number;
  version?: number;
  onClose: () => void;
}) {
  const [timeline, setTimeline] = useState<{ gmt_create?: string; gmt_modified?: string } | undefined>();
  const [progressReady, setProgressReady] = useState(false);
  const [progressStatus, setProgressStatus] = useState<string | undefined>();
  const handleProgress = useCallback(
    (p: { timeline?: { gmt_create?: string; gmt_modified?: string }; status?: string } | undefined) => {
      setTimeline(p?.timeline);
      setProgressStatus(p?.status);
      setProgressReady(Boolean(p));
    },
    [],
  );
  const startAt = formatTime(timeline?.gmt_create);
  const TERMINAL_STATUSES = new Set(['SUCCESS', 'FAILED', 'REJECTED', 'REVOKED']);
  const isTerminal = !!progressStatus && TERMINAL_STATUSES.has(progressStatus);
  const endAt = isTerminal ? formatTime(timeline?.gmt_modified) : null;
  return (
    <Modal open={Boolean(bot)} onOpenChange={(open) => { if (!open) onClose(); }}>
      <ModalContent size="xl" className="max-h-[85vh] max-w-[720px] p-0">
        <ModalHeader className="border-b border-divider px-6 py-5">
          <ModalTitle>发布进度 · {bot?.name ?? bot?.id}</ModalTitle>
          {publicationId && progressReady ? (
            <div className="mt-2 flex flex-wrap items-start gap-x-8 gap-y-1 text-left text-xs text-muted-foreground">
              <span className="flex flex-col gap-0.5">
                <span>版本</span>
                <span className="whitespace-nowrap font-medium text-foreground">
                  V{version ?? publicationId}
                </span>
              </span>
              <span className="flex flex-col gap-0.5">
                <span>发布单</span>
                <span className="whitespace-nowrap font-medium text-foreground">{publicationId}</span>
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
          {publicationId ? (
            <PublishProgressSection
              botId={bot?.id}
              ownerId={bot?.ownerId}
              publicationId={publicationId}
              onProgress={handleProgress}
            />
          ) : (
            <p className="text-sm text-muted-foreground">当前没有正在部署的 online 发布。</p>
          )}
        </div>
      </ModalContent>
    </Modal>
  );
}
