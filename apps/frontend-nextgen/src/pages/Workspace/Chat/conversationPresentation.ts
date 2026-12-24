import { resolveBotRuntime } from '@/adapters/bot-runtime/resolveBotRuntime';
import { supportsBotSessionFiles } from '@/domain/botSessionFileCapability';
import {
  isAicodingConnectionEngine,
  type BotConnectionRuntime,
} from '@/services/workspace/botChatProvider';
import type { ChatBotView } from '@/services/workspace/botSessionService';

export type ConversationPresentationVariant =
  | 'standard'
  | 'friend-runtime-pending'
  | 'friend-coding-compat'
  | 'operator-debug';

export interface ConversationPresentation {
  variant: ConversationPresentationVariant;
  composerPlaceholder: string;
  composerExtensions: boolean;
  taskComposer: boolean;
  modelSelector: boolean;
  fileFeatures: boolean;
  resourceManager: boolean;
  sidePane: boolean;
}

const STANDARD_PRESENTATION: ConversationPresentation = {
  variant: 'standard',
  composerPlaceholder: '可使用 /file 引用文件、/skill 调用技能、/mcp 调用 MCP、/cli 调用 CLI',
  composerExtensions: true,
  taskComposer: true,
  modelSelector: true,
  fileFeatures: true,
  resourceManager: true,
  sidePane: true,
};

const FRIEND_RUNTIME_PENDING_PRESENTATION: ConversationPresentation = {
  variant: 'friend-runtime-pending',
  composerPlaceholder: '连接 Bot 后即可开始对话',
  composerExtensions: false,
  taskComposer: false,
  modelSelector: false,
  fileFeatures: false,
  resourceManager: false,
  sidePane: false,
};

const FRIEND_CODING_COMPAT_PRESENTATION: ConversationPresentation = {
  variant: 'friend-coding-compat',
  composerPlaceholder: '请输入你的问题或任务',
  composerExtensions: false,
  taskComposer: false,
  modelSelector: false,
  fileFeatures: false,
  resourceManager: false,
  sidePane: false,
};

/** 他人会话旧版式调试只开放文本发送，不扩大成会话运维入口。 */
export const OPERATOR_DEBUG_PRESENTATION: ConversationPresentation = {
  variant: 'operator-debug',
  composerPlaceholder: '以运维身份发送调试消息',
  composerExtensions: false,
  taskComposer: false,
  modelSelector: false,
  fileFeatures: false,
  resourceManager: false,
  sidePane: false,
};

/** 好友 Bot（非 Coding）连接后的展示：能力位沿用标准形态（/file 会话文件引用可用），
 *  但无 /skill 命令（canUseSkills 排除好友 Bot；skills 清单接口在 useBotSkills 内已对
 *  isFriendBot 短路不请求），placeholder 不提示 /skill（2026-11-04 用户反馈修正）。 */
const FRIEND_STANDARD_PRESENTATION: ConversationPresentation = {
  ...STANDARD_PRESENTATION,
  composerPlaceholder: '可使用 /file 引用文件',
};

function metadataSuggestsFriendCodingBot(bot: ChatBotView): boolean {
  const runtime = resolveBotRuntime({
    botId: bot.botId,
    engine: bot.engine,
    templateType: bot.templateType,
    templateName: bot.templateName,
    botType: bot.botType,
  });
  return runtime.isAgentCodingBot;
}

/**
 * 好友 Bot 使用两阶段展示判定：目录 metadata 仅用于提前识别 Coding Bot，
 * /connection.engine 返回后覆盖目录推断。目录无法确认时先关闭普通 CC 扩展能力，
 * 避免连接完成前请求 /skills、资源管理或副屏能力。
 */
export function resolveConversationPresentation(
  bot: ChatBotView | null,
  connectionRuntime: BotConnectionRuntime = { resolved: false, engine: null },
): ConversationPresentation {
  if (!bot?.isFriendBot) return {
    ...STANDARD_PRESENTATION,
    resourceManager: supportsBotSessionFiles(bot),
    composerPlaceholder: supportsBotSessionFiles(bot)
      ? STANDARD_PRESENTATION.composerPlaceholder : '可使用 /skill 调用技能、/mcp 调用 MCP、/cli 调用 CLI',
  };

  if (connectionRuntime.resolved) {
    return isAicodingConnectionEngine(connectionRuntime.engine)
      ? FRIEND_CODING_COMPAT_PRESENTATION
      : {
        ...FRIEND_STANDARD_PRESENTATION,
        resourceManager: supportsBotSessionFiles(bot),
        composerPlaceholder: supportsBotSessionFiles(bot)
          ? FRIEND_STANDARD_PRESENTATION.composerPlaceholder : '请输入你的问题或任务',
      };
  }

  return metadataSuggestsFriendCodingBot(bot) ? FRIEND_CODING_COMPAT_PRESENTATION : FRIEND_RUNTIME_PENDING_PRESENTATION;
}
