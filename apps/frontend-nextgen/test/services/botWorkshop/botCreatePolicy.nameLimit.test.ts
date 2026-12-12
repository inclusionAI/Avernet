// validateBotCreate 的名称长度上限与输入框、后端 validate_bot_name 共用 BOT_NAME_MAX_LEN。
import { validateBotCreate } from '@/services/botWorkshop/botCreatePolicy';
import type { BotCreateInput } from '@/services/botWorkshop/types';
import { BOT_NAME_MAX_LEN } from '@/utils/botName';

const input = (name: string): BotCreateInput =>
  ({
    name,
    description: 'desc',
    engine: 'openclaw',
    scenario: 'cloud',
    ownership: 'personal',
    serviceMode: 'non-service',
    spaceId: 'sp_1',
  }) as BotCreateInput;

test('上限长度的名称通过创建校验', () => {
  expect(() => validateBotCreate(input('a'.repeat(BOT_NAME_MAX_LEN)))).not.toThrow();
});

test('超过上限的名称被创建校验拒绝', () => {
  expect(() => validateBotCreate(input('a'.repeat(BOT_NAME_MAX_LEN + 1)))).toThrow(
    `Bot 名称不能超过 ${BOT_NAME_MAX_LEN} 个字符`,
  );
});
