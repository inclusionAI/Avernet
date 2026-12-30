import { backendRequest, BackendRequestError } from '@/services/backendApi/httpClient';
import type { BackendApiEnvelope } from '@/services/backendApi/types';
import type { ChatBotView } from './botSessionService';
import { resolveUserId } from './resolveUserId';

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
  async recover(bot: ChatBotView, userId: string, poll: boolean, signal: AbortSignal) {
    try {
      return await backendRequest<BackendApiEnvelope<{ ready: boolean; retrySubmission?: boolean }>>(
        path(bot, 'restart'), {
          method: 'POST', params: { ...params(bot, userId), poll }, signal, suppressErrorNotification: true,
        },
      );
    } catch (error) {
      // A 409 on submission means the lifecycle lock prevented acceptance.
      // Keep submitting until accepted, then only reconcile progress.
      if (!poll && error instanceof BackendRequestError && error.status === 409) {
        return { data: { ready: false, retrySubmission: true } };
      }
      throw error;
    }
  },
};
