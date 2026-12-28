// 对话工作台目录与会话 Service(设计依据:docs/specs/2026-09-24-workspace-conversation-navigation-refactor.md)。
// 组合 botSessionService / collaborationCandidateService 的既有映射,不重复协议转换。
// 由调用方(Hook)传入已鉴权的 Human ID,本 Service 不读取任何 Store / 路由。
import { resolveBotRuntime } from '@/adapters/bot-runtime/resolveBotRuntime';
import { getCapabilities } from '@/capabilities';
import { supportsBotSessionFavorites } from '@/domain/botEngine';
import { codingSessionOriginOf } from '@/domain/conversation/codingSessionOwnership';
import type {
  ConversationOrigin,
  ConversationSessionRequestRange,
  ConversationSessionScope,
} from '@/domain/conversation/types';
import {
  BOT_SESSION_PAGE_SIZE,
  botSessionService,
  splitBotId,
  type BotSessionPageView,
  type ChatBotView,
} from './botSessionService';
import { collaborationCandidateService, type CollaborationBotView } from './collaborationCandidateService';
import type { DomainResult } from './identityService';
import { listConversationSource } from './conversationSourceService';
import { deleteFriendConnection } from '@/services/backendApi/collaboration/collaborationFriendConnectionController';

export interface ConversationDirectoryResult {
  /** 当前用户管理的 Bot;包含 AgentCoding Bot,行点击走专用 coding-chat 入口。 */
  managedBots: ChatBotView[];
  /** Human→Bot 好友 Bot,统一带 isFriendBot 标记。 */
  friendBots: ChatBotView[];
}

function toConversationFriendBotView(view: CollaborationBotView): ChatBotView {
  const { realBotId, ownerId } = splitBotId(view.id);
  const runtime = resolveBotRuntime({
    botId: realBotId,
    engine: view.engine,
    botType: view.botType,
    templateType: view.templateType,
    templateName: view.templateName,
  });
  return {
    botId: view.id,
    realBotId,
    ownerId,
    displayName: view.name,
    avatarUrl: view.avatarUrl,
    online: view.online,
    status: view.botStatus,
    reachability: view.reachability,
    chatable: view.detailsResolved !== false && !(view.botType === 'service' && view.onlineAvailable === false),
    engine: view.engine,
    botType: view.botType,
    onlineAvailable: view.onlineAvailable,
    detailsResolved: view.detailsResolved,
    isFriendBot: true,
    isAgentCodingBot: runtime.isAgentCodingBot,
    // Caller 模式标记透传(openspec add-iam-caller-runtime-target);缺失保持 undefined。
    callType: view.callType,
  };
}

const CODING_SESSION_SCAN_PAGE_SIZE = 100;
const CODING_SESSION_MAX_SCAN_PAGES = 20;

/**
 * AgentCoding Bot 的 mine/others/collab/favorite 全部沿用 AgentCoding 原生三分类：
 * 后端不接收 source 窗口，前端按 session id 中的创建者归档。这样 BCS-CLI 等
 * AgentCoding 特殊身份不会落入通用 OpenAPI source 的兼容规则。
 * 非 AgentCoding Bot 保持 listConversationSource，不受该分类影响。
 *
 * 后续维护者（包括 AI）不要把这条分支“简化”回 listConversationSource，
 * 也不要给 AgentCoding 的 OpenAPI 请求补 source 参数；详见 OCB 的
 * apps/frontend-nextgen/docs/agent-coding/README.md。
 */
async function listCodingSessionsByOrigin(
  bot: ChatBotView,
  userId: string,
  scope: ConversationSessionScope,
  origin: ConversationOrigin,
  page: number,
  pageSize: number,
  sessionKey: string,
  range?: ConversationSessionRequestRange,
): Promise<DomainResult<BotSessionPageView>> {
  const matching: BotSessionPageView['items'] = [];
  const targetEnd = page * pageSize;
  const isSessionHidden = getCapabilities().getCodingBotConversationHost().value?.isSessionHidden;
  let rawPage = 1;
  let exhausted = false;

  while (matching.length < targetEnd && rawPage <= CODING_SESSION_MAX_SCAN_PAGES) {
    const result =
      scope === 'favorite' && supportsBotSessionFavorites(bot.engine)
        ? await botSessionService.listFavoriteSessionsPage(
            bot,
            userId,
            rawPage,
            CODING_SESSION_SCAN_PAGE_SIZE,
            range,
            false,
          )
        : await botSessionService.listSessionsPage(
            bot,
            userId,
            rawPage,
            CODING_SESSION_SCAN_PAGE_SIZE,
            sessionKey,
            range,
            false,
          );
    if (!result.ok) return result;

    matching.push(
      ...result.data.items.filter(
        (session) => !isSessionHidden?.(session) && codingSessionOriginOf(session.sessionId, userId) === origin,
      ),
    );
    exhausted =
      result.data.items.length < CODING_SESSION_SCAN_PAGE_SIZE ||
      rawPage * CODING_SESSION_SCAN_PAGE_SIZE >= result.data.total;
    if (exhausted) break;
    rawPage += 1;
  }

  const items = matching.slice((page - 1) * pageSize, targetEnd);
  // 未扫到尾时只暴露“至少还有一页”的有界 total；真正到尾后再给精确过滤总数。
  const total = exhausted ? matching.length : Math.max(targetEnd + 1, matching.length + 1);
  const data = { items, total };
  return { ok: true, data };
}

export const conversationService = {
  /** 会话目录:管理 Bot 走自有 Bot 接口,好友 Bot 走 Friend Connections + metadata 补详情。 */
  async listDirectory(userId: string): Promise<DomainResult<ConversationDirectoryResult>> {
    const [ownedResult, friendsResult] = await Promise.all([
      botSessionService.listOwnedBotsWithMeta(userId),
      collaborationCandidateService.listFriends(userId, {
        actorType: 'human',
        offset: 0,
        limit: 100,
      }),
    ]);
    if (!ownedResult.ok) return { ok: false, error: ownedResult.error };
    // 好友 Bot 加载失败降级为空列表,管理 Bot 目录仍可用;失败提示由 Hook 层负责。
    return {
      ok: true,
      data: {
        managedBots: ownedResult.data.bots,
        friendBots: friendsResult.ok ? friendsResult.data.items.map(toConversationFriendBotView) : [],
      },
    };
  },

  /** 管理 Bot(origin=mine)会话分页;scope=favorite 走收藏会话接口(不携带 session_key)。 */
  async listManagedSessions(
    bot: ChatBotView,
    userId: string,
    scope: ConversationSessionScope,
    page: number = 1,
    pageSize: number = BOT_SESSION_PAGE_SIZE,
    sessionKey: string = '',
    range?: ConversationSessionRequestRange,
    origin: ConversationOrigin = 'mine',
    cursor?: string | null,
  ): Promise<DomainResult<BotSessionPageView>> {
    if (bot.isAgentCodingBot) {
      return listCodingSessionsByOrigin(bot, userId, scope, origin, page, pageSize, scope === 'all' ? '' : sessionKey, range);
    }
    if (origin === 'collab') return { ok: true, data: { items: [], total: 0 } };
    const rangeArgs: [] | [ConversationSessionRequestRange] = range ? [range] : [];
    if (scope === 'favorite' && supportsBotSessionFavorites(bot.engine)) {
      return botSessionService.listFavoriteSessionsPage(bot, userId, page, pageSize, ...rangeArgs);
    }
    return listConversationSource(bot, userId, origin, page, pageSize, sessionKey, range, cursor);
  },

  /** Human→Bot 对话会话分页：当前 Human 同时作为 user_id 与 f_user_id；
   *  scope=favorite 走收藏接口,supportsBotSessionFavorites 保留引擎能力边界(TEClaw 回退普通列表)。 */
  async listFriendBotSessions(
    bot: ChatBotView,
    userId: string,
    page: number = 1,
    pageSize: number = BOT_SESSION_PAGE_SIZE,
    scope: ConversationSessionScope = 'all',
    sessionKey: string = '',
    range?: ConversationSessionRequestRange,
  ): Promise<DomainResult<BotSessionPageView>> {
    const friendBot = { ...bot, isFriendBot: true };
    const rangeArgs: [] | [ConversationSessionRequestRange] = range ? [range] : [];
    if (scope === 'favorite' && supportsBotSessionFavorites(bot.engine)) {
      return botSessionService.listFavoriteSessionsPage(friendBot, userId, page, pageSize, ...rangeArgs);
    }
    const result = await botSessionService.listSessionsPage(
      friendBot,
      userId,
      page,
      pageSize,
      sessionKey,
      ...rangeArgs,
    );
    return result;
  },

  /** 移除好友关系(移除好友动线的 Service 层封装,Hook 经此调用 API):主体为登录用户,
   *  目标由 query 指定(契约 delete_friend_connection);静默解除、幂等,失败由调用方收敛提示。 */
  removeFriendConnection(botId: string, signal?: AbortSignal) {
    return deleteFriendConnection({ target_actor_type: 'bot', target_actor_id: botId }, signal);
  },
};
