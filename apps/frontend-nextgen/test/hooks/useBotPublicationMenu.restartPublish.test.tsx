/** @jest-environment jsdom */
import type { ServicePublication } from '@/domain/botEditor';
import type { BotDomain } from '@/services/botWorkshop';
import { useBotPublicationMenu, publicationActionLabel } from '@/hooks/useBotPublicationMenu';
import { botEditorService } from '@/services/botWorkshop/botEditorService';
import { act, renderHook } from '@testing-library/react';
import { toast } from 'sonner';

jest.mock('@/services/botWorkshop/botEditorService', () => ({
  botEditorService: {
    listLifecycle: jest.fn(),
    advanceLifecycle: jest.fn(),
    cancelStaging: jest.fn(),
    offlineLifecycle: jest.fn(),
    retryLifecycle: jest.fn(),
    resetToDraft: jest.fn(),
    upgradeLifecycle: jest.fn(),
    restartLifecycle: jest.fn(),
  },
}));
jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

const makeBot = (over: Partial<BotDomain> = {}): BotDomain =>
  ({
    id: 'bot-1',
    name: 'Service Bot',
    ownerId: 'owner-1',
    entityId: 'entity-9',
    cardId: 'service:bot-1:17',
    publicationVersion: 3,
    serviceMode: 'service',
    lifecycle: 'running',
    runtime: { engine: 'openclaw' },
    ...over,
  }) as unknown as BotDomain;

// 后端 _actions 仅对 VALIDATING/SUCCESS 下发 restart_publish。
const runningItem: ServicePublication = {
  publicationId: 17,
  cardId: 'service:bot-1:17',
  version: 3,
  status: 'running',
  internalStatus: 'success',
  availableActions: ['restart_publish', 'offline'],
  createdAt: '2026-12-02T09:00:00Z',
  updatedAt: '2026-12-02T10:05:00Z',
};

beforeEach(() => {
  jest.clearAllMocks();
  (botEditorService.listLifecycle as jest.Mock).mockResolvedValue([{ ...runningItem }]);
  (botEditorService.restartLifecycle as jest.Mock).mockResolvedValue(undefined);
});

test('restart_publish 文案为「重新发布」', () => {
  expect(publicationActionLabel.restart_publish).toBe('重新发布');
});

test('正式运行(success)：点击重新发布按 lifecycle 推导 stage=online 调重启，成功后刷新', async () => {
  const bot = makeBot({ lifecycle: 'running' });
  const onChanged = jest.fn().mockResolvedValue(undefined);
  const { result } = renderHook(() => useBotPublicationMenu(bot, true, onChanged));
  let outcome: string | undefined;
  await act(async () => {
    outcome = await result.current.run('restart_publish', runningItem);
  });
  expect(outcome).toBe('success');
  expect(botEditorService.restartLifecycle).toHaveBeenCalledWith('bot-1', 'online', 'owner-1');
  expect(onChanged).toHaveBeenCalled();
  expect(toast.success).toHaveBeenCalledWith('重新发布请求已提交');
});

test('试运行(prestable)：重新发布推导 stage=prestable', async () => {
  const bot = makeBot({ lifecycle: 'prestable' });
  (botEditorService.listLifecycle as jest.Mock).mockResolvedValue([
    { ...runningItem, internalStatus: 'validating', status: 'prestable', availableActions: ['publish_online', 'restart_publish', 'cancel_staging'] },
  ]);
  const { result } = renderHook(() => useBotPublicationMenu(bot, true, jest.fn()));
  let outcome: string | undefined;
  await act(async () => {
    outcome = await result.current.run('restart_publish', { ...runningItem, status: 'prestable', internalStatus: 'validating', availableActions: ['publish_online', 'restart_publish', 'cancel_staging'] });
  });
  expect(outcome).toBe('success');
  expect(botEditorService.restartLifecycle).toHaveBeenCalledWith('bot-1', 'prestable', 'owner-1');
});

test('teclaw runtime：重新发布被前端拒绝（与 BotCard 原路径一致），不调重启', async () => {
  const bot = makeBot({ runtime: { engine: 'teclaw' } as BotDomain['runtime'] });
  const { result } = renderHook(() => useBotPublicationMenu(bot, true, jest.fn()));
  let outcome: string | undefined;
  await act(async () => {
    outcome = await result.current.run('restart_publish', runningItem);
  });
  expect(outcome).toBe('failed');
  expect(botEditorService.restartLifecycle).not.toHaveBeenCalled();
  expect(toast.error).toHaveBeenCalledWith('TeClaw 暂不支持重启操作');
});

test('后端未下发 restart_publish（状态已变）：按状态更新提示，不重复提交', async () => {
  (botEditorService.listLifecycle as jest.Mock).mockResolvedValue([
    { ...runningItem, availableActions: ['offline'] },
  ]);
  const { result } = renderHook(() => useBotPublicationMenu(makeBot(), true, jest.fn()));
  let outcome: string | undefined;
  await act(async () => {
    outcome = await result.current.run('restart_publish', runningItem);
  });
  expect(outcome).toBe('failed');
  expect(botEditorService.restartLifecycle).not.toHaveBeenCalled();
  expect(toast.error).toHaveBeenCalledWith('发布状态已更新，请重新打开状态菜单后操作。');
});
