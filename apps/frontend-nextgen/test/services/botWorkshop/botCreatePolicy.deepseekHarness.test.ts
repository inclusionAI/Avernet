// DeepSeek Harness is a personal-cloud-only engine: the public engine
// whitelist must accept it while the service-mode matrix keeps rejecting it.
import { toBotCreateRequest, validateBotCreate } from '@/services/botWorkshop/botCreatePolicy';
import type { BotCreateInput } from '@/services/botWorkshop/types';

const input = (overrides: Partial<BotCreateInput> = {}): BotCreateInput =>
  ({
    name: 'dsh-bot',
    description: 'desc',
    engine: 'deepseek_harness',
    scenario: 'cloud',
    ownership: 'personal',
    serviceMode: 'non-service',
    spaceId: 'sp_1',
    ...overrides,
  }) as BotCreateInput;

test('personal cloud DeepSeek Harness passes creation validation', () => {
  expect(() => validateBotCreate(input())).not.toThrow();
});

test('DeepSeek Harness create request keeps the engine and ACRA cluster', () => {
  expect(toBotCreateRequest(input())).toMatchObject({
    bot_name: 'dsh-bot',
    engine: 'deepseek_harness',
    cluster_name: 'ACRA',
    bot_type: 'personal',
    space_id: 'sp_1',
  });
});

test('service-mode DeepSeek Harness stays rejected in this scope', () => {
  expect(() => validateBotCreate(input({ serviceMode: 'service' }))).toThrow(
    '当前引擎 暂不支持服务化',
  );
});

test('unknown engines still fail the public whitelist', () => {
  expect(() => validateBotCreate(input({ engine: 'not_an_engine' }))).toThrow(
    '请选择可用的公开引擎',
  );
});
