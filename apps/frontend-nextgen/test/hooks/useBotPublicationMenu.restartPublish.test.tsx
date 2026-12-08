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
    publicationVersion: 2,
    serviceMode: 'service',
    lifecycle: 'running',
    runtime: { engine: 'openclaw' },
    ...over,
  }) as unknown as BotDomain;

const publication = (status: ServicePublication['status']): ServicePublication => ({
  publicationId: 17,
  cardId: 'service:bot-1:17',
  version: 2,
  status,
  internalStatus: status === 'prestable' || status === 'staging' ? 'validating' : 'success',
  availableActions: ['restart_publish'],
  createdAt: '2026-12-08T09:00:00Z',
  updatedAt: '2026-12-08T10:05:00Z',
});

beforeEach(() => {
  jest.clearAllMocks();
  (botEditorService.listLifecycle as jest.Mock).mockResolvedValue([publication('running')]);
  (botEditorService.restartLifecycle as jest.Mock).mockResolvedValue(publication('running'));
});

test('重新发布注册展示文案，不再被动作过滤器静默排除', () => {
  expect(publicationActionLabel.restart_publish).toBe('重新发布');
});

test.each([
  ['正式运行发布单', 'running', 'online'],
  ['试运行发布单', 'prestable', 'prestable'],
] as const)('%s 按自身阶段调用重启并刷新', async (_name, status, stage) => {
  (botEditorService.listLifecycle as jest.Mock).mockResolvedValue([publication(status)]);
  const onChanged = jest.fn().mockResolvedValue(undefined);
  const { result } = renderHook(() => useBotPublicationMenu(makeBot({ lifecycle: status === 'prestable' ? 'prestable' : 'running' }), true, onChanged));
  let outcome: string | undefined;
  await act(async () => {
    outcome = await result.current.run('restart_publish', publication(status));
  });
  expect(outcome).toBe('success');
  expect(botEditorService.restartLifecycle).toHaveBeenCalledWith('bot-1', stage, 'owner-1');
  expect(onChanged).toHaveBeenCalled();
  expect(toast.success).toHaveBeenCalledWith('重新发布请求已提交');
});

test('TeClaw 运行时按动作范围拦截，不提交重新发布', async () => {
  const { result } = renderHook(() => useBotPublicationMenu(makeBot({ runtime: { engine: 'teclaw' } as BotDomain['runtime'] }), true, jest.fn()));
  let outcome: string | undefined;
  await act(async () => {
    outcome = await result.current.run('restart_publish', publication('running'));
  });
  expect(outcome).toBe('failed');
  expect(botEditorService.restartLifecycle).not.toHaveBeenCalled();
  expect(toast.error).toHaveBeenCalledWith('TeClaw 暂不支持重新发布');
});

test('并发下动作被后端收回时，提交前按状态更新提示且不发请求', async () => {
  (botEditorService.listLifecycle as jest.Mock).mockResolvedValue([{ ...publication('running'), availableActions: [] }]);
  const { result } = renderHook(() => useBotPublicationMenu(makeBot(), true, jest.fn()));
  let outcome: string | undefined;
  await act(async () => {
    outcome = await result.current.run('restart_publish', publication('running'));
  });
  expect(outcome).toBe('failed');
  expect(botEditorService.restartLifecycle).not.toHaveBeenCalled();
  expect(toast.error).toHaveBeenCalledWith('发布状态已更新，请重新打开状态菜单后操作。');
});
