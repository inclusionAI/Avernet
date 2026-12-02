import { IconButton } from '@/components/ui/IconButton';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/Tooltip';
import { Check, Copy } from 'lucide-react';
import React from 'react';

/**
 * 全站 Bot 唯一性 ID 的唯一权威组合函数：`{bot_id}:{entity_id}`，与 ac_bots 唯一键
 * `(bot_id, entity_id, env)` 一致，复制即可定位库行。entityId 是创建锚点（不可变，
 * 非 owner），缺失时回落裸 botId——绝不以 owner/工号字段充当尾巴（owner 可转交，
 * 转交后语义漂移）。字符原样拼接，不做任何补零/去零/WB 归一化（DB 存什么展示什么）。
 */
export function compositeBotId(botId: string | undefined, entityId: string | undefined): string {
  if (!botId) return '';
  return botId && entityId ? `${botId}:${entityId}` : botId;
}

export interface CopyableBotIdProps {
  /** 展示与复制共用的同一串（由 compositeBotId 产出 {bot_id}:{entity_id}，展示即复制不漂移）。 */
  text: string;
  /** 文本 span 样式由使用方给定，延续原展示点位的字号/截断样式。 */
  textClassName?: string;
  /** 复制按钮命名里的标识用语（默认「BotId」，Bot UUID 话术的点位传值覆盖）。 */
  noun?: string;
}

/**
 * BotId 通用「展示 + 复制」件：截断文本悬停全量预览，旁挂复制按钮写剪贴板并短暂
 * 回显。顶层不渲染容器（fragment），行容器与 gap 由使用方提供，便于与行内其他
 * 按钮共享一行布局；点击复制冒泡一律中断，不触发行/卡片点击。
 */
export function CopyableBotId({ text, textClassName, noun = 'BotId' }: CopyableBotIdProps) {
  const [copied, setCopied] = React.useState(false);
  // 复制回显的定时器在卸载时清掉，避免卸载后 setState 与悬挂定时器
  const copiedResetTimer = React.useRef<number | undefined>(undefined);
  React.useEffect(() => () => window.clearTimeout(copiedResetTimer.current), []);
  const copy = React.useCallback(async () => {
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      copiedResetTimer.current = window.setTimeout(() => setCopied(false), 1500);
    } catch {
      // 复制失败不打断浏览，用户仍可选中 BotId 手动复制
    }
  }, [text]);
  if (!text) return null;
  return (
    <TooltipProvider>
      <Tooltip>
        <TooltipTrigger asChild>
          <span className={textClassName}>
            {text}
          </span>
        </TooltipTrigger>
        <TooltipContent>{text}</TooltipContent>
      </Tooltip>
      <IconButton
        label={copied ? `${noun} 已复制` : `复制 ${noun}`}
        size="sm"
        className="h-5 w-5 shrink-0 text-muted-foreground"
        aria-label={copied ? `${noun} 已复制` : `复制 ${noun}：${text}`}
        onFocus={(event) => {
          // 同上：抑制复制按钮 hover 标签 tooltip 的 focus 打开，弹窗 Escape 不被劫持。
          event.preventDefault();
        }}
        onClick={(event) => {
          event.stopPropagation();
          void copy();
        }}
        icon={
          copied ? (
            <Check aria-hidden className="size-3 text-success" />
          ) : (
            <Copy aria-hidden className="size-3" />
          )
        }
      />
    </TooltipProvider>
  );
}
