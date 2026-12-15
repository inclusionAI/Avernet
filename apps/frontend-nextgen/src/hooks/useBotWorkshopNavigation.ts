import { serializeConversationRoute } from '@/domain/conversation';
import type { BotDomain } from '@/services/botWorkshop';
import {
  buildDraftOrPrestableServiceCodingBotChatHref,
  getBotEntryAvailability,
  isDraftOrPrestableServiceCodingBot,
} from '@/services/botWorkshop/botPolicy';
import { resolveBotRuntimeStage } from '@/services/botWorkshop/botRuntimeStage';
import { workspaceService } from '@/services/workspace';
import { useBotWorkshopStore } from '@/stores/botWorkshopStore';
import { useWorkspaceStore } from '@/stores/workspaceStore';
import { history } from '@umijs/max';
import { useCallback } from 'react';
import { toast } from 'sonner';

export function useBotWorkshopNavigation() {
  const openDetail = useCallback((botOrId: BotDomain | string, type: 'view' | 'edit' = 'view') => {
    const id = typeof botOrId === 'string' ? botOrId : botOrId.id;
    const bot = typeof botOrId === 'string' ? undefined : botOrId;
    const params = new URLSearchParams({ type, id });
    if (bot) params.set('runtime_stage', resolveBotRuntimeStage(bot.lifecycle));
    if (bot?.ownerId) params.set('owner_id', bot.ownerId);
    history.push(`/bot-workshop/detail?${params.toString()}`);
  }, []);
  const openConversation = useCallback((bot: BotDomain) => {
    const currentBot =
      useBotWorkshopStore.getState().items.find((item) => item.id === bot.id && item.ownerId === bot.ownerId) ?? bot;
    if (currentBot.pendingRestart) {
      toast.info(getBotEntryAvailability(currentBot).disabledReason);
      return;
    }
    // Draft/verify service Coding Bots are absent from TeamClaw's online chat
    // directory. Route to AIXCoding's standalone app, which owns the
    // non-online service runtime.
    if (isDraftOrPrestableServiceCodingBot(bot)) {
      history.push(buildDraftOrPrestableServiceCodingBotChatHref(bot));
      return;
    }
    const current = useWorkspaceStore.getState();
    const user = current.identities.find((identity) => identity.kind === 'user');
    if (!user) {
      toast.error('用户身份未加载完成，请稍后重试');
      return;
    }
    const botId = bot.id.includes(':') || !bot.ownerId ? bot.id : `${bot.id}:${bot.ownerId}`;
    workspaceService.switchIdentity(user.id);
    const workspace = useWorkspaceStore.getState();
    workspace.setView('chat');
    workspace.selectBotSession(null);
    if (!workspace.expandedBotIds[botId]) workspace.toggleBotExpanded(botId);
    workspace.setBotExpandedSection(botId, 'mine');
    history.push(`/workspace/chat?${serializeConversationRoute({ section: 'managed', botId, origin: 'mine' })}`);
  }, []);
  return { openDetail, openConversation };
}
