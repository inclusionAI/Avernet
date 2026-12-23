import { requestBotPolicy } from '@/services/backendApi/collaboration/botPolicyController';
import { isEnvelopeSuccessAnyDialect } from '@/services/backendApi/types';

/**
 * 读取/保存 Owner 的公开群使用授权。
 *
 * 读取失败、信封失败、响应 ID 不完全一致或布尔键缺失/类型不符都抛错——
 * 这些状态都不是 `false`，调用方据此只禁用该设置并提供重试。禁止用 `Boolean` 转换错误体。
 */
async function policy(id: string, value: boolean | undefined, signal?: AbortSignal): Promise<boolean> {
  const reply = await requestBotPolicy(id, value, signal);
  if (
    !isEnvelopeSuccessAnyDialect(reply) ||
    reply.data?.bot_id !== id ||
    typeof reply.data.allow_public_workflow_usage !== 'boolean'
  ) {
    throw new Error('无法确认授权状态');
  }
  return reply.data.allow_public_workflow_usage;
}

export const getBotPolicy = (id: string, signal?: AbortSignal) => policy(id, undefined, signal);
export const patchBotPolicy = (id: string, v: boolean, signal?: AbortSignal) => policy(id, v, signal);
