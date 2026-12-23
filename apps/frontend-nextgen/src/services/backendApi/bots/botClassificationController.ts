import { backendRequest } from '../httpClient';
import type { BackendApiEnvelope } from '../types';

/** 服务 bot 三档运行阶段；非服务 bot 为 null。与后端 BotClassification.stage 对齐。 */
export type BotClassificationStage = 'draft' | 'verify' | 'online';

export type BotClassification = {
  bot_id: string;
  bot_type: 'personal' | 'service' | 'desktop';
  stage?: BotClassificationStage | null;
};

export type BotClassificationResponse = BackendApiEnvelope<BotClassification>;

export type BotClassificationQueryItem = {
  bot_id: string;
  entity_id?: string;
};

export type BotClassificationQueryResult = BotClassification & {
  /** 仅请求携带复合寻址时回显；裸 bot_id 项为 null。 */
  entity_id?: string | null;
};

/** 最小分类接口仅要求登录，不要求 Bot owner/collaborator 权限。 */
export function getBotClassification(botId: string, entityId?: string) {
  return backendRequest<BotClassificationResponse>(`/openapi/v1/bots/${encodeURIComponent(botId)}/classification`, {
    method: 'GET',
    params: entityId ? { entity_id: entityId } : undefined,
    injectUserId: false,
  });
}

/** 批量分类查询：与单接口同口径（仅登录）。后端上限 100 项；未命中项静默省略。 */
export function queryBotClassifications(bots: BotClassificationQueryItem[], signal?: AbortSignal) {
  return backendRequest<BackendApiEnvelope<{ items: BotClassificationQueryResult[] }>>(
    '/openapi/v1/bots/classifications/queries',
    {
      method: 'POST',
      data: { bots },
      injectUserId: false,
      signal,
    },
  );
}
