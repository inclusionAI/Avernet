import { Check, CircleAlert, Copy, Lightbulb, LoaderCircle, MessageSquareQuote, Pencil, Square, X } from 'lucide-react';
import type React from 'react';
import { useEffect, useRef, useState } from 'react';

import { IconButton } from '@/components/ui';
import type { MessageQuote, MessageSelection } from '@/pages/Workspace/hooks/useMessageInteractions';

interface MessageInteractionToolbarProps {
  onCopy: () => void | boolean | Promise<void | boolean>;
  onEdit?: () => void;
  isEditable?: boolean;
  isStreaming?: boolean;
  onStop?: () => void;
  className?: string;
  showCopy?: boolean;
}

function handleKeyboardAction(event: React.KeyboardEvent<HTMLButtonElement>, action: () => void) {
  if (event.key !== 'Enter' && event.key !== ' ') return;
  event.preventDefault();
  action();
}

export function MessageInteractionToolbar({
  onCopy,
  onEdit,
  isEditable,
  isStreaming,
  onStop,
  className,
  showCopy = true,
}: MessageInteractionToolbarProps) {
  return (
    <div
      className={`flex items-center gap-0.5 pt-1 text-muted-foreground ${className ?? ''}`}
      role="toolbar"
      aria-label="消息操作"
    >
      {isEditable && onEdit ? (
        <IconButton
          label="编辑消息"
          size="sm"
          icon={<Pencil className="h-3.5 w-3.5" />}
          onClick={onEdit}
          onKeyDown={(event) => handleKeyboardAction(event, onEdit)}
        />
      ) : null}
      {showCopy ? (
        <IconButton
          label="复制消息"
          size="sm"
          icon={<Copy className="h-3.5 w-3.5" />}
          onClick={() => void onCopy()}
          onKeyDown={(event) => handleKeyboardAction(event, () => void onCopy())}
        />
      ) : null}
      {isStreaming && onStop ? (
        <IconButton
          label="停止生成"
          size="sm"
          icon={<Square className="h-3 w-3 fill-current" />}
          onClick={onStop}
          onKeyDown={(event) => handleKeyboardAction(event, onStop)}
        />
      ) : null}
    </div>
  );
}

interface MessageCopyActionProps {
  onCopy?: () => void | boolean | Promise<void | boolean>;
  align: 'left' | 'right';
  testId?: string;
  onEdit?: () => void;
  isEditable?: boolean;
  /** 渲染在消息内容列内(气泡紧下方)时置 true：justify 方向即与正文左右缘对齐，
   *  不再补偿兄弟头像列 44px(群聊场景仍渲染在行布局外，保留默认补偿态)。 */
  withinContentColumn?: boolean;
  /** 置 true 时操作图标默认隐藏，悬停消息行 / 键盘聚焦 / 无 hover 能力的输入设备
   *  (触屏)再展示；依赖宿主消息行带 .group(与侧栏图标显隐同一套口径)。 */
  revealOnHover?: boolean;
  /** 引用当前圈选文字；无圈选时由调用方提示。 */
  onQuote?: () => void;
  /** 解释当前圈选文字；无圈选时由调用方提示。 */
  onExplain?: () => void;
}

const COPY_FEEDBACK_MS = 1600;

// 点击前 mousedown 会把焦点移到按钮上并清空文字选区，阻止默认行为以保留圈选内容。
const keepTextSelection = (event: React.MouseEvent) => event.preventDefault();

/**
 * 消息末尾的操作入口。默认直接展示编辑与复制，避免依赖 hover 才能发现；
 * revealOnHover 时改为悬停消息行 / 键盘聚焦 / 触屏才显（当前无调用方启用：
 * 会话详情消息操作行 2026-11 起全量常显，推翻旧的 dmore「仅末条回复常显」
 * 口径）；withinContentColumn 时
 * 渲染在消息内容列内（气泡紧下方），justify 方向即与正文左右缘对齐（dmore 实测：
 * 操作图标组 x=36 与正文同起排）；渲染在行布局外时以 44px inset 补偿兄弟头像列
 * （群聊现状）。每个 IconButton 继续通过统一 Tooltip 提供 Codex 风格的悬停文案。
 */
export function MessageCopyAction({
  onCopy,
  align,
  testId,
  onEdit,
  isEditable,
  withinContentColumn,
  revealOnHover,
  onQuote,
  onExplain,
}: MessageCopyActionProps) {
  const [copyFeedback, setCopyFeedback] = useState<'pending' | 'success' | 'error' | null>(null);
  const feedbackTimerRef = useRef<ReturnType<typeof setTimeout>>();
  const insetClass = withinContentColumn ? '' : align === 'right' ? 'pr-11' : 'pl-11';
  const alignmentClass = `${align === 'right' ? 'justify-end' : 'justify-start'} ${insetClass}`;
  // 悬停显隐类与侧栏/会话行图标同一套口径：默认 opacity-0，hover 宿主 .group 行、
  // 键盘聚焦操作、以及无 hover 能力设备(触屏)上保持可见。
  const revealClass = revealOnHover
    ? 'opacity-0 transition-opacity group-hover:opacity-100 group-focus-within:opacity-100 [@media(hover:none)]:opacity-100'
    : '';

  useEffect(() => () => clearTimeout(feedbackTimerRef.current), []);

  const handleCopy = async () => {
    if (!onCopy) return;
    setCopyFeedback('pending');
    try {
      const result = await onCopy();
      const feedback = result === false ? 'error' : 'success';
      setCopyFeedback(feedback);
      clearTimeout(feedbackTimerRef.current);
      feedbackTimerRef.current = setTimeout(() => setCopyFeedback(null), COPY_FEEDBACK_MS);
    } catch {
      // 复制失败的详细原因由消息交互 Hook 负责；此处补充按钮内的失败反馈。
      setCopyFeedback('error');
      clearTimeout(feedbackTimerRef.current);
      feedbackTimerRef.current = setTimeout(() => setCopyFeedback(null), COPY_FEEDBACK_MS);
    }
  };

  return (
    <div data-testid={testId} className={`relative z-10 mt-0 flex ${alignmentClass} ${revealClass}`}>
      <div className="flex items-center gap-0.5 pt-1 text-muted-foreground" role="toolbar" aria-label="消息底部操作">
        {isEditable && onEdit ? (
          <IconButton
            label="编辑消息"
            size="sm"
            icon={<Pencil className="h-3.5 w-3.5" />}
            onClick={onEdit}
            onKeyDown={(event) => handleKeyboardAction(event, onEdit)}
          />
        ) : null}
        {onCopy ? (
          <IconButton
            label={
              copyFeedback === 'pending'
                ? '复制中'
                : copyFeedback === 'success'
                ? '已复制'
                : copyFeedback === 'error'
                ? '复制失败'
                : '复制整条消息'
            }
            disabled={copyFeedback === 'pending'}
            size="sm"
            className={
              copyFeedback === 'success' ? 'text-success' : copyFeedback === 'error' ? 'text-destructive' : undefined
            }
            icon={
              copyFeedback === 'pending' ? (
                <LoaderCircle className="h-3.5 w-3.5 animate-spin" />
              ) : copyFeedback === 'success' ? (
                <Check className="h-3.5 w-3.5" />
              ) : copyFeedback === 'error' ? (
                <CircleAlert className="h-3.5 w-3.5" />
              ) : (
                <Copy className="h-3.5 w-3.5" />
              )
            }
            onClick={() => void handleCopy()}
            onKeyDown={(event) => handleKeyboardAction(event, () => void handleCopy())}
          />
        ) : null}
        {onQuote ? (
          <IconButton
            label="引用选中文字"
            size="sm"
            icon={<MessageSquareQuote className="h-3.5 w-3.5" />}
            onMouseDown={keepTextSelection}
            onClick={onQuote}
          />
        ) : null}
        {onExplain ? (
          <IconButton
            label="解释选中文字"
            size="sm"
            icon={<Lightbulb className="h-3.5 w-3.5" />}
            onMouseDown={keepTextSelection}
            onClick={onExplain}
          />
        ) : null}
        {copyFeedback ? (
          <span
            data-testid={testId ? `${testId}-feedback` : undefined}
            className={
              copyFeedback === 'error'
                ? 'text-xs text-destructive'
                : copyFeedback === 'success'
                ? 'text-xs text-success'
                : 'text-xs text-muted-foreground'
            }
            role="status"
            aria-live="polite"
          >
            {copyFeedback === 'pending' ? '复制中' : copyFeedback === 'success' ? '已复制' : '复制失败'}
          </span>
        ) : null}
      </div>
    </div>
  );
}

interface MessageSelectionToolbarProps {
  selection: MessageSelection | null;
  onCopy: (text: string) => void | boolean | Promise<void | boolean>;
  onQuote?: (text: string) => void;
  onExplain?: (text: string) => void;
}

export function MessageSelectionToolbar({ selection, onCopy, onQuote, onExplain }: MessageSelectionToolbarProps) {
  if (!selection) return null;
  return (
    <div
      className="z-20 flex items-center gap-0.5 rounded-lg border border-border bg-card p-1 shadow-md"
      role="toolbar"
      aria-label="文本选择操作"
      style={{ position: 'fixed', left: selection.rect.left, top: Math.max(8, selection.rect.top - 44) }}
    >
      <IconButton
        label="复制选中文本"
        size="sm"
        icon={<Copy className="h-3.5 w-3.5" />}
        onClick={() => void onCopy(selection.text)}
      />
      {onQuote ? (
        <IconButton
          label="追问选中文本"
          size="sm"
          icon={<MessageSquareQuote className="h-3.5 w-3.5" />}
          onClick={() => onQuote(selection.text)}
        />
      ) : null}
      {onExplain ? (
        <IconButton
          label="解释选中文本"
          size="sm"
          icon={<Lightbulb className="h-3.5 w-3.5" />}
          onClick={() => onExplain(selection.text)}
        />
      ) : null}
    </div>
  );
}

interface MessageQuoteBarProps {
  quote: MessageQuote | null;
  onClear: () => void;
}

const composerContextBarClassName =
  'relative z-10 flex min-w-0 shrink-0 gap-2 rounded-md border border-border bg-muted px-2 py-1.5 text-xs text-muted-foreground';

export function MessageQuoteBar({ quote, onClear }: MessageQuoteBarProps) {
  if (!quote) return null;
  return (
    <div className={`${composerContextBarClassName} items-start`}>
      <MessageSquareQuote className="mt-0.5 h-3.5 w-3.5 shrink-0 text-primary" aria-hidden="true" />
      <div className="min-w-0 flex-1 overflow-hidden">
        <div className="truncate font-medium text-foreground">引用 {quote.senderName}</div>
        <div className="mt-0.5 line-clamp-2 whitespace-pre-wrap break-words">{quote.text}</div>
      </div>
      <IconButton
        label="取消引用"
        size="sm"
        className="shrink-0"
        icon={<X className="h-3.5 w-3.5" />}
        onClick={onClear}
      />
    </div>
  );
}

interface MessageEditBarProps {
  onCancel: () => void;
}

export function MessageEditBar({ onCancel }: MessageEditBarProps) {
  return (
    <div className={`${composerContextBarClassName} items-center`} role="status" aria-label="编辑消息状态">
      <Pencil className="h-3.5 w-3.5 shrink-0 text-primary" aria-hidden="true" />
      <div className="min-w-0 flex-1">
        <div className="font-medium text-foreground">正在编辑最近一条消息</div>
        <div className="mt-0.5 truncate">修改后点击发送，将作为新消息发送</div>
      </div>
      <IconButton label="取消编辑" size="sm" icon={<X className="h-3.5 w-3.5" />} onClick={onCancel} />
    </div>
  );
}
