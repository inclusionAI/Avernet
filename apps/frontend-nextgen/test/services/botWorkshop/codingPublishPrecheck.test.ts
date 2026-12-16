import { shouldSkipTrialPublishFileCheck } from '@/components/BotWorkshop/BotCard/botManagementPolicy';
import type { BotDomain } from '@/services/botWorkshop';

describe('Coding 服务 Bot 对齐发布预检入口', () => {
  it.each(['openclaw', 'aicoding', 'claude_code', ' AICoding '])('%s 启用预检', (engine) => {
    expect(shouldSkipTrialPublishFileCheck({ runtime: { engine } } as BotDomain)).toBe(false);
  });
  it.each(['teclaw', 'hermes', 'deepseek_harness', undefined])('%s 保留跳过', (engine) => {
    expect(shouldSkipTrialPublishFileCheck({ runtime: { engine } } as BotDomain)).toBe(true);
  });
});
