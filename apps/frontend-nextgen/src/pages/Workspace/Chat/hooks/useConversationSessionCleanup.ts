import { getCapabilities } from '@/capabilities';
import { matchesSessionNamePattern } from '@/domain/conversation/sessionNamePattern';
import type {
  ConversationBotSection,
  ConversationBotView,
  ConversationOrigin,
  ConversationSessionScope,
} from '@/domain/conversation/types';
import { botSessionService, type BotChatSessionView } from '@/services/workspace/botSessionService';
import { conversationService } from '@/services/workspace/conversationService';
import { conversationSessionActionService } from '@/services/workspace/conversationSessionActionService';
import { useConversationStore } from '@/stores/conversationStore';
import { useCallback } from 'react';

/** 单页扫描上限：一次批量清理最多读取 10 页 × 100 条，避免无界翻页。 */
export const CLEANUP_PAGE_SIZE = 100;
export const CLEANUP_MAX_PAGES = 10;

export interface ConversationSessionCleanupPreviewInput {
  botId: string;
  section: ConversationBotSection;
  origin: ConversationOrigin;
  scope: ConversationSessionScope;
  pattern: string;
}

export interface ConversationSessionCleanupPreview {
  ok: boolean;
  message: string;
  /** 命中模式的会话（已按模式过滤）。 */
  items: BotChatSessionView[];
  /** 本次实际读取的会话条数，用于向用户说明扫描范围。 */
  scanned: number;
  /** 达到分页上限时仍有更多会话未读取。 */
  truncated: boolean;
}

export interface ConversationSessionCleanupRemoveInput {
  botId: string;
  section: ConversationBotSection;
  sessionIds: string[];
}

export interface ConversationSessionCleanupRemoveResult {
  ok: boolean;
  deleted: number;
  failed: number;
  message: string;
}

export interface ConversationSessionCleanupModel {
  preview(input: ConversationSessionCleanupPreviewInput): Promise<ConversationSessionCleanupPreview>;
  remove(input: ConversationSessionCleanupRemoveInput): Promise<ConversationSessionCleanupRemoveResult>;
}

function emptyPreview(message: string): ConversationSessionCleanupPreview {
  return { ok: false, message, items: [], scanned: 0, truncated: false };
}

function emptyRemove(message: string): ConversationSessionCleanupRemoveResult {
  return { ok: false, deleted: 0, failed: 0, message };
}

/**
 * 历史会话按名称批量清理：先有界扫描该 Bot 的会话并返回预览，再按选中 id 逐条删除。
 *
 * 只允许当前用户自己发起（origin=mine）且未归档的普通会话范围。预览是只读动作；
 * 删除复用既有单会话删除通道（Coding Bot 走宿主 runSessionAction，普通 Bot 走
 * botSessionService.deleteSession），不新增后端接口，也不触碰他人会话。
 */
export function useConversationSessionCleanup(options: {
  userId: string | null;
  findView: (botId: string, section?: ConversationBotSection) => ConversationBotView | undefined;
}): ConversationSessionCleanupModel {
  const { userId, findView } = options;

  const preview = useCallback(
    async (input: ConversationSessionCleanupPreviewInput): Promise<ConversationSessionCleanupPreview> => {
      const { botId, section, origin, scope, pattern } = input;
      if (!userId) return emptyPreview('未获取到当前用户身份，无法批量清理会话。');
      if (origin !== 'mine') return emptyPreview('只能清理当前用户自己发起的会话。');
      if (scope === 'archived') return emptyPreview('已归档会话不参与按名称清理，请先恢复后再操作。');
      const trimmedPattern = pattern.trim();
      if (!trimmedPattern) return emptyPreview('请输入会话名称的模糊匹配模式。');
      const view = findView(botId, section);
      if (!view) return emptyPreview('未找到目标 Bot，请刷新后重试。');

      const matches: BotChatSessionView[] = [];
      const seen = new Set<string>();
      let scanned = 0;
      let truncated = false;

      for (let page = 1; page <= CLEANUP_MAX_PAGES; page += 1) {
        const result =
          section === 'friend'
            ? await conversationService.listFriendBotSessions(view.bot, userId, page, CLEANUP_PAGE_SIZE, 'all')
            : await conversationService.listManagedSessions(
                view.bot,
                userId,
                scope,
                page,
                CLEANUP_PAGE_SIZE,
                '',
                undefined,
                origin,
              );
        if (!result.ok) {
          return { ok: false, message: result.error.friendlyMessage, items: [], scanned, truncated: false };
        }
        const rows = result.data.items;
        scanned += rows.length;
        for (const row of rows) {
          if (seen.has(row.sessionId)) continue;
          seen.add(row.sessionId);
          if (matchesSessionNamePattern(row.title, trimmedPattern)) matches.push(row);
        }
        const hasMore = result.data.hasMore ?? (rows.length >= CLEANUP_PAGE_SIZE && scanned < result.data.total);
        if (!hasMore || rows.length === 0) break;
        if (page === CLEANUP_MAX_PAGES) truncated = true;
      }

      return { ok: true, message: '', items: matches, scanned, truncated };
    },
    [userId, findView],
  );

  const remove = useCallback(
    async (input: ConversationSessionCleanupRemoveInput): Promise<ConversationSessionCleanupRemoveResult> => {
      const { botId, section, sessionIds } = input;
      if (!userId) return emptyRemove('未获取到当前用户身份，无法批量删除会话。');
      const view = findView(botId, section);
      if (!view) return emptyRemove('未找到目标 Bot，请刷新后重试。');
      const uniqueIds = Array.from(new Set(sessionIds.filter((id) => Boolean(id))));
      if (!uniqueIds.length) return { ok: true, deleted: 0, failed: 0, message: '没有选中的会话。' };

      let deleted = 0;
      let failed = 0;
      let firstError = '';
      for (const sessionId of uniqueIds) {
        try {
          if (view.bot.isAgentCodingBot) {
            const host = getCapabilities().getCodingBotConversationHost().value;
            if (!host?.runSessionAction) {
              failed += 1;
              firstError ||= 'Coding Bot 会话操作通道未就绪，请稍后重试。';
              continue;
            }
            const result = await host.runSessionAction({
              botId: view.bot.realBotId,
              userId,
              ownerId: view.bot.ownerId,
              action: { type: 'delete', sessionId },
            });
            if (!result.ok) {
              failed += 1;
              firstError ||= result.message;
              continue;
            }
          } else {
            const result = await botSessionService.deleteSession(view.bot, userId, sessionId);
            if (!result.ok) {
              failed += 1;
              firstError ||= result.error.friendlyMessage;
              continue;
            }
          }
          conversationSessionActionService.apply({ bot: view.bot, section, userId, sessionId }, { type: 'delete' });
          deleted += 1;
        } catch {
          failed += 1;
          firstError ||= '会话删除请求失败，请稍后重试。';
        }
      }

      if (deleted > 0) {
        const store = useConversationStore.getState();
        store.invalidateBotSessionList(botId);
        if (
          store.selectedBotId === botId &&
          store.selectedSection === section &&
          store.selectedSessionId &&
          uniqueIds.includes(store.selectedSessionId)
        ) {
          store.selectConversation({
            botId,
            section,
            origin: 'mine',
            scope: store.selectedScope,
            friendUserId: null,
            sessionId: null,
          });
        }
      }

      const message =
        failed === 0
          ? `已删除 ${deleted} 个会话。`
          : `已删除 ${deleted} 个会话，${failed} 个失败。${firstError ? ` ${firstError}` : ''}`;
      return { ok: failed === 0, deleted, failed, message };
    },
    [userId, findView],
  );

  return { preview, remove };
}
