/**
 * serviceBotOpsController — service-bot 内部 ops 路由封装（/api/service-bot/**）
 *
 * nextgen 首个 /api/service-bot 调用面。与 /openapi/v1 网关面不同：
 *  - 信封为内部 ops 方言 `{success, message, error_code?, data?}`——**没有** code 字段，
 *    HTTP 200 但 success=false 也是业务失败，不能套用 isEnvelopeFailure 的 6 位码语义
 *    （接入文档 §6：旧接口返回体与新接口不同，可能 HTTP200 但 success=false）。
 *  - 本期只承接 build-ignore 规则读取（GET publish/ops/build-ignore）——本次交付没有
 *    新增 OpenAPI GET（接入文档 §1），初次加载复用产品既有的内部读取能力。
 *  - query 为 bot_id + 稳定 entity_id（契约必填）；需要内部登录态，同源部署下凭 Cookie 通过
 *    nginx `/api/` 路由直达管理后端（deploy/nginx/default.conf.template）。
 */
import { backendRequest } from '../httpClient';
import type { BotBuildIgnoreData } from './botBuildIgnoreController';

/** 内部 ops 路由私有信封：HTTP 200 + success=false 为业务失败（无 code 字段）。 */
export interface ServiceBotOpsEnvelope<T> {
  success: boolean;
  message?: string;
  error_code?: number;
  data?: T | null;
}

export const SERVICE_BOT_OPS_BASE = '/api/service-bot';

export const serviceBotOpsController = {
  /**
   * 查询构建排除规则：GET publish/ops/build-ignore?bot_id=&entity_id=
   * 契约 entity_id 必填（稳定 entity id）；缺失由 Service 层阻断，不猜值。
   */
  getBuildIgnoreRules: (botId: string, entityId: string) =>
    backendRequest<ServiceBotOpsEnvelope<BotBuildIgnoreData>>(
      `${SERVICE_BOT_OPS_BASE}/publish/ops/build-ignore`,
      {
        method: 'GET',
        params: { bot_id: botId, entity_id: entityId, include_runtime_defaults: true },
        suppressErrorNotification: true,
      },
    ),
};
