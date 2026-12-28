import { backendRequest } from '../httpClient';
import type { BackendApiEnvelope } from '../types';
import { userScopedParams } from './botController';

/** The three conversation groups and every Bot-management space are independent lists. */
export type BotPinScope =
  | 'conversation:managed'
  | 'conversation:team'
  | 'conversation:friend'
  | `space:${string}`;

export interface BotPinItemDto {
  bot_id: string;
  scope: string;
  sort_order: number;
  gmt_modified?: string | null;
}

export interface BotPinListDto {
  scope: string;
  max_pins: number;
  items: BotPinItemDto[];
}

export interface BotPinStateDto {
  bot_id: string;
  scope: string;
  pinned: boolean;
  sort_order: number | null;
}

const BOT_PIN_ENDPOINT = '/openapi/v1/bots/pins';

/** Read one independent pin list in display order. */
export function listBotPins(scope: string, signal?: AbortSignal) {
  return backendRequest<BackendApiEnvelope<BotPinListDto>>(BOT_PIN_ENDPOINT, {
    method: 'GET',
    params: userScopedParams({ scope }),
    signal,
  });
}

/** Pin or unpin one Bot; the server is idempotent and enforces the 5-per-list cap. */
export function setBotPin(scope: string, botId: string, pinned: boolean) {
  return backendRequest<BackendApiEnvelope<BotPinStateDto>>(
    `${BOT_PIN_ENDPOINT}/${encodeURIComponent(botId)}`,
    {
      method: 'PUT',
      params: userScopedParams(),
      data: { scope, pinned },
    },
  );
}
