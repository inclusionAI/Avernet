import { backendRequest } from '@/services/backendApi/httpClient';
import { serviceBotOpsController } from '@/services/backendApi/bots/serviceBotOpsController';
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

jest.mock('@/services/backendApi/httpClient', () => ({ backendRequest: jest.fn() }));

it('排除弹窗请求当前草稿的只读默认规则', async () => {
  await serviceBotOpsController.getBuildIgnoreRules('bot', 'entity');
  expect(backendRequest).toHaveBeenCalledWith('/api/service-bot/publish/ops/build-ignore', expect.objectContaining({
    method: 'GET',
    params: { bot_id: 'bot', entity_id: 'entity', include_runtime_defaults: true },
  }));
});
