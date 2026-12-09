import type { ChatBotView } from '@/services/workspace/botSessionService';
import { fetchCallerInstanceStatus } from '@/services/workspace/callerRuntimeService';
import { useCallerRuntimePreparingStore } from '@/stores/callerRuntimePreparingStore';
import { useEffect, useState } from 'react';

export type CallerRuntimePhase = 'allocating' | 'starting' | 'ready';

export interface CallerRuntimeProgress {
  /** 判定源为目录下发的 call_type（caller/owner），不再运行时探测 caller-context。 */
  isCaller: boolean;
  /** 409113 等待链状态；undefined 表示尚未进入部署等待。 */
  state?: 'preparing' | 'failed';
  error?: string;
  /** 部署等待已持续的秒数，每秒推进，避免用户误判为卡死。 */
  elapsedSec: number;
  /** 实例准备阶段：分配中 / 启动中 / 已就绪。 */
  phase: CallerRuntimePhase;
}

/**
 * Caller 首次会话部署前引导的展示状态：等待时长 + 只读实例阶段轮询。
 *
 * 放在 Hook 层承接 store 与 service，组件只消费展示状态；轮询失败静默降级，
 * 不阻断创建主链路。
 */
export function useCallerRuntimeProgress(
  bot: ChatBotView | null,
  userId?: string | null,
): CallerRuntimeProgress {
  const botId = bot?.botId ?? '';
  const entry = useCallerRuntimePreparingStore((state) => state.byBotId[botId]);
  const isCaller = bot?.callType?.trim().toLowerCase() === 'caller';
  const [elapsedSec, setElapsedSec] = useState(0);
  const [phase, setPhase] = useState<CallerRuntimePhase>('allocating');

  // 准备态每秒刷新等待时长，让用户看到进度在推进而不是静止卡住。
  useEffect(() => {
    if (!entry || entry.state !== 'preparing') {
      setElapsedSec(0);
      return;
    }
    const tick = () => setElapsedSec(Math.max(0, Math.floor((Date.now() - entry.startedAt) / 1000)));
    tick();
    const timer = setInterval(tick, 1000);
    return () => clearInterval(timer);
  }, [entry?.startedAt, entry?.state]);

  // 只读轮询独立 Caller 实例状态：exists=false 表示仍在分配，exists=true 且
  // alive=false 表示实例已登记但运行环境启动中，alive=true 表示即将可进入。
  useEffect(() => {
    if (!bot || !userId || !entry || entry.state !== 'preparing') return;
    let active = true;
    const poll = async () => {
      try {
        const status = await fetchCallerInstanceStatus(bot.realBotId, {
          user_id: userId,
          owner_id: bot.ownerId,
        });
        if (!active) return;
        if (status?.alive) setPhase('ready');
        else if (status?.exists) setPhase('starting');
        else setPhase('allocating');
      } catch {
        // 状态观测失败不阻断创建链路；引导条继续展示等待时长。
      }
    };
    void poll();
    const timer = setInterval(() => void poll(), 2500);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [bot?.realBotId, bot?.ownerId, entry?.state, userId]);

  return { isCaller, state: entry?.state, error: entry?.error, elapsedSec, phase };
}
