import { backendRequest, BackendRequestError } from '../httpClient';
import { isEnvelopeSuccess, type BackendApiEnvelope } from '../types';
import { userScopedParams } from './botController';

export interface BcnBotBindingDto {
  id: string;
  target_id: string;
  account_ref: string;
  env: string;
  status: string;
  created_at: number | string | null;
  managed_channel_id: number | null;
  config: {
    robot_code?: string;
    client_id?: string;
    forward_sender_identity?: boolean;
    final_display?: 'merged' | 'final_only';
    send_mode?: { mode: 'normal' | 'streaming_card'; card_template_id?: string };
  };
}
export interface BcnBotBindingsDto {
  items: BcnBotBindingDto[];
  target_id: string;
  callback_url: string;
}
export interface BcnBotBindingInput {
  robot_code: string;
  client_id: string;
  client_secret: string;
  forward_sender_identity: boolean;
  final_display: 'merged' | 'final_only';
  enable_streaming_cards: boolean;
  card_template_id: string;
}

const path = (botId: string) => `/openapi/v1/bots/${encodeURIComponent(botId)}/channels/bcn-bindings`;
export const botBcnChannelController = {
  list: (botId: string, ownerId: string) =>
    backendRequest<BackendApiEnvelope<BcnBotBindingsDto>>(path(botId), {
      method: 'GET',
      params: userScopedParams({ owner_id: ownerId }),
    }),
  async create(botId: string, ownerId: string, data: BcnBotBindingInput) {
    const response = await backendRequest<BackendApiEnvelope<BcnBotBindingDto>>(path(botId), {
      method: 'POST',
      params: userScopedParams({ owner_id: ownerId }),
      data,
      suppressErrorNotification: true, // 新建表单内展示，避免重复提示。
    });
    if (!isEnvelopeSuccess(response)) {
      throw new BackendRequestError(response?.message || '钉钉机器人绑定失败', {
        apiPath: path(botId),
        data: response,
      });
    }
    return response;
  },
  remove: (botId: string, ownerId: string, id: string) =>
    backendRequest(`${path(botId)}/${encodeURIComponent(id)}`, {
      method: 'DELETE',
      params: userScopedParams({ owner_id: ownerId }),
    }),
};
