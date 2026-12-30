import { Badge } from '@/components/ui';
import { getBotEngineLabel } from '@/domain/botEngine';
import type { ChatBotView } from '@/services/workspace/botSessionService';
import { cn } from '@/utils/cn';

interface ConversationBotRuntimeBadgeProps {
  bot: ChatBotView;
  /** 引擎徽章的行内让位控制类，由 Bot 行注入；Caller 身份徽章保持可见。 */
  className?: string;
}

/** 引擎/产品类型使用中性色，Caller 身份按照 PRD 使用品牌色。 */
export function ConversationBotRuntimeBadge({ bot, className }: ConversationBotRuntimeBadgeProps) {
  const label = bot.isAgentCodingBot ? 'AgentCoding' : getBotEngineLabel(bot.engine);

  const caller = bot.callType?.toLowerCase() === 'caller';
  if (!label && !caller) return null;

  return (
    /*
      标签宽度契约:
      - 不再使用固定比例上限,优先按自然宽度展示完整类型文案;
      - 引擎徽章优先收缩并省略，操作按钮出现时可由调用方隐藏；
      - Caller 身份徽章保留完整文案，窄行由 Bot 名称适度让位。
    */
    <>
      {label && (
        <Badge
          className={cn(
            'block min-w-0 max-w-full shrink-[4] truncate rounded px-1.5 py-0.5 text-[10px] font-normal leading-3 @max-[8.5rem]/conversation-bot-title:hidden',
            className,
          )}
        >
          {label}
        </Badge>
      )}
      {caller && (
        <Badge
          className="shrink-0 rounded-[4px] bg-brand/10 px-1 py-px text-[10px] font-medium leading-3 text-brand"
          aria-label={`${bot.displayName}已开启 Caller 模式`}
          title="该 Bot 的部分工具已开启 Caller 模式，使用这些工具时将以你的身份和权限执行。"
        >
          Caller 模式
        </Badge>
      )}
    </>
  );
}
