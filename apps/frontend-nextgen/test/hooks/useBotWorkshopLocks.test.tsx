/** @jest-environment jsdom */
import { useBotWorkshopLocks } from '@/hooks/useBotWorkshopLocks';
import { botEditLockService } from '@/services/botWorkshop/botEditLockService';
import { mapBotDto } from '@/services/botWorkshop/botMapper';
import { act, renderHook } from '@testing-library/react';
import { history } from '@umijs/max';

jest.mock('@umijs/max', () => ({ history: { push: jest.fn() } }));
jest.mock('sonner', () => ({ toast: { loading: jest.fn(), success: jest.fn(), error: jest.fn() } }));
jest.mock('@/services/botWorkshop/botEditLockService', () => ({
  botEditLockService: { claim: jest.fn(), release: jest.fn() },
}));
const bot = mapBotDto({
  bot_id: 'b1',
  owner_entity_id: 'owner-1',
  bot_type: 'service',
  display_state: 'service_draft',
  engine: 'openclaw',
}).item;
beforeEach(() => jest.clearAllMocks());
test('获取成功刷新后进入草稿编辑', async () => {
  (botEditLockService.claim as jest.Mock).mockResolvedValue(undefined);
  const load = jest.fn().mockResolvedValue(undefined);
  const { result } = renderHook(() => useBotWorkshopLocks(load));
  await act(async () => result.current.claimLock(bot));
  expect(load).toHaveBeenCalledWith({ silent: true });
  expect(history.push).toHaveBeenCalledWith(
    '/bot-workshop/detail?type=edit&id=b1&runtime_stage=draft&owner_id=owner-1',
  );
});
test('草稿服务 Coding Bot 获取锁后进入 Coding Chat 而不是通用编辑页', async () => {
  (botEditLockService.claim as jest.Mock).mockResolvedValue(undefined);
  const load = jest.fn().mockResolvedValue(undefined);
  const codingBot = mapBotDto({
    bot_id: 'coding-bot',
    owner_entity_id: 'owner-1',
    bot_type: 'service',
    display_state: 'service_draft',
    engine: 'claude_code',
    template_type: 'generalCC',
  }).item;
  const { result } = renderHook(() => useBotWorkshopLocks(load));

  await act(async () => result.current.claimLock(codingBot));

  expect(load).toHaveBeenCalledWith({ silent: true });
  expect(history.push).toHaveBeenCalledWith('/coding/coding-chat?botId=coding-bot&ownerId=owner-1');
});

test('抢锁失败同步最新状态但不跳转', async () => {
  (botEditLockService.claim as jest.Mock).mockRejectedValue(new Error('被抢先持锁'));
  const load = jest.fn().mockResolvedValue(undefined);
  const { result } = renderHook(() => useBotWorkshopLocks(load));
  await act(async () => {
    await expect(result.current.claimLock(bot)).rejects.toThrow('被抢先持锁');
  });
  expect(load).toHaveBeenCalledWith({ silent: true });
  expect(history.push).not.toHaveBeenCalled();
});
test('释放后同步状态并留在列表', async () => {
  (botEditLockService.release as jest.Mock).mockResolvedValue(undefined);
  const load = jest.fn().mockResolvedValue(undefined);
  const { result } = renderHook(() => useBotWorkshopLocks(load));
  await act(async () => result.current.releaseLock(bot));
  expect(load).toHaveBeenCalledWith({ silent: true });
  expect(history.push).not.toHaveBeenCalled();
});

test.each(['running', 'prestable', 'failed'] as const)('%s 态获取锁后仅刷新，不跳转编辑页', async (lifecycle) => {
  (botEditLockService.claim as jest.Mock).mockResolvedValue(undefined);
  const load = jest.fn().mockResolvedValue(undefined);
  const target = { ...bot, lifecycle };
  const { result } = renderHook(() => useBotWorkshopLocks(load));
  await act(async () => result.current.claimLock(target));
  expect(botEditLockService.claim).toHaveBeenCalledWith(target);
  expect(load).toHaveBeenCalledWith({ silent: true });
  expect(history.push).not.toHaveBeenCalled();
});

test('运行态释放锁后刷新列表，不跳转编辑页', async () => {
  (botEditLockService.release as jest.Mock).mockResolvedValue(undefined);
  const load = jest.fn().mockResolvedValue(undefined);
  const target = { ...bot, lifecycle: 'running' as const, lock: { status: 'mine' as const } };
  const { result } = renderHook(() => useBotWorkshopLocks(load));
  await act(async () => result.current.releaseLock(target));
  expect(botEditLockService.release).toHaveBeenCalledWith(target);
  expect(load).toHaveBeenCalledWith({ silent: true });
  expect(history.push).not.toHaveBeenCalled();
});

test('团队空间运行中的普通个人 Bot 获取锁后进入 draft 编辑，Coding/桌面不新增跳转', async () => {
  (botEditLockService.claim as jest.Mock).mockResolvedValue(undefined);
  const load = jest.fn().mockResolvedValue(undefined);
  const target = mapBotDto({ bot_id: 'personal', owner_entity_id: 'owner-1', bot_type: 'personal',
    display_state: 'running', engine: 'openclaw', space: { space_id: '22', kind: 'team' }, actions: ['edit'] }).item;
  const { result } = renderHook(() => useBotWorkshopLocks(load));
  await act(async () => result.current.claimLock(target));
  expect(history.push).toHaveBeenCalledWith('/bot-workshop/detail?type=edit&id=personal&runtime_stage=draft&owner_id=owner-1');
  jest.mocked(history.push).mockClear();
  for (const excluded of [
    { ...target, deployment: 'local' as const },
    { ...target, runtime: { ...target.runtime, engine: 'claude_code', isAgentCodingBot: true } },
  ]) await act(async () => result.current.claimLock(excluded));
  expect(history.push).not.toHaveBeenCalled();
});
