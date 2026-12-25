import { backendRequest } from '@/services/backendApi/httpClient';
import type { BackendApiEnvelope } from '@/services/backendApi/types';
import { resolveUserId, type ChatBotView } from './botSessionService';

function path(bot: ChatBotView, operation: string) {
  return '/openapi/v1/bots/' + encodeURIComponent(bot.realBotId) + '/caller-instance/' + operation;
}

function params(bot: ChatBotView, userId: string) {
  return { user_id: resolveUserId(userId), owner_id: bot.ownerId };
}

export const callerConversationRuntimeService = {
  observe(bot: ChatBotView, userId: string, signal: AbortSignal) {
    return backendRequest<BackendApiEnvelope<{ exists: boolean; alive: boolean; preparing: boolean }>>(
      path(bot, 'conversation-status'), {
        params: params(bot, userId), signal, suppressErrorNotification: true,
      },
    );
  },
  recover(bot: ChatBotView, userId: string, poll: boolean, signal: AbortSignal) {
    return backendRequest<BackendApiEnvelope<{ ready: boolean }>>(
      path(bot, 'restart'), {
        method: 'POST', params: { ...params(bot, userId), poll }, signal, suppressErrorNotification: true,
      },
    );
  },
};
