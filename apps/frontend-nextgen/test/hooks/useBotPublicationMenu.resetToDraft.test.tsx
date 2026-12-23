/** @jest-environment jsdom */
import { botWorkshopService } from '@/services/botWorkshop';
import type { ServicePublication } from '@/domain/botEditor';
import type { BotDomain } from '@/services/botWorkshop';
import { useBotPublicationMenu, publicationActionLabel } from '@/hooks/useBotPublicationMenu';
import { botEditorService } from '@/services/botWorkshop/botEditorService';
import { act, renderHook, waitFor } from '@testing-library/react';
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
    lifecycle: 'failed',
    ...over,
  }) as unknown as BotDomain;

const failedItem: ServicePublication = {
  publicationId: 17,
  cardId: 'service:bot-1:17',
  version: 3,
  status: 'deploying',
  internalStatus: 'failed',
  // 后端版本最新性守卫：最新失败记录才下发 reset_to_draft
  // （OpenSpec add-reset-draft-newer-version-guard）。
  availableActions: ['retry', 'reset_to_draft'],
  createdAt: '2026-12-02T09:00:00Z',
  updatedAt: '2026-12-02T10:05:00Z',
};

const itemFromApi = (
  internalStatus: string,
  availableActions: ServicePublication['availableActions'] = failedItem.availableActions,
): ServicePublication => ({
  ...failedItem,
  internalStatus,
  availableActions,
});

beforeEach(() => {
  jest.clearAllMocks();
  (botEditorService.listLifecycle as jest.Mock).mockResolvedValue([itemFromApi('failed')]);
  (botEditorService.resetToDraft as jest.Mock).mockResolvedValue({ ...failedItem, internalStatus: 'draft' });
});

test('reset_to_draft 注册展示文案，避免动作被静默过滤', () => {
  expect(publicationActionLabel.reset_to_draft).toBe('退回草稿');
});

test('failed 版本确认退回：固定 entity_id 与 version 请求，成功后刷新', async () => {
  const bot = makeBot();
  const onChanged = jest.fn().mockResolvedValue(undefined);
  const { result } = renderHook(() => useBotPublicationMenu(bot, true, onChanged));
  // 确认前 freshness 重拉校验：仍为 failed 且同一发布记录
  let outcome: string | undefined;
  await act(async () => {
    outcome = await result.current.run('reset_to_draft', failedItem);
  });
  expect(outcome).toBe('success');
  expect(botEditorService.resetToDraft).toHaveBeenCalledWith('bot-1', 3, 'entity-9');
  expect(onChanged).toHaveBeenCalled();
  expect(toast.success).toHaveBeenCalledWith('已退回草稿，可继续编辑并重新发布');
});

test('他人持锁：不提交退回请求，也不触发任何抢锁', async () => {
  const bot = makeBot({ lock: { status: 'other' } as BotDomain['lock'] });
  const { result } = renderHook(() => useBotPublicationMenu(bot, true, jest.fn()));
  let outcome: string | undefined;
  await act(async () => {
    outcome = await result.current.run('reset_to_draft', failedItem);
  });
  expect(outcome).toBe('failed');
  expect(botEditorService.resetToDraft).not.toHaveBeenCalled();
  expect(toast.error).toHaveBeenCalledWith('该 Bot 正被他人编辑，暂时无法执行此操作。');
});

test('版本已非 failed（并发冲突）：按状态更新提示，不重复提交', async () => {
  (botEditorService.listLifecycle as jest.Mock).mockResolvedValue([itemFromApi('draft', [])]);
  const { result } = renderHook(() => useBotPublicationMenu(makeBot(), true, jest.fn()));
  let outcome: string | undefined;
  await act(async () => {
    outcome = await result.current.run('reset_to_draft', failedItem);
  });
  expect(outcome).toBe('failed');
  expect(botEditorService.resetToDraft).not.toHaveBeenCalled();
  expect(toast.error).toHaveBeenCalledWith('发布状态已更新，请重新打开状态菜单后操作。');
});

test('守卫收回动作（版本链已前移）：提交前按状态更新提示，不发请求', async () => {
  // 后端对旧失败版本不再下发 reset_to_draft（出现更新版本），freshness
  // 校验以 availableActions 同源为准，直调在提交前被拦截。
  (botEditorService.listLifecycle as jest.Mock).mockResolvedValue([itemFromApi('failed', ['retry'])]);
  const { result } = renderHook(() => useBotPublicationMenu(makeBot(), true, jest.fn()));
  let outcome: string | undefined;
  await act(async () => {
    outcome = await result.current.run('reset_to_draft', failedItem);
  });
  expect(outcome).toBe('failed');
  expect(botEditorService.resetToDraft).not.toHaveBeenCalled();
  expect(toast.error).toHaveBeenCalledWith('发布状态已更新，请重新打开状态菜单后操作。');
});

test('退回成功但刷新失败：保留成功事实并单独提示，不引导重新提交', async () => {
  const onChanged = jest.fn().mockRejectedValue(new Error('refresh down'));
  const { result } = renderHook(() => useBotPublicationMenu(makeBot(), true, onChanged));
  let outcome: string | undefined;
  await act(async () => {
    outcome = await result.current.run('reset_to_draft', failedItem);
  });
  expect(outcome).toBe('success');
  expect(toast.success).toHaveBeenCalledWith('已退回草稿，可继续编辑并重新发布');
  expect(toast.error).toHaveBeenCalledWith('已退回草稿，页面刷新失败，请重新加载');
});

test('并发点击防抖：同一卡片仅发起一次操作', async () => {
  const bot = makeBot();
  let release: (value: unknown) => void = () => undefined;
  (botEditorService.resetToDraft as jest.Mock).mockReturnValueOnce(
    new Promise((resolve) => {
      release = resolve;
    }),
  );
  const { result } = renderHook(() => useBotPublicationMenu(bot, true, jest.fn()));
  let first!: Promise<string>;
  let second!: Promise<string>;
  act(() => {
    first = result.current.run('reset_to_draft', failedItem);
    second = result.current.run('reset_to_draft', failedItem);
  });
  // submitting 守卫在 run 开头同步生效：第二次点击立刻被拒。
  expect(await second).toBe('failed');
  expect(botEditorService.resetToDraft).toHaveBeenCalledTimes(1);
  await act(async () => {
    release({ ...failedItem, internalStatus: 'draft' });
    expect(await first).toBe('success');
  });
});


test('草稿容器失败时替换推进操作为容器重试，不调用发布重试', async () => {
  const bot = makeBot({ rawPublishStatus: 'DRAFT', rawStatus: 'FAILED', actions: ['restart'] });
  const draft = itemFromApi('draft', ['publish_staging']);
  (botEditorService.listLifecycle as jest.Mock).mockResolvedValue([draft]);
  const detail = jest.spyOn(botWorkshopService, 'detail').mockResolvedValue(bot);
  const restart = jest.spyOn(botWorkshopService, 'restart').mockResolvedValue({ status: 'PENDING' });
  try {
    const { result } = renderHook(() => useBotPublicationMenu(bot, true));
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.items[0].availableActions).toEqual(['retry']);
    await act(async () => { expect(await result.current.run('retry', draft)).toBe('success'); });
    expect(restart).toHaveBeenCalledWith(bot);
    expect(botEditorService.retryLifecycle).not.toHaveBeenCalled();
    expect(botEditorService.advanceLifecycle).not.toHaveBeenCalled();
  } finally { detail.mockRestore(); restart.mockRestore(); }
});

test('确认前重读发现草稿仍在启动，禁止推进试运行', async () => {
  const bot = makeBot({ rawPublishStatus: 'DRAFT', rawStatus: 'ACTIVE', actions: ['restart'] });
  const draft = itemFromApi('draft', ['publish_staging']);
  (botEditorService.listLifecycle as jest.Mock).mockResolvedValue([draft]);
  const detail = jest.spyOn(botWorkshopService, 'detail').mockResolvedValue({ ...bot, rawStatus: 'PENDING' });
  try {
    const { result } = renderHook(() => useBotPublicationMenu(bot, true));
    await act(async () => { expect(await result.current.run('publish_staging', draft)).toBe('failed'); });
    expect(botEditorService.advanceLifecycle).not.toHaveBeenCalled();
  } finally { detail.mockRestore(); }
});

test('草稿启动中不提供推进或重试动作', async () => {
  const bot = makeBot({ rawPublishStatus: 'DRAFT', rawStatus: 'PENDING', actions: ['restart'] });
  (botEditorService.listLifecycle as jest.Mock).mockResolvedValue([itemFromApi('draft', ['publish_staging'])]);
  const { result } = renderHook(() => useBotPublicationMenu(bot, true));
  await waitFor(() => expect(result.current.loading).toBe(false));
  expect(result.current.items[0].availableActions).toEqual([]);
});
