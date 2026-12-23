import {
  getBotClassification,
  queryBotClassifications,
  type BotClassificationQueryItem,
  type BotClassificationStage,
} from '@/services/backendApi/bots/botClassificationController';
import { isEnvelopeSuccess } from '@/services/backendApi/types';
import { useErrorNotifyStore } from '@/stores/errorNotifyStore';

/**
 * 成员 actorId → bot 寻址拆分。BCS composite actor 形如 `botId:entityId`；
 * 无分隔符即裸 botId。human 前缀由调用方过滤，此处不越权处理。
 */
export function splitBotActorAddress(actorId: string): { botId: string; entityId?: string } {
  const separator = actorId.indexOf(':');
  const botId = separator === -1 ? actorId : actorId.slice(0, separator);
  const entityId = separator === -1 ? undefined : actorId.slice(separator + 1);
  if (!botId) throw new Error('Bot ID 不能为空');
  return { botId, entityId };
}

/** 成员级分类结果：bot 类型 + 服务 bot 当前阶段（非服务 bot stage 为 null）。 */
export interface BotMemberClassification {
  botType: 'personal' | 'service' | 'desktop';
  stage?: BotClassificationStage | null;
}

function keyOf(item: { bot_id: string; entity_id?: string | null }): string {
  return item.entity_id ? `${item.bot_id}:${item.entity_id}` : item.bot_id;
}

function cancelToast(failure: { toastKey?: string; alreadyHandled?: boolean }) {
  if (failure.toastKey) useErrorNotifyStore.getState().cancel(failure.toastKey);
}

// BCS 中存在不受 Backend 管理的 Bot，404 是正常分类结果，不弹默认错误提示。
function isNotFound(failure: unknown): boolean {
  return Boolean((failure as { status?: number })?.status === 404);
}

/**
 * 按成员 actorId 批量查询 bot 分类与阶段（一次请求覆盖整面板）。
 * - 未命中（后端省略）与本地跳过项不出现在返回 Map 中，调用方按缺省处理；
 * - 批量接口不可用（部署窗口内的 404）或请求失败时，降级为逐个单接口
 *   fan-out（旧后端单接口无 stage，自然回退 tags 快照链路），任何降级
 *   都不产生用户可见错误。
 */
export async function queryBotMemberClassifications(
  actorIds: string[],
  signal?: AbortSignal,
): Promise<Map<string, BotMemberClassification>> {
  const uniqueIds = [...new Set(actorIds.filter((id) => id && !id.startsWith('human_')))];
  const result = new Map<string, BotMemberClassification>();
  // 「default」是本地已知 personal bot，与单接口口径一致地跳过请求。
  for (const actorId of uniqueIds) {
    if (splitBotActorAddress(actorId).botId === 'default') {
      result.set(actorId, { botType: 'personal', stage: null });
    }
  }
  const toQuery = uniqueIds.filter((actorId) => !result.has(actorId));

  const fanOutSingle = async (): Promise<void> => {
    await Promise.all(
      toQuery.map(async (actorId) => {
        const { botId, entityId } = splitBotActorAddress(actorId);
        try {
          const response = await getBotClassification(botId, entityId);
          if (isEnvelopeSuccess(response) && response.data?.bot_type) {
            result.set(actorId, {
              botType: response.data.bot_type,
              stage: response.data.stage ?? null,
            });
          }
        } catch (error) {
          // 404 是正常缺席；其余失败按缺省处理，保持降级路径无用户可见错误。
          const failure = error as { status?: number; toastKey?: string };
          cancelToast(failure);
          if (!isNotFound(failure)) {
            // eslint-disable-next-line no-console
            console.warn('[botClassification] 批量降级单查失败', botId, failure?.status);
          }
        }
      }),
    );
  };

  if (!toQuery.length) return result;
  const items: BotClassificationQueryItem[] = toQuery.map((actorId) => {
    const { botId, entityId } = splitBotActorAddress(actorId);
    return entityId ? { bot_id: botId, entity_id: entityId } : { bot_id: botId };
  });
  try {
    const response = await queryBotClassifications(items, signal);
    if (!isEnvelopeSuccess(response)) throw new Error(response?.message || 'Bot 类型批量查询失败');
    for (const item of response.data?.items ?? []) {
      const classified: BotMemberClassification = {
        botType: item.bot_type,
        stage: item.stage ?? null,
      };
      // 后端按寻址去重回吐；同请求里 same 相寻址只会有一次，set 覆盖幂等。
      result.set(
        item.entity_id ? keyOf(item) : item.bot_id,
        classified,
      );
    }
  } catch (error) {
    const failure = error as { status?: number; toastKey?: string };
    if (isNotFound(failure) || failure?.status === undefined) {
      // 部署窗口内批量路由不存在（404）或网络失败 → 静默逐个降级，不弹该次错误。
      cancelToast(failure);
      await fanOutSingle();
    } else {
      // 其余服务端错误不是降级信号：让平台的错误面正常工作，本次仅缺省徽标。
      // eslint-disable-next-line no-console
      console.warn('[botClassification] 批量分类查询失败', failure?.status);
    }
  }
  return result;
}

export async function queryIsServiceBot(actorId: string): Promise<boolean> {
  if (actorId.startsWith('human_')) return false;
  const { botId, entityId } = splitBotActorAddress(actorId);
  if (botId === 'default') return false;
  try {
    const response = await getBotClassification(botId, entityId);
    if (!isEnvelopeSuccess(response) || !response.data?.bot_type) {
      throw new Error(response?.message || 'Bot 类型查询失败');
    }
    return response.data.bot_type === 'service';
  } catch (error) {
    const failure = error as { status?: number; toastKey?: string };
    // BCS 中存在不受 Backend 管理的 Bot，404 是正常分类结果，不弹默认错误提示。
    if (failure.status === 404) {
      cancelToast(failure);
      return false;
    }
    throw error;
  }
}
