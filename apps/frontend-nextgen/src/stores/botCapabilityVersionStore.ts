/** botCapabilityVersionStore — 能力集 mutation → 对话输入框缓存失效信号。
 *  只存「botId → 整数 version」的信号,不携带任何数据:能力集停用/启用/成员增删
 *  成功后 bump,输入框的 /skill、/mcp、/cli 菜单数据 hook 订阅 version 并入缓存
 *  key,变更即失效重拉(openspec link-capability-disable-to-chat-composer)。 */
import { create } from 'zustand';

interface BotCapabilityVersionState {
  /** 递增计数器按 botId 分槽;缺省 0,首个订阅者天然命中。 */
  versionByBot: Record<string, number>;
  bumpBotCapabilityVersion: (botId: string) => void;
}

export const useBotCapabilityVersionStore = create<BotCapabilityVersionState>((set) => ({
  versionByBot: {},
  bumpBotCapabilityVersion: (botId) =>
    set((state) => ({
      versionByBot: { ...state.versionByBot, [botId]: (state.versionByBot[botId] ?? 0) + 1 },
    })),
}));

/** 命令菜单数据 hook 用的订阅面:仅按 botId 选择,避免无关 state 触发重渲染。 */
export function useBotCapabilityVersion(botId: string | undefined): number {
  return useBotCapabilityVersionStore((state) =>
    botId === undefined ? 0 : state.versionByBot[botId] ?? 0,
  );
}

/** mutation 入口(非组件上下文)的写入面:bump 即令该 Bot 的命令菜单缓存失效。 */
export function bumpBotCapabilityVersion(botId: string): void {
  useBotCapabilityVersionStore.getState().bumpBotCapabilityVersion(botId);
}
