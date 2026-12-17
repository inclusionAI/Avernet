import { Badge, Button, Checkbox, IconButton } from '@/components/ui';
import type { CodingBotSessionArchiveItem } from '@/domain/conversation/types';
import { cn } from '@/utils/cn';
import { Eye, RotateCcw } from 'lucide-react';
import { archiveTitle, rowMeta } from './ConversationSessionArchivePresentation';

export interface ConversationSessionArchiveRowProps {
  item: CodingBotSessionArchiveItem;
  selectionMode: boolean;
  restoreSupported: boolean;
  checked: boolean;
  selectedCount: number;
  selectionLimit: number;
  submitting: boolean;
  onCheckedChange(checked: boolean): void;
  onOpenRestored(): void;
  onPreview(item: CodingBotSessionArchiveItem): void;
  onRestore(item: CodingBotSessionArchiveItem): void;
}

export function ConversationSessionArchiveRow({
  item,
  selectionMode,
  restoreSupported,
  checked,
  selectedCount,
  selectionLimit,
  submitting,
  onCheckedChange,
  onOpenRestored,
  onPreview,
  onRestore,
}: ConversationSessionArchiveRowProps) {
  const title = archiveTitle(item);
  const canRestore = restoreSupported && (item.restoreStatus === 'archived' || item.restoreStatus === 'failed');
  const selected = selectionMode && checked;
  const restored = item.restoreStatus === 'succeeded';
  const titleAndBadge = (
    <>
      <span
        className={cn(
          'min-w-0 flex-1 truncate text-left text-[13px] font-normal leading-[18px] text-content-strong',
          selected && 'text-foreground',
        )}
      >
        {title}
      </span>
      {item.sessionKind === 'diagnosis' && (
        <Badge tone="warning" className="shrink-0 rounded px-1 text-[10px]">
          诊断
        </Badge>
      )}
      {restored && (
        <Badge tone="primary" className="shrink-0 rounded px-1 text-[10px]">
          刚恢复
        </Badge>
      )}
    </>
  );
  const meta = (
    <span aria-hidden className="shrink-0 text-[11px] leading-none text-content-hint">
      {rowMeta(item)}
    </span>
  );
  if (restored) {
    return (
      <div className="px-2">
        <Button
          variant="ghost"
          aria-label={title}
          onClick={onOpenRestored}
          className="h-8 w-full justify-start gap-2 rounded-md pl-[52px] pr-2 hover:bg-muted/60"
        >
          {titleAndBadge}
          {meta}
        </Button>
      </div>
    );
  }
  return (
    <div className="group/row relative flex min-h-8 items-center">
      <span
        aria-hidden="true"
        className={cn(
          'absolute inset-y-0 left-2 right-2 rounded-md',
          selected
            ? 'bg-foreground/[6%]'
            : 'bg-muted/60 opacity-0 transition-opacity group-hover/row:opacity-100 group-focus-within/row:opacity-100 [@media(hover:none)]:opacity-100',
        )}
      />
      {selectionMode && canRestore && (
        <span
          // Reuse the exact leading slot geometry of “Bot 正在回复”:
          // 14px square at x=40. The title text then starts at x=60,
          // keeping the checkbox immediately left of the 13px title.
          // Use an inline value because an arbitrary Tailwind class is not a
          // semantic contract and can miss one-off dev CSS generation.
          style={{ left: '40px' }}
          className="absolute top-1/2 z-10 flex size-3.5 -translate-y-1/2 items-center justify-center"
        >
          <Checkbox
            className="size-3.5 rounded-[4px]"
            aria-label={`选择 ${title}`}
            checked={checked}
            disabled={submitting || (selectedCount >= selectionLimit && !checked)}
            onCheckedChange={(value) => onCheckedChange(Boolean(value))}
          />
        </span>
      )}
      <div className="relative ml-[52px] mr-2 flex h-8 min-w-0 flex-1 items-center gap-1 px-2">
        {titleAndBadge}
        {selectionMode ? (
          meta
        ) : (
          <span className="ml-1 grid shrink-0 items-center justify-items-end">
            <span className="col-start-1 row-start-1 group-hover/row:invisible group-focus-within/row:invisible [@media(hover:none)]:invisible">
              {meta}
            </span>
            <span className="col-start-1 row-start-1 flex items-center gap-0.5 opacity-0 group-hover/row:opacity-100 group-focus-within/row:opacity-100 [@media(hover:none)]:opacity-100">
              <IconButton
                label="查看摘要"
                size="sm"
                icon={<Eye className="size-3.5" />}
                className="h-6 w-6 rounded-md text-muted-foreground hover:text-foreground"
                onClick={() => onPreview(item)}
              />
              {canRestore && (
                <IconButton
                  label={item.restoreStatus === 'failed' ? '重试恢复' : '恢复'}
                  size="sm"
                  icon={<RotateCcw className="size-3.5" />}
                  disabled={submitting}
                  className="h-6 w-6 rounded-md text-muted-foreground hover:text-foreground"
                  onClick={() => onRestore(item)}
                />
              )}
            </span>
          </span>
        )}
      </div>
    </div>
  );
}
