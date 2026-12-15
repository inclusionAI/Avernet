/** @jest-environment jsdom */
import { BotManagementRuntimeItems } from '@/components/BotWorkshop/BotCard/BotManagementRuntimeItems';
import { BotStatusPublicationMenu } from '@/components/BotWorkshop/BotCard/BotStatusPublicationMenu';
import type { BotDomain } from '@/services/botWorkshop';
import type { ServicePublication } from '@/domain/botEditor';
import { botEditorService } from '@/services/botWorkshop/botEditorService';
import { mapBotDto } from '@/services/botWorkshop/botMapper';
import { serviceBotEvalService } from '@/services/botWorkshop/serviceBotEvalService';
import '@testing-library/jest-dom';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { toast } from 'sonner';

jest.mock('@/services/botWorkshop/botEditorService', () => ({
  botEditorService: {
    listLifecycle: jest.fn(),
    advanceLifecycle: jest.fn(),
    offlineLifecycle: jest.fn(),
    upgradeLifecycle: jest.fn(),
    cancelStaging: jest.fn(),
    retryLifecycle: jest.fn(),
    restartLifecycle: jest.fn(),
    resetToDraft: jest.fn(),
  },
}));
jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock('@/services/botWorkshop/serviceBotEvalService', () => ({
  serviceBotEvalService: { precheck: jest.fn() },
}));
// 提交试运行预检 hook 替身（add-servicebot-trial-publish-file-check-nextgen）：
// 默认 direct-publish → 预检弹窗打开后自动走既有提交通道，等价旧直发行为；
// 需要拦截的用例把快照换成 checking。模块级稳定引用防 renderLoop tripwire。
type MockTrialHookSnapshot = {
  state: { status: 'checking' } | { status: 'resolved'; outcome: { kind: 'direct-publish'; rows: never[] } };
  check: ReturnType<typeof jest.fn>;
  reset: ReturnType<typeof jest.fn>;
};
const mockTrialDirectPublish: MockTrialHookSnapshot = {
  state: { status: 'resolved', outcome: { kind: 'direct-publish', rows: [] } },
  check: jest.fn(),
  reset: jest.fn(),
};
const mockTrialChecking: MockTrialHookSnapshot = {
  state: { status: 'checking' },
  check: jest.fn(),
  reset: jest.fn(),
};
let mockTrialHookSnapshot: MockTrialHookSnapshot = mockTrialDirectPublish;
jest.mock('@/hooks/useTrialPublishFileCheck', () => ({
  useTrialPublishFileCheck: () => mockTrialHookSnapshot,
}));
const bot = mapBotDto({
  bot_id: 'bot-1',
  card_id: 'bot-1:17',
  publication_version: 2,
  bot_name: '服务 Bot',
  bot_type: 'service',
  kind: 'service',
  engine: 'openclaw',
  display_state: 'service_online',
}).item;
const item: ServicePublication = {
  publicationId: 17,
  cardId: 'bot-1:17',
  version: 2,
  status: 'running',
  internalStatus: 'success',
  availableActions: ['upgrade', 'offline', 'restart_publish', 'delete'],
  createdAt: '',
  updatedAt: '',
};
const load = botEditorService.listLifecycle as jest.Mock;
const precheck = serviceBotEvalService.precheck as jest.Mock;
beforeEach(() => {
  jest.clearAllMocks();
  mockTrialHookSnapshot = mockTrialDirectPublish;
  load.mockResolvedValue([item]);
  precheck.mockResolvedValue({ gate_status: 'SKIPPED', gate_result: 'PASS', allowed: true });
});
function setup(currentBot = bot) {
  const refresh = jest.fn().mockResolvedValue(undefined);
  const rowClick = jest.fn();
  render(
    <div onClick={rowClick}>
      <BotStatusPublicationMenu bot={currentBot} onPublicationChanged={refresh}>
        运行中
      </BotStatusPublicationMenu>
    </div>,
  );
  return { refresh, rowClick };
}
async function openMenu() {
  fireEvent.click(screen.getByRole('button', { name: '服务 Bot 发布状态' }));
  await screen.findByRole('button', { name: '下线' });
}

test('按需读取状态，直接选择操作并确认升级，刷新列表且不触发行导航', async () => {
  const { refresh, rowClick } = setup();
  expect(load).not.toHaveBeenCalled();
  await openMenu();
  expect(screen.queryByText('发布与阶段推进')).not.toBeInTheDocument();
  expect(screen.queryByText('V2 · 正式运行')).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '重启发布' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '删除草稿' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '创建升级草稿' }));
  expect(botEditorService.upgradeLifecycle).not.toHaveBeenCalled();
  const dialog = await screen.findByRole('alertdialog');
  expect(within(dialog).getByText(/V2（正式运行）/)).toBeInTheDocument();
  fireEvent.click(within(dialog).getByRole('button', { name: '创建升级草稿' }));
  await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
  expect(botEditorService.upgradeLifecycle).toHaveBeenCalledWith(bot.id, 17, bot.ownerId);
  expect(load).toHaveBeenCalledTimes(2);
  expect(rowClick).not.toHaveBeenCalled();
});

test('查看发布单同时传递发布单号、状态和服务版本号', async () => {
  const viewProgress = jest.fn();
  render(
    <BotStatusPublicationMenu bot={bot} onPublicationChanged={jest.fn()} onViewPublishProgress={viewProgress}>
      运行中
    </BotStatusPublicationMenu>,
  );
  await openMenu();
  fireEvent.click(screen.getByRole('button', { name: '查看发布单' }));
  expect(viewProgress).toHaveBeenCalledWith(bot, 17, 'success', 2);
});

test('加载失败允许重试，空操作显示原因', async () => {
  load.mockRejectedValueOnce(new Error('network'));
  setup();
  fireEvent.click(screen.getByRole('button', { name: '服务 Bot 发布状态' }));
  fireEvent.click(await screen.findByRole('button', { name: '重试' }));
  await screen.findByRole('button', { name: '下线' });
  load.mockResolvedValue([]);
  fireEvent.keyDown(document.activeElement!, { key: 'Escape' });
  fireEvent.click(screen.getByRole('button', { name: '服务 Bot 发布状态' }));
  expect(await screen.findByText('当前暂无可执行操作')).toBeInTheDocument();
});

test('确认前状态变化则阻止提交', async () => {
  setup();
  await openMenu();
  fireEvent.click(screen.getByRole('button', { name: '下线' }));
  load.mockResolvedValue([{ ...item, availableActions: [] }]);
  fireEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: '下线' }));
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith('发布状态已更新，请重新打开状态菜单后操作。'));
  expect(botEditorService.offlineLifecycle).not.toHaveBeenCalled();
});

test('提交中禁止重复操作，下线请求完成后刷新', async () => {
  let finish!: () => void;
  (botEditorService.offlineLifecycle as jest.Mock).mockImplementationOnce(
    () =>
      new Promise<void>((resolve) => {
        finish = resolve;
      }),
  );
  const { refresh } = setup();
  await openMenu();
  fireEvent.click(screen.getByRole('button', { name: '下线' }));
  fireEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: '下线' }));
  await waitFor(() => expect(botEditorService.offlineLifecycle).toHaveBeenCalledTimes(1));
  expect(screen.getByRole('button', { name: '处理中…' })).toBeDisabled();
  await act(async () => finish());
  expect(refresh).toHaveBeenCalledTimes(1);
});

test('锁定时不可执行发布操作', async () => {
  render(
    <BotStatusPublicationMenu
      bot={{ ...bot, lock: { ...bot.lock, status: 'other' } } as typeof bot}
      onPublicationChanged={jest.fn()}
    >
      运行中
    </BotStatusPublicationMenu>,
  );
  fireEvent.click(screen.getByRole('button', { name: '服务 Bot 发布状态' }));
  expect(screen.getByText('该 Bot 正被他人编辑，暂时无法执行发布操作。')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '下线' })).not.toBeInTheDocument();
});

test('历史评测记录入口仅对有编辑权限用户可见', async () => {
  const openHistory = jest.fn();
  const botWithoutPermission = {
    ...bot,
    canOpenEvalHistory: false,
    actions: ['view'],
  };

  render(
    <BotManagementRuntimeItems
      bot={botWithoutPermission}
      lockedByOther={false}
      onClose={jest.fn()}
      onConfirm={jest.fn()}
      onOpenEvalHistory={openHistory}
    />,
  );

  expect(screen.queryByRole('button', { name: /历史评测记录/ })).not.toBeInTheDocument();

  const botWithPermission = {
    ...bot,
    canOpenEvalHistory: true,
    actions: ['view', 'edit', 'delete'],
  };
  render(
    <BotManagementRuntimeItems
      bot={botWithPermission}
      lockedByOther={false}
      onClose={jest.fn()}
      onConfirm={jest.fn()}
      onOpenEvalHistory={openHistory}
    />,
  );

  const historyEntries = screen.getAllByRole('button', { name: /历史评测记录/ });
  expect(historyEntries).toHaveLength(1);
  const enabledEntry = historyEntries.find((item) => !item.hasAttribute('disabled'));
  expect(enabledEntry).toBeDefined();
  fireEvent.click(enabledEntry!);
  expect(openHistory).toHaveBeenCalledTimes(1);
});
test('禁用删除支持整行悬停与键盘聚焦提示，不能触发删除', async () => {
  const confirm = jest.fn();
  render(
    <BotManagementRuntimeItems
      bot={{ ...bot, actions: [], disabledActions: { delete: '你暂无权限删除该 Bot，请联系 Bot 所有者。' } }}
      lockedByOther={false}
      onClose={jest.fn()}
      onConfirm={confirm}
    />,
  );
  expect(screen.getByRole('button', { name: '删除' })).toBeDisabled();
  const target = screen.getByLabelText('删除说明');
  fireEvent.mouseMove(target);
  fireEvent.pointerMove(target, { pointerType: 'mouse' });
  expect(await screen.findByRole('tooltip')).toHaveTextContent('你暂无权限删除该 Bot，请联系 Bot 所有者。');
  fireEvent.click(screen.getByRole('button', { name: '删除' }));
  expect(confirm).not.toHaveBeenCalled();
  expect(target).toHaveAttribute('tabindex', '0');
});

test('V2 行仅显示自身操作，不混入 V3 草稿操作', async () => {
  load.mockResolvedValue([
    {
      ...item,
      publicationId: 18,
      cardId: 'bot-1:18',
      version: 3,
      status: 'draft',
      availableActions: ['publish_staging'],
    },
    item,
  ]);
  const { refresh } = setup();
  await openMenu();
  expect(screen.queryByText('V3 · 草稿')).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '提交试运行' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '下线' }));
  fireEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: '下线' }));
  await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
  expect(botEditorService.offlineLifecycle).toHaveBeenCalledWith(bot.id, bot.ownerId);
});

test('悬停展开并允许跨越浮层间隙，移出后关闭', async () => {
  setup();
  const trigger = screen.getByRole('button', { name: '服务 Bot 发布状态' });
  fireEvent.mouseEnter(trigger);
  await screen.findByRole('button', { name: '下线' });
  jest.useFakeTimers();
  try {
    fireEvent.mouseLeave(trigger);
    act(() => jest.advanceTimersByTime(75));
    fireEvent.mouseEnter(screen.getByRole('dialog'));
    act(() => jest.advanceTimersByTime(200));
    expect(screen.getByRole('button', { name: '下线' })).toBeInTheDocument();
    fireEvent.mouseLeave(screen.getByRole('dialog'));
    act(() => jest.advanceTimersByTime(200));
    expect(screen.queryByRole('button', { name: '下线' })).not.toBeInTheDocument();
  } finally {
    jest.useRealTimers();
  }
});

test('V3 草稿行仅展示 V3 的预发操作', async () => {
  load.mockResolvedValue([
    item,
    {
      ...item,
      publicationId: 18,
      cardId: 'bot-1:18',
      version: 3,
      status: 'draft',
      availableActions: ['publish_staging'],
    },
  ]);
  const { refresh } = setup({ ...bot, cardId: 'bot-1:18', publicationVersion: 3, lifecycle: 'draft' });
  fireEvent.click(screen.getByRole('button', { name: '服务 Bot 发布状态' }));
  await screen.findByRole('button', { name: '提交试运行' });
  expect(screen.queryByText('V2 · 正式运行')).not.toBeInTheDocument();
  expect(screen.queryByText('V3 · 草稿')).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '下线' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '提交试运行' }));
  // 无确认框：菜单点击直达预检弹窗；direct-publish 为数量合理确认弹窗，点确认才提交
  const passDialog = await screen.findByRole('dialog');
  fireEvent.click(within(passDialog).getByRole('button', { name: '确认提交试运行' }));
  await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
  expect(precheck).toHaveBeenCalledWith(bot.id, '3', bot.ownerId);
  expect(botEditorService.advanceLifecycle).toHaveBeenCalledWith(bot.id, 'prestable', bot.ownerId);
});

test('评测门禁未通过时拦截预发推进并引导评测', async () => {
  const blocked = jest.fn();
  const refresh = jest.fn().mockResolvedValue(undefined);
  const draftItem = {
    ...item,
    publicationId: 18,
    cardId: 'bot-1:18',
    version: 3,
    status: 'draft',
    availableActions: ['publish_staging'],
  } as ServicePublication;
  load.mockResolvedValue([draftItem]);
  precheck.mockResolvedValue({ gate_status: 'BLOCKED', gate_result: 'FAIL', allowed: false });
  render(
    <BotStatusPublicationMenu
      bot={{ ...bot, cardId: 'bot-1:18', publicationVersion: 3, lifecycle: 'draft' }}
      onPublicationChanged={refresh}
      onPublicationGateBlocked={blocked}
    >
      草稿
    </BotStatusPublicationMenu>,
  );
  fireEvent.click(screen.getByRole('button', { name: '服务 Bot 发布状态' }));
  fireEvent.click(await screen.findByRole('button', { name: '提交试运行' }));
  const passDialog = await screen.findByRole('dialog');
  fireEvent.click(within(passDialog).getByRole('button', { name: '确认提交试运行' }));
  await waitFor(() => expect(precheck).toHaveBeenCalledWith(bot.id, '3', bot.ownerId));
  expect(blocked).toHaveBeenCalledWith(expect.objectContaining({ id: bot.id, publicationVersion: 3 }));
  expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
  expect(botEditorService.advanceLifecycle).not.toHaveBeenCalled();
  expect(refresh).not.toHaveBeenCalled();
});

test('当前版本没有操作时，不展示其他版本的操作', async () => {
  load.mockResolvedValue([
    { ...item, availableActions: [] },
    {
      ...item,
      publicationId: 18,
      cardId: 'bot-1:18',
      version: 3,
      status: 'draft',
      availableActions: ['publish_staging'],
    },
  ]);
  setup();
  fireEvent.click(screen.getByRole('button', { name: '服务 Bot 发布状态' }));
  expect(await screen.findByText('当前暂无可执行操作')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '提交试运行' })).not.toBeInTheDocument();
});

function draftBot(overrides: Partial<typeof bot> = {}) {
  return {
    ...bot,
    cardId: 'bot-1:18',
    publicationVersion: 3,
    lifecycle: 'draft',
    ...overrides,
  } as typeof bot;
}

async function openDraftMenu(draftBotRow: typeof bot) {
  load.mockResolvedValue([
    { ...item, publicationId: 18, cardId: 'bot-1:18', version: 3, status: 'draft', availableActions: ['publish_staging'] },
  ]);
  const refresh = jest.fn().mockResolvedValue(undefined);
  render(
    <BotStatusPublicationMenu bot={draftBotRow} onPublicationChanged={refresh}>
      草稿
    </BotStatusPublicationMenu>,
  );
  fireEvent.click(screen.getByRole('button', { name: '服务 Bot 发布状态' }));
  await screen.findByRole('button', { name: '提交试运行' });
  return { refresh };
}

test('teclaw 引擎 Bot 跳过文件数预检直接提交，不打开预检弹窗', async () => {
  mockTrialHookSnapshot = mockTrialChecking; // 若弹窗被误开，check 会留下调用痕迹
  const { refresh } = await openDraftMenu(draftBot({ runtime: { ...bot.runtime, engine: 'teclaw' } }));
  fireEvent.click(screen.getByRole('button', { name: '提交试运行' }));
  await waitFor(() => expect(botEditorService.advanceLifecycle).toHaveBeenCalledWith(bot.id, 'prestable', bot.ownerId));
  expect(mockTrialChecking.check).not.toHaveBeenCalled();
  expect(screen.queryByText('发布文件数检查')).not.toBeInTheDocument();
  expect(refresh).toHaveBeenCalledTimes(1);
});

test('AgentCoding 引擎（aicoding）Bot 跳过文件数预检直接提交，评测门阻断时走引导回调', async () => {
  mockTrialHookSnapshot = mockTrialChecking;
  const blocked = jest.fn();
  precheck.mockResolvedValue({ gate_status: 'BLOCKED', gate_result: 'FAIL', allowed: false });
  load.mockResolvedValue([
    { ...item, publicationId: 18, cardId: 'bot-1:18', version: 3, status: 'draft', availableActions: ['publish_staging'] },
  ]);
  render(
    <BotStatusPublicationMenu
      bot={draftBot({ runtime: { ...bot.runtime, engine: 'aicoding' } })}
      onPublicationChanged={jest.fn().mockResolvedValue(undefined)}
      onPublicationGateBlocked={blocked}
    >
      草稿
    </BotStatusPublicationMenu>,
  );
  fireEvent.click(screen.getByRole('button', { name: '服务 Bot 发布状态' }));
  fireEvent.click(await screen.findByRole('button', { name: '提交试运行' }));
  await waitFor(() => expect(precheck).toHaveBeenCalledWith(bot.id, '3', bot.ownerId));
  expect(blocked).toHaveBeenCalledWith(expect.objectContaining({ id: bot.id }));
  expect(botEditorService.advanceLifecycle).not.toHaveBeenCalled();
  expect(mockTrialChecking.check).not.toHaveBeenCalled();
});

test('非 openclaw 引擎（claude_code / deepseek_harness）一律跳过文件数预检（引擎白名单拍板 2026-12-10）', async () => {
  mockTrialHookSnapshot = mockTrialChecking;
  const { refresh } = await openDraftMenu(draftBot({ runtime: { ...bot.runtime, engine: 'claude_code' } }));
  fireEvent.click(screen.getByRole('button', { name: '提交试运行' }));
  await waitFor(() => expect(botEditorService.advanceLifecycle).toHaveBeenCalledWith(bot.id, 'prestable', bot.ownerId));
  expect(mockTrialChecking.check).not.toHaveBeenCalled();
  expect(refresh).toHaveBeenCalledTimes(1);

  cleanup();
  const { refresh: refresh2 } = await openDraftMenu(draftBot({ runtime: { ...bot.runtime, engine: 'deepseek_harness' } }));
  fireEvent.click(screen.getByRole('button', { name: '提交试运行' }));
  await waitFor(() => expect(botEditorService.advanceLifecycle).toHaveBeenCalledWith(bot.id, 'prestable', bot.ownerId));
  expect(mockTrialChecking.check).not.toHaveBeenCalled();
  expect(refresh2).toHaveBeenCalledTimes(1);
});

test('提交试运行不经确认框直达文件数预检，预检完成前不推进生命周期', async () => {
  // 预检停在 checking：弹窗打开后不得有任何提交侧效应（评测门/advance 均在预检终局之后）
  mockTrialHookSnapshot = mockTrialChecking;
  load.mockResolvedValue([
    { ...item, publicationId: 18, cardId: 'bot-1:18', version: 3, status: 'draft', availableActions: ['publish_staging'] },
  ]);
  const refresh = jest.fn().mockResolvedValue(undefined);
  render(
    <BotStatusPublicationMenu
      bot={{ ...bot, cardId: 'bot-1:18', publicationVersion: 3, lifecycle: 'draft' }}
      onPublicationChanged={refresh}
    >
      草稿
    </BotStatusPublicationMenu>,
  );
  fireEvent.click(screen.getByRole('button', { name: '服务 Bot 发布状态' }));
  fireEvent.click(await screen.findByRole('button', { name: '提交试运行' }));
  // 无确认框：菜单点击直达预检弹窗；预检停在 checking 时不产生任何提交侧效应
  expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
  await screen.findByText('发布文件数检查');
  expect(mockTrialChecking.check).toHaveBeenCalled();
  expect(botEditorService.advanceLifecycle).not.toHaveBeenCalled();
  expect(precheck).not.toHaveBeenCalled();
  expect(refresh).not.toHaveBeenCalled();
});

/** 失败行此前被 botManagementPolicy 整条隐藏（failed 且未声明动作 → visible:false），
 *  导致 Popover 里的「查看发布详情」永远不可达（add-servicebot-failed-reset-draft 回归）。
 *  「退回草稿」自 add-reset-draft-newer-version-guard 起按 availableActions 渲染：
 *  最新失败记录（后端守卫下发 reset_to_draft）可见，旧失败记录不下发即不出现。 */
const failedBot = () =>
  mapBotDto({
    bot_id: 'bot-1',
    card_id: 'bot-1:17',
    publication_version: 3,
    bot_name: '服务 Bot',
    bot_type: 'service',
    kind: 'service',
    engine: 'openclaw',
    publish_status: 'FAILED',
  }).item;

test('最新失败行由 availableActions 下发退回草稿入口', async () => {
  const bot = failedBot();
  load.mockResolvedValue([
    { ...item, version: 3, status: 'deploying', internalStatus: 'failed', availableActions: ['retry', 'reset_to_draft'] },
  ]);
  setup(bot);
  fireEvent.click(screen.getByRole('button', { name: '服务 Bot 发布状态' }));
  expect(await screen.findByRole('button', { name: '退回草稿' })).toBeInTheDocument();
  // 「查看发布详情」入口与发布详情 Drawer 已整体下线，状态菜单不再出现该入口。
  expect(screen.queryByRole('button', { name: '查看发布详情' })).not.toBeInTheDocument();
});

test('守卫未下发 reset_to_draft 的失败行不渲染退回草稿', async () => {
  const bot = failedBot();
  load.mockResolvedValue([
    // 旧失败版本卡：版本链已前移，后端守卫只下发 retry。
    { ...item, version: 3, status: 'deploying', internalStatus: 'failed', availableActions: ['retry'] },
  ]);
  setup(bot);
  fireEvent.click(screen.getByRole('button', { name: '服务 Bot 发布状态' }));
  expect(await screen.findByRole('button', { name: '重试' })).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '退回草稿' })).not.toBeInTheDocument();
});

/**「查看发布详情」入口与发布详情 Drawer 已整体下线；失败行菜单保障见上条测试。 */

// —— 失败生命周期「查看发布单」入口（service-bot-retry-failed-devices tasks 1.1/1.2）——
function setupWithViewProgress(currentBot: BotDomain, lifecycleItems: ServicePublication[]) {
  const onViewPublishProgress = jest.fn();
  const refresh = jest.fn().mockResolvedValue(undefined);
  const rowClick = jest.fn();
  load.mockResolvedValue(lifecycleItems);
  render(
    <div onClick={rowClick}>
      <BotStatusPublicationMenu
        bot={currentBot}
        onPublicationChanged={refresh}
        onViewPublishProgress={onViewPublishProgress}
      >
        失败
      </BotStatusPublicationMenu>
    </div>,
  );
  return { onViewPublishProgress, refresh, rowClick };
}

test('failed 生命周期：加载到 failed 发布单时露出「查看发布单」并携带精确目标', async () => {
  const failedBot: BotDomain = { ...bot, lifecycle: 'failed' };
  const failedItem: ServicePublication = {
    ...item,
    status: 'running',
    internalStatus: 'failed',
    availableActions: ['retry'],
    deployment: { action: 'publish_online', target: 'online', status: 'failed', errorMessage: 'Hook failed' },
  };
  const { onViewPublishProgress } = setupWithViewProgress(failedBot, [failedItem]);
  fireEvent.click(screen.getByRole('button', { name: '服务 Bot 发布状态' }));
  const viewButton = await screen.findByRole('button', { name: '查看发布单' });
  // 失败原因置顶：errorMessage 在 DOM 位序上先于「查看发布单」（验收反馈 2026-12-14）。
  const failureNote = screen.getByText('Hook failed');
  expect(failureNote.compareDocumentPosition(viewButton) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  // 置顶渲染不改变点击行为。
  fireEvent.click(viewButton);
  expect(onViewPublishProgress).toHaveBeenCalledTimes(1);
  const [passedBot, publicationId, internalStatus, version] = onViewPublishProgress.mock.calls[0];
  expect(passedBot).toBe(failedBot);
  expect(publicationId).toBe(17);
  expect(internalStatus).toBe('failed');
  expect(version).toBe(2);
});

test('failed 生命周期但 lifecycle 未返回 failed 发布单：不露「查看发布单」（升级态缺席）', async () => {
  const failedBot: BotDomain = { ...bot, lifecycle: 'failed' };
  setupWithViewProgress(failedBot, [
    { ...item, status: 'draft', internalStatus: 'draft', availableActions: [] },
  ]);
  fireEvent.click(screen.getByRole('button', { name: '服务 Bot 发布状态' }));
  // 菜单正常打开（失败行不隐藏菜单），但不出现查看发布单入口。
  await waitFor(() => expect(screen.queryByRole('button', { name: '查看发布单' })).not.toBeInTheDocument());
});

