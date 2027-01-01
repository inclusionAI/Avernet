import type { BotChannelInput } from '@/domain/botAdvancedConfig';
import { botBcnChannelController } from '@/services/backendApi/bots/botBcnChannelController';

export type { BcnBotBindingDto, BcnBotBindingsDto } from '@/services/backendApi/bots/botBcnChannelController';

export const botBcnChannelService = {
  async list(botId: string, ownerId: string) {
    const response = await botBcnChannelController.list(botId, ownerId);
    if (!response.data || !Array.isArray(response.data.items)) throw new Error('BCN 渠道响应缺少绑定列表');
    return response.data;
  },
  create(botId: string, ownerId: string, input: BotChannelInput) {
    return botBcnChannelController.create(botId, ownerId, {
      robot_code: input.robotCode?.trim() ?? '',
      client_id: input.clientId.trim(),
      client_secret: input.clientSecret.trim(),
      forward_sender_identity: Boolean(input.forwardSenderIdentity),
      final_display: input.finalOnly ? 'final_only' : 'merged',
      enable_streaming_cards: input.enableStreamingCards,
      card_template_id: input.cardTemplateId.trim(),
    });
  },
  remove: botBcnChannelController.remove,
};
