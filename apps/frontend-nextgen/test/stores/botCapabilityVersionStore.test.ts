import {
  bumpBotCapabilityVersion,
  useBotCapabilityVersionStore,
} from '@/stores/botCapabilityVersionStore';
import { beforeEach, describe, expect, it } from '@jest/globals';

describe('botCapabilityVersionStore', () => {
  beforeEach(() => {
    useBotCapabilityVersionStore.setState({ versionByBot: {} });
  });

  it('初始:未知 botId 的 version 为 0', () => {
    expect(useBotCapabilityVersionStore.getState().versionByBot['b1'] ?? 0).toBe(0);
  });

  it('bump 后对应 botId 的 version 递增', () => {
    bumpBotCapabilityVersion('b1');
    expect(useBotCapabilityVersionStore.getState().versionByBot['b1']).toBe(1);
    bumpBotCapabilityVersion('b1');
    expect(useBotCapabilityVersionStore.getState().versionByBot['b1']).toBe(2);
  });

  it('bump 只影响目标 botId,无关 bot 互不干扰', () => {
    bumpBotCapabilityVersion('b1');
    bumpBotCapabilityVersion('b1');
    bumpBotCapabilityVersion('b2');
    const byBot = useBotCapabilityVersionStore.getState().versionByBot;
    expect(byBot['b1']).toBe(2);
    expect(byBot['b2']).toBe(1);
  });

  it('信号槽不携带任何数据:versionByBot 只含整数计数', () => {
    bumpBotCapabilityVersion('b1');
    const entries = Object.entries(useBotCapabilityVersionStore.getState().versionByBot);
    expect(entries).toEqual([['b1', 1]]);
  });
});
