import {
  useBotSessionFilesFeature,
  type UseBotSessionFilesFeatureResult,
} from '@/pages/Workspace/hooks/useBotSessionFilesFeature';
import {
  resolveChatRuntimeStage,
  type BotChatSessionView,
  type ChatBotView,
} from '@/services/workspace/botSessionService';
import type { ReactNode } from 'react';

export function DebugChatFileFeatureScope({
  bot,
  session,
  userId,
  onClear,
  children,
}: {
  bot: ChatBotView;
  session: BotChatSessionView;
  userId: string;
  onClear: () => Promise<void>;
  children: (files: UseBotSessionFilesFeatureResult) => ReactNode;
}) {
  const files = useBotSessionFilesFeature(
    bot,
    session,
    userId,
    onClear,
    bot.botType === 'service' ? resolveChatRuntimeStage(bot) : undefined,
    // 调试抽屉不露「Bot 资源目录」Tab：Bot 完整目录已在同页「资源」tab 露出，
    // 抽屉只保留会话文件单视图（对话栏目不受影响）。
    { subjectScoped: false, botResourceTab: false },
  );
  return <>{children(files)}</>;
}
