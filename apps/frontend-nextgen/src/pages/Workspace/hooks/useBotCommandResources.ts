import { listActiveFlatResources } from '@/services/workspace/botCapabilitySetService';
import { useBotCapabilityVersion } from '@/stores/botCapabilityVersionStore';
import { useMemo } from 'react';

type Resources = Awaited<ReturnType<typeof listActiveFlatResources>>;

/**
 * /mcp 与 /cli 的懒加载共享器。
 * 不做时间维度缓存(openspec link-capability-disable-to-chat-composer):每次打开子菜
 * 单都拉最新;共享范围=在途窗口——第一份请求尚未返回期间第二 kind 复用同一 pending,
 * 已返回后再打开即重新发起。能力集 mutation 经 bumpBotCapabilityVersion 使 version 变
 * 更,本 hook 随之重建闭包,在途旧请求的结果按 useMemo 版本键自然作废。
 */
export function useBotCommandResources(botId: string | undefined, ownerId: string | undefined, scope: string) {
  const capabilityVersion = useBotCapabilityVersion(botId);
  return useMemo(() => {
    let pending: Promise<Resources> | undefined;
    return async (kind: 'mcp' | 'cli') => {
      if (!botId || !scope) return [];
      // 在途去重:/mcp 展开的加载未完成时切入 /cli,复用同一次请求,不重复发起。
      pending ??= listActiveFlatResources(botId, ownerId).then(
        (data) => data,
        (error: unknown) => {
          // 失败不缓存:下次打开重新发起,错误交给 useBotSessionCommands 的提示链。
          pending = undefined;
          throw error;
        },
      ).finally(() => { pending = undefined; });
      return (await pending)[kind];
    };
  }, [botId, ownerId, scope, capabilityVersion]);
}
