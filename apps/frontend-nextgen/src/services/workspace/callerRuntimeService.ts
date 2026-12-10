import {
  getCallerInstanceStatus,
  type CallerInstanceStatusDto,
} from '@/services/backendApi/bots/botController';

/**
 * 只读观测当前用户 Caller 专属实例的分配/启动状态。
 *
 * 分层约束：页面组件不得直接依赖 backendApi；Caller 引导条经由
 * Hook（useCallerRuntimeProgress）→ Service（本文件）→ Controller 消费，
 * 保持 Component → Hook → Service → API Controller 的依赖方向。
 */
export async function fetchCallerInstanceStatus(
  botId: string,
  params: { user_id?: string; owner_id?: string } = {},
): Promise<CallerInstanceStatusDto | null> {
  const resp = await getCallerInstanceStatus(botId, params);
  return resp.data ?? null;
}
