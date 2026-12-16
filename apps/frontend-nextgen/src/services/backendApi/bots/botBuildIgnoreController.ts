/**
 * botBuildIgnoreController — 服务 Bot 构建排除规则 OpenAPI 写封装
 *
 * 对接 POST /openapi/v1/bots/{bot_id}/build-ignore（PR #5116 / 前端接入文档 2026-12-14）：
 *  - 外壳 code=200000 + data；data.paths 为保存后的**完整规则集合**（权威，消费方须整表
 *    替换、不追加），revision 为配置版本；重复 add / remove 不存在均为幂等成功（changed=false）。
 *  - body 仅 `{operation, path}`——混入 bot_id/entity_id/user_id/stage 等身份字段会被 422
 *    拒绝；user_id 由 userScopedParams 注入 query，调用方不得手工拼接。
 *  - path 为发布物相对路径（如 `workspace/cache/a.txt`），字面前缀命中（目录含整个子树），
 *    非 glob / 正则；非法形态由后端 409 business error 兜底。
 *  - 排除场景为行内错误呈现（409 提示改路径 / concurrent_update 后人工重试），固定
 *    suppressErrorNotification，不走全局 toast；失败不做自动重试（接口约定）。
 */
import { backendRequest } from '../httpClient';
import type { BackendApiEnvelope, BackendUnknownRecord } from '../types';
import { userScopedParams } from './botController';

/** 增删操作类型：remove 为取消排除（不是 delete，接入文档 §1）。 */
export type BuildIgnoreOperation = 'add' | 'remove';

/** POST body 契约（接入文档 §3）：仅 operation/path，额外字段 422。 */
export interface BotBuildIgnoreMutation {
  operation: BuildIgnoreOperation;
  /** 发布物相对路径（workspace/ 前缀形态，≤4096 字符） */
  path: string;
}

/** build-ignore 规则快照：GET（内部接口）与 POST（OpenAPI）共享同一 data 形态。 */
export interface BotBuildIgnoreData extends BackendUnknownRecord {
  success: boolean;
  scope: 'build';
  bot_id: string;
  entity_id?: string;
  /** 后端按 Bot 当前引擎解析，前端不要硬编码引擎枚举 */
  engine_type?: string;
  /** 只读默认构建排除（rsync 模式，不是用户 paths）。旧后端可省略。 */
  default_excludes?: string[];
  /** 保存后的完整规则集合；空配置为 [] */
  paths: string[];
  /** 配置修订号，实际增删时 +1 */
  revision?: number;
  /** POST 时表示本次是否实际增删（幂等成功为 false）；GET 固定 false */
  changed?: boolean;
  request_id?: string;
}

export interface BotBuildIgnoreQuery {
  /** 既有公开接口的目标归属定位参数；操作自己的 Bot 通常省略 */
  entity_id?: string;
  /** 归属寻址（协作/委托场景；与 botController 同源语义） */
  owner_id?: string;
}

export const botBuildIgnoreController = {
  updateBuildIgnore: (botId: string, mutation: BotBuildIgnoreMutation, query: BotBuildIgnoreQuery = {}) =>
    backendRequest<BackendApiEnvelope<BotBuildIgnoreData>>(`/openapi/v1/bots/${botId}/build-ignore`, {
      method: 'POST',
      // body 绝不含身份字段（422）；user_id 由 userScopedParams 注入 query
      data: mutation,
      params: userScopedParams({
        entity_id: query.entity_id,
        owner_id: query.owner_id,
      }),
      suppressErrorNotification: true,
    }),
};
