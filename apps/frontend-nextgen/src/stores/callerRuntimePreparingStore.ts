// Caller 模式首次会话的运行环境准备状态：建会话接口返回 409113（Caller
// runtime is preparing）时写入，成功后清除；失败保留错误供会话顶部引导条展示。
// 与创建链路同进程生命周期，不持久化、不做定时轮询。
import { create } from 'zustand';

export interface CallerRuntimePreparingEntry {
  /** 首次收到 409113 的时间，用于展示等待时长。 */
  startedAt: number;
  state: 'preparing' | 'failed';
  /** state=failed 时的用户可读错误。 */
  error?: string;
}

interface CallerRuntimePreparingState {
  byBotId: Record<string, CallerRuntimePreparingEntry | undefined>;
  start(botId: string): void;
  fail(botId: string, error: string): void;
  finish(botId: string): void;
}

export const useCallerRuntimePreparingStore = create<CallerRuntimePreparingState>((set) => ({
  byBotId: {},
  start: (botId) =>
    set((state) => ({
      byBotId: { ...state.byBotId, [botId]: { startedAt: Date.now(), state: 'preparing' } },
    })),
  fail: (botId, error) =>
    set((state) => {
      const previous = state.byBotId[botId];
      return {
        byBotId: {
          ...state.byBotId,
          [botId]: {
            startedAt: previous?.startedAt ?? Date.now(),
            state: 'failed',
            error,
          },
        },
      };
    }),
  finish: (botId) =>
    set((state) => {
      if (!(botId in state.byBotId)) return state;
      const next = { ...state.byBotId };
      delete next[botId];
      return { byBotId: next };
    }),
}));
