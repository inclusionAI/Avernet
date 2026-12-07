/** useBotCallerMode —— Caller 模式判定（遗留问题：caller Bot 需明确标识 + 引导）。
 *
 * 判定口径（与 botSessionService 的行为分支一致，值不区分大小写）：
 *   - call_type 显式为 'caller' → true；显式为 'owner' → false（同步结论，零请求）；
 *   - call_type 缺省（新版目录接口族不下发该字段）→ 经编辑器 caller-context 兜底探测
 *     聚合判定 bot_call_type；探测失败（非 owner/collaborator 的 404 属正常契约态、
 *     网络异常）→ 按 false 落缓存不重试，且全程 suppressErrorNotification 零打扰。
 *
 * 缓存与订阅：模块级 cache + 单飞 in-flight 去重——侧边栏每 Bot 行与会话容器共享同一次
 * 探测结果；缓存刷新经 listeners 广播，各订阅 Hook 重渲染取新快照。
 */
import { botEditorService } from '@/services/botWorkshop/botEditorService';
import { useEffect, useState } from 'react';

/** key: `${botId}|${ownerId ?? ''}`；ownerId 参与寻址（好友/协作上下文），变化即换缓存槽。 */
const cache = new Map<string, boolean>();
const inflight = new Map<string, Promise<void>>();
const listeners = new Set<() => void>();

function emit() {
  for (const listener of listeners) listener();
}

/** Caller 模式判定：undefined = 尚无结论（兜底探测进行中，消费方按未标识渲染）。 */
export function useBotCallerMode(botId: string | null, ownerId?: string, callType?: string): boolean | undefined {
  const key = botId ? `${botId}|${ownerId ?? ''}` : null;
  const [, setTick] = useState(0);
  // 订阅缓存广播：其它订阅方（或本方）的探测落库后刷新本行快照。
  useEffect(() => {
    const listener = () => setTick((tick) => tick + 1);
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
    };
  }, []);
  useEffect(() => {
    if (!botId || !key) return;
    const explicit = callType?.trim().toLowerCase();
    if (explicit === 'caller' || explicit === 'owner') {
      const settled = explicit === 'caller';
      if (cache.get(key) !== settled) {
        cache.set(key, settled);
        emit();
      }
      return;
    }
    if (cache.has(key) || inflight.has(key)) return;
    const request = botEditorService
      .getCallerContext(botId, ownerId, { suppressErrorNotification: true })
      .then((context) => {
        cache.set(key, context.botCallType === 'caller');
      })
      .catch(() => {
        // 404（非协作关系的契约态）与网络失败同口径：按非 caller 落缓存，避免重试风暴。
        cache.set(key, false);
      })
      .finally(() => {
        inflight.delete(key);
        emit();
      });
    inflight.set(key, request);
  }, [botId, key, ownerId, callType]);
  return key ? cache.get(key) : undefined;
}
