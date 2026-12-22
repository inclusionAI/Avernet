/** @jest-environment jsdom */
import { act, renderHook, waitFor } from '@testing-library/react';
import { usePersonalBotEditLock } from '@/hooks/usePersonalBotEditLock';
import { botEditLockService } from '@/services/botWorkshop/botEditLockService';
import { mapBotDto } from '@/services/botWorkshop/botMapper';

jest.mock('@/services/botWorkshop/botEditLockService', () => ({
  botEditLockService: { read: jest.fn(), claim: jest.fn(), release: jest.fn() },
}));
const bot = mapBotDto({ bot_id: 'personal', owner_entity_id: 'owner', bot_type: 'personal',
  engine: 'openclaw', display_state: 'running', space: { space_id: '22', kind: 'team' }, actions: ['edit'] }).item;
const held = { canEdit: true, needLock: true, hasCollaborators: true, lock: { status: 'mine' as const, holderUserId: 'editor', holderName: 'Editor' } };
beforeEach(() => {
  jest.clearAllMocks();
  jest.mocked(botEditLockService.read).mockResolvedValue(held);
});

test('确认持锁后编辑，抢锁或撤权后只读，状态失败也只读', async () => {
  const { result } = renderHook(() => usePersonalBotEditLock(bot, 'editor', true));
  expect(result.current.blocked).toBe(true);
  await waitFor(() => expect(result.current.blocked).toBe(false));
  jest.mocked(botEditLockService.read).mockResolvedValue({ ...held, lock: { ...held.lock, status: 'other' } });
  await act(async () => { await result.current.refresh(); });
  expect(result.current.blocked).toBe(true);
  jest.mocked(botEditLockService.read).mockResolvedValue({ ...held, canEdit: false });
  await act(async () => { await result.current.refresh(); });
  expect(result.current.blocked).toBe(true);
  jest.mocked(botEditLockService.read).mockRejectedValue(new Error('无权访问'));
  await act(async () => { await result.current.refresh(); });
  expect(result.current.blocked).toBe(true);
  expect(result.current.error).toBe('无权访问');
});

test.each([
  { deployment: 'local' as const },
  { serviceMode: 'service' as const },
  { runtime: { ...bot.runtime, engine: 'aicoding', isAgentCodingBot: true } },
  { runtime: { ...bot.runtime, engine: 'claude_code' } },
  { spaceKind: 'personal' as const },
])('排除类型保持原有编辑行为 %j', (change) => {
  const { result } = renderHook(() => usePersonalBotEditLock({ ...bot, ...change }, 'owner', true));
  expect(result.current.enabled).toBe(false);
  expect(result.current.blocked).toBe(false);
  expect(botEditLockService.read).not.toHaveBeenCalled();
});

test('查看模式不获取锁，也不轮询', () => {
  const { result } = renderHook(() => usePersonalBotEditLock(bot, 'owner', false));
  expect(result.current.enabled).toBe(false);
  expect(botEditLockService.read).not.toHaveBeenCalled();
});

test('无协作者 Owner 不需要先获取锁', async () => {
  jest.mocked(botEditLockService.read).mockResolvedValue({ canEdit: true, needLock: false, hasCollaborators: false, lock: undefined });
  const { result } = renderHook(() => usePersonalBotEditLock(bot, 'owner', true));
  await waitFor(() => expect(result.current.blocked).toBe(false));
  expect(botEditLockService.claim).not.toHaveBeenCalled();
});

test('切换身份时旧请求不会恢复新身份的编辑能力', async () => {
  let resolve!: (state: Awaited<ReturnType<typeof botEditLockService.read>>) => void;
  jest.mocked(botEditLockService.read).mockImplementationOnce(() => new Promise((done) => { resolve = done; }));
  const { result, rerender } = renderHook(({ user }) => usePersonalBotEditLock(bot, user, true), { initialProps: { user: 'owner' } });
  jest.mocked(botEditLockService.read).mockResolvedValue({ ...held, canEdit: false });
  rerender({ user: 'reader' });
  await waitFor(() => expect(result.current.state?.canEdit).toBe(false));
  await act(async () => { resolve(held); });
  expect(result.current.blocked).toBe(true);
});
