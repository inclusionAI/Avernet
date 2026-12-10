/**
 * botFileCountController — Bot 目录文件数统计 OpenAPI 封装
 *
 * 对接 GET /openapi/v1/bots/{bot_id}/file-count（PR #5021 / REL20261210 契约）：
 *  - 外壳 code=200000 + data（data.success 只表示「全部实例调用成功」，不代表扫描完成；
 *    完整性由逐实例 complete/timed_out 判定，消费见 trialPublishPreflight）。
 *  - user_id 由 userScopedParams 按既有 OpenAPI 规范注入，调用方不得手工拼接。
 *  - 失败语义走原生透出：HTTP 非 2xx 由协议层抛 BackendRequestError（status 保留供
 *    归一层做 404 未部署判定）；HTTP 2xx 但信封非成功段由消费方按
 *    isEnvelopeFailure(response) || !response.data 处理。
 *  - 预检场景为行内错误呈现，固定 suppressErrorNotification，不走全局 toast。
 */
import { backendRequest } from '../httpClient';
import type { BackendApiEnvelope, BackendUnknownRecord } from '../types';
import { userScopedParams } from './botController';

export type BotFileCountMode = 'raw' | 'effective';
export type BotFileCountStage = 'draft' | 'verify' | 'online';
export type BotFileCountInstanceStatus = 'success' | 'failed' | 'timeout';

/** 单实例统计结果（OPENAPI.md §4；success 行的 complete/timed_out 为新契约完整性字段）。 */
export interface BotFileCountInstance extends BackendUnknownRecord {
  provider: 'baas' | 'arca';
  binding_id?: number;
  instance_id: string;
  path?: string;
  status: BotFileCountInstanceStatus;
  file_count: number | null;
  skills_local_file_count: number | null;
  timeout_seconds?: number;
  elapsed_ms?: number;
  complete?: boolean;
  timed_out?: boolean;
  error_code?: string;
}

export interface BotFileCountData extends BackendUnknownRecord {
  success: boolean;
  scope?: 'current_instances';
  stage?: BotFileCountStage;
  path?: string;
  request_id?: string;
  timeout_seconds?: number;
  results: BotFileCountInstance[];
  count_mode?: BotFileCountMode;
  rule_source?: 'build_ignore';
  ignore_revision?: number;
}

export interface BotFileCountQuery {
  /** 归属寻址（协作/委托场景；与 advanceLifecycle 同源语义） */
  owner_id?: string;
  /** 所选运行实例目录路径；发布预检固定传 PUBLISH_RESOURCE_ROOT_DIR */
  path: string;
  stage?: BotFileCountStage;
  /** 发布预览必须显式传 effective（应用已保存 build-ignore 规则快照） */
  count_mode?: BotFileCountMode;
  /** 单实例扫描预算秒数（后端约束 0 < t ≤ 120，缺省 2.0）；预检放宽到 5 秒 */
  timeout_seconds?: number;
}

export const botFileCountController = {
  getBotFileCount: (botId: string, query: BotFileCountQuery) =>
    backendRequest<BackendApiEnvelope<BotFileCountData>>(`/openapi/v1/bots/${botId}/file-count`, {
      method: 'GET',
      // user_id 由 userScopedParams 注入；owner_id 缺省时按 Bot OpenAPI 归属寻址语义省略
      params: userScopedParams({
        owner_id: query.owner_id,
        path: query.path,
        stage: query.stage,
        count_mode: query.count_mode,
        timeout_seconds: query.timeout_seconds,
      }),
      suppressErrorNotification: true,
    }),
};
