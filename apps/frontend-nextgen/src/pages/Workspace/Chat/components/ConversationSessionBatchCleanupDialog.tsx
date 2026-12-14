import {
  Button,
  Checkbox,
  ConfirmDialog,
  Input,
  Modal,
  ModalContent,
  ModalDescription,
  ModalFooter,
  ModalHeader,
  ModalTitle,
} from '@/components/ui';
import { OverflowTooltip } from '@/components/OverflowTooltip';
import type { BotChatSessionView } from '@/services/workspace/botSessionService';
import { formatRelativeTime } from '@/utils/format';
import { Search, Trash2 } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';
import type {
  ConversationSessionCleanupPreview,
  ConversationSessionCleanupRemoveResult,
} from '../hooks/useConversationSessionCleanup';

export interface ConversationSessionBatchCleanupDialogProps {
  open: boolean;
  botName: string;
  onOpenChange(open: boolean): void;
  /** 有界扫描并返回匹配会话；pattern 已由本组件 trim。 */
  onPreview(pattern: string): Promise<ConversationSessionCleanupPreview>;
  /** 逐条删除选中会话；返回成功/失败计数。 */
  onRemove(sessionIds: string[]): Promise<ConversationSessionCleanupRemoveResult>;
  /** 实际删除了至少一个会话后回调，供上层做选中态收敛。 */
  onCompleted?(): void;
}

function sessionLabel(session: BotChatSessionView): string {
  return session.title?.trim() || '新会话';
}

/**
 * 「按名称批量清理会话」弹窗。
 *
 * 交互固定为：输入临时文件夹样式名称 → 有界扫描并预览命中列表 → 勾选（默认全选）
 * → 二次确认 → 逐条删除。空模式不会匹配任何会话，避免误把全部会话选中。
 */
export function ConversationSessionBatchCleanupDialog({
  open,
  botName,
  onOpenChange,
  onPreview,
  onRemove,
  onCompleted,
}: ConversationSessionBatchCleanupDialogProps) {
  const [pattern, setPattern] = useState('');
  const [matching, setMatching] = useState(false);
  const [items, setItems] = useState<BotChatSessionView[]>([]);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [scanned, setScanned] = useState(0);
  const [truncated, setTruncated] = useState(false);
  const [previewError, setPreviewError] = useState('');
  const [resultMessage, setResultMessage] = useState('');
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [deleting, setDeleting] = useState(false);

  useEffect(() => {
    if (!open) return;
    setPattern('');
    setMatching(false);
    setItems([]);
    setSelectedIds([]);
    setScanned(0);
    setTruncated(false);
    setPreviewError('');
    setResultMessage('');
    setConfirmOpen(false);
    setDeleting(false);
  }, [open]);

  const selectedSet = useMemo(() => new Set(selectedIds), [selectedIds]);
  const allSelected = items.length > 0 && selectedIds.length === items.length;
  const busy = matching || deleting;

  const runMatch = async (patternOverride?: string) => {
    const nextPattern = (patternOverride ?? pattern).trim();
    if (!nextPattern) {
      setPreviewError('请输入会话名称的模糊匹配模式，例如 tmp- 或 tmp-*。');
      setItems([]);
      setSelectedIds([]);
      return;
    }
    setMatching(true);
    setPreviewError('');
    setResultMessage('');
    try {
      const result = await onPreview(nextPattern);
      if (!result.ok) {
        setPreviewError(result.message);
        setItems([]);
        setSelectedIds([]);
        setScanned(result.scanned);
        setTruncated(result.truncated);
        return;
      }
      setItems(result.items);
      setSelectedIds(result.items.map((item) => item.sessionId));
      setScanned(result.scanned);
      setTruncated(result.truncated);
    } catch {
      setPreviewError('匹配会话失败，请稍后重试。');
      setItems([]);
      setSelectedIds([]);
    } finally {
      setMatching(false);
    }
  };

  const toggleSelected = (sessionId: string, checked: boolean) => {
    setSelectedIds((current) =>
      checked
        ? current.includes(sessionId)
          ? current
          : [...current, sessionId]
        : current.filter((id) => id !== sessionId),
    );
  };

  const confirmRemove = async () => {
    if (!selectedIds.length || deleting) return;
    const ids = [...selectedIds];
    setDeleting(true);
    try {
      const result = await onRemove(ids);
      setResultMessage(result.message);
      if (result.deleted > 0) {
        onCompleted?.();
        // 部分失败时以服务端真实状态为准重新扫描；全部成功时清空预览即可。
        if (result.failed > 0) {
          setConfirmOpen(false);
          await runMatch();
        } else {
          setItems((current) => current.filter((item) => !ids.includes(item.sessionId)));
          setSelectedIds([]);
          setConfirmOpen(false);
        }
      } else {
        setConfirmOpen(false);
        setPreviewError(result.message);
      }
    } catch {
      setConfirmOpen(false);
      setPreviewError('批量删除失败，请稍后重试。');
    } finally {
      setDeleting(false);
    }
  };

  return (
    <>
      <Modal
        open={open}
        onOpenChange={(next) => {
          if (busy) return;
          onOpenChange(next);
        }}
      >
        <ModalContent size="lg" showClose={!busy}>
          <ModalHeader>
            <ModalTitle>按名称批量清理会话</ModalTitle>
            <ModalDescription>
              在「{botName}」下输入临时文件夹样式的模糊名称（如 tmp- 或
              tmp-*），先匹配预览命中会话，再勾选并确认删除。仅处理你本人发起且未归档的会话。
            </ModalDescription>
          </ModalHeader>
          <form
            className="flex items-center gap-2"
            onSubmit={(event) => {
              event.preventDefault();
              void runMatch();
            }}
          >
            <div className="relative min-w-0 flex-1">
              <Search
                aria-hidden
                className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground"
              />
              <Input
                aria-label="会话名称匹配模式"
                className="h-9 pl-8 text-[13px]"
                placeholder="例如 tmp- 或 tmp-*"
                value={pattern}
                onChange={(event) => setPattern(event.target.value)}
                disabled={busy}
              />
            </div>
            <Button type="submit" variant="secondary" size="sm" loading={matching} disabled={busy}>
              匹配会话
            </Button>
          </form>

          <div className="min-h-[12rem] rounded-lg border border-border">
            {matching ? (
              <p className="px-4 py-6 text-center text-xs text-muted-foreground">正在扫描会话…</p>
            ) : previewError ? (
              <p role="alert" className="px-4 py-6 text-center text-xs text-destructive">
                {previewError}
              </p>
            ) : items.length > 0 ? (
              <>
                <div className="flex items-center justify-between gap-2 border-b border-border px-3 py-2">
                  <span className="text-xs text-muted-foreground">
                    共匹配到 {items.length} 条会话（已扫描 {scanned} 条）
                  </span>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    className="h-6 px-2 text-[11px]"
                    disabled={busy}
                    onClick={() => setSelectedIds(allSelected ? [] : items.map((item) => item.sessionId))}
                  >
                    {allSelected ? '取消全选' : '全选'}
                  </Button>
                </div>
                <ul aria-label="匹配到的会话" className="app-scrollbar max-h-72 overflow-y-auto py-1">
                  {items.map((session) => {
                    const label = sessionLabel(session);
                    return (
                      <li key={session.sessionId} className="flex items-center gap-2 px-3 py-1.5 hover:bg-muted/50">
                        <Checkbox
                          aria-label={`选择会话 ${label}`}
                          checked={selectedSet.has(session.sessionId)}
                          onCheckedChange={(checked) => toggleSelected(session.sessionId, checked)}
                          disabled={busy}
                        />
                        <span className="min-w-0 flex-1">
                          <OverflowTooltip delayDuration={350}>
                            <span className="block truncate text-[13px] text-foreground">{label}</span>
                          </OverflowTooltip>
                        </span>
                        <span className="shrink-0 text-[11px] text-muted-foreground">
                          {formatRelativeTime(session.gmtCreate || session.gmtModified)}
                        </span>
                      </li>
                    );
                  })}
                </ul>
                {truncated && (
                  <p className="border-t border-border px-3 py-2 text-[11px] text-muted-foreground">
                    已达到单次扫描上限，仅展示已读取范围内的命中会话；完成本次清理后可再次匹配。
                  </p>
                )}
              </>
            ) : (
              <p className="px-4 py-6 text-center text-xs text-muted-foreground">
                输入名称模式并点击「匹配会话」，预览将显示命中列表。
              </p>
            )}
          </div>

          {resultMessage && (
            <p role="status" className="text-xs text-muted-foreground">
              {resultMessage}
            </p>
          )}

          <ModalFooter>
            <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)} disabled={busy}>
              取消
            </Button>
            <Button
              variant="destructive"
              size="sm"
              leftIcon={<Trash2 className="size-4" />}
              disabled={busy || selectedIds.length === 0}
              onClick={() => setConfirmOpen(true)}
            >
              删除选中（{selectedIds.length}）
            </Button>
          </ModalFooter>
        </ModalContent>
      </Modal>
      <ConfirmDialog
        open={confirmOpen}
        title="确认批量删除会话"
        description={`将删除 ${selectedIds.length} 个会话，删除后无法恢复。确定继续吗？`}
        confirmText="确认删除"
        confirmVariant="destructive"
        loading={deleting}
        onCancel={() => setConfirmOpen(false)}
        onConfirm={confirmRemove}
      />
    </>
  );
}
