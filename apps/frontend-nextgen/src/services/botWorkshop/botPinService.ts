import {
  listBotPins,
  setBotPin,
  type BotPinListDto,
  type BotPinStateDto,
} from '@/services/backendApi/bots/botPinController';

/**
 * Domain service boundary for Bot pin preferences.
 *
 * Hooks may not import API controllers directly (Component → Hook → Service →
 * API Controller); this is the service step shared by the conversation sidebar
 * and the Bot management page.
 */
export const botPinService = {
  async list(scope: string, signal?: AbortSignal): Promise<BotPinListDto | null> {
    const response = await listBotPins(scope, signal);
    return response.data ?? null;
  },
  async set(scope: string, botId: string, pinned: boolean): Promise<BotPinStateDto | null> {
    const response = await setBotPin(scope, botId, pinned);
    return response.data ?? null;
  },
};
