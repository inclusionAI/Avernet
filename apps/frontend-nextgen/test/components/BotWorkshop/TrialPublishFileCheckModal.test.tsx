/** @jest-environment jsdom */
/**
 * TrialPublishFileCheckModal 关键路径测试（spec: servicebot-trial-publish-file-check-nextgen）
 *  - 提醒态：partial 行按「已统计 N+ 个文件」口径展示（+ 号承载下界）；无排除配置入口；
 *    「忽略，提交试运行」走 onProceed 且带埋点
 *  - 失败态：「忽略，继续提交试运行」仍可提交（预检报错不阻断发布）；第 2 次
 *    失败起出现「重启 Bot」并走 restart 通道
 *  - direct-publish 数量合理确认弹窗：不静默直发，点「确认提交试运行」才提交
 */
import { TrialPublishFileCheckModal } from '@/components/BotWorkshop/BotCard/TrialPublishFileCheckModal';
import type { TrialPreflightOutcome } from '@/services/botWorkshop/trialPublishPreflight';
import { applyRestartOutcome } from '@/services/botWorkshop/botRestartTracking';
import { botWorkshopService } from '@/services/botWorkshop/botWorkshopService';
import { Points } from '@/tracking/points';
import { Tracert } from '@/utils/tracert';
import '@testing-library/jest-dom';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';

// Radix Modal 在 jsdom 中 mock 成透传容器，弹窗语义由 nextgen 既有 Modal 测试覆盖
jest.mock('@/components/ui/Modal', () => {
  const react = require('react');
  return {
    Modal: ({ children }: { children?: unknown }) => react.createElement('div', null, children),
    ModalContent: ({ children }: { children?: unknown }) =>
      react.createElement('div', { 'data-testid': 'modal-content' }, children),
  };
});

jest.mock('@/services/botWorkshop/botWorkshopService', () => ({
  botWorkshopService: { restart: jest.fn() },
}));

// 重启受理后列表状态即时修正的收敛机制（需求 2026-12-10），此处 mock 断言接线
jest.mock('@/services/botWorkshop/botRestartTracking', () => ({
  applyRestartOutcome: jest.fn(),
}));

jest.mock('@/utils/tracert', () => ({ Tracert: { click: jest.fn() } }));

// hook 替身：state 为模块级引用（重渲染不换引用），测试按需替换后 rerender
type MockState =
  | { status: 'idle' }
  | { status: 'checking' }
  | { status: 'resolved'; outcome: TrialPreflightOutcome };

let mockHookState: MockState = { status: 'idle' };
const mockCheck = jest.fn();
const mockReset = jest.fn();

jest.mock('@/hooks/useTrialPublishFileCheck', () => ({
  useTrialPublishFileCheck: () => ({ state: mockHookState, check: mockCheck, reset: mockReset }),
}));

const BOT = {
  id: 'bot-1',
  name: '测试 Bot',
  ownerId: 'owner-1',
  actions: ['restart'],
  serviceMode: 'service',
  lifecycle: 'draft',
} as unknown as Parameters<typeof TrialPublishFileCheckModal>[0]['bot'];

const remindOutcome: TrialPreflightOutcome = {
  kind: 'remind',
  rows: [
    {
      instanceId: 'device-uuid-abcd1234',
      kind: 'partial',
      count: 300,
      skillsLocalFileCount: 30,
      provider: 'baas',
    },
  ],
};

const failedOutcome: TrialPreflightOutcome = { kind: 'failed', errorText: '暂时无法获取文件数量，请重试' };

function setup(stateOverride?: MockState) {
  if (stateOverride) mockHookState = stateOverride;
  const onProceed = jest.fn().mockResolvedValue('success');
  const onClose = jest.fn();
  const utils = render(
    <TrialPublishFileCheckModal open bot={BOT} submitting={false} onProceed={onProceed} onClose={onClose} />,
  );
  return { utils, onProceed, onClose };
}

beforeEach(() => {
  jest.clearAllMocks();
  mockHookState = { status: 'idle' };
});

afterEach(cleanup);

describe('TrialPublishFileCheckModal — 提醒态', () => {
  it('partial 行按「已统计 N+ 个文件」展示，不向用户暴露部分结果语义', () => {
    setup({ status: 'resolved', outcome: remindOutcome });
    expect(screen.getByText(/已统计 300\+ 个文件/)).toBeInTheDocument();
    expect(screen.queryByText(/部分结果/)).not.toBeInTheDocument();
    expect(screen.queryByText(/^300 个文件$/)).not.toBeInTheDocument();
  });

  it('提醒态不出现排除配置入口，且曝光埋点生效', () => {
    setup({ status: 'resolved', outcome: remindOutcome });
    expect(screen.queryByText(/排除/)).not.toBeInTheDocument();
    expect(Tracert.click).toHaveBeenCalledWith(Points.botWorkshop.publishFileCheckReveal, { bot_id: BOT.id });
  });

  it('「忽略，提交试运行」触发 onProceed 一次并带忽略埋点', async () => {
    const { onProceed } = setup({ status: 'resolved', outcome: remindOutcome });
    fireEvent.click(screen.getByText('忽略，提交试运行发布'));
    await act(async () => {});
    expect(onProceed).toHaveBeenCalledTimes(1);
    expect(Tracert.click).toHaveBeenCalledWith(Points.botWorkshop.publishFileCheckIgnore, { bot_id: BOT.id });
  });

  it('submitting 进行中忽略按钮禁用（防重入）', () => {
    mockHookState = { status: 'resolved', outcome: remindOutcome };
    const onProceed = jest.fn();
    render(
      <TrialPublishFileCheckModal open bot={BOT} submitting onProceed={onProceed} onClose={jest.fn()} />,
    );
    const button = screen.getByText('忽略，提交试运行发布').closest('button');
    expect(button).toBeDisabled();
  });
});

describe('TrialPublishFileCheckModal — 失败态', () => {
  it('失败态提供「忽略，继续提交试运行」出口，点击走 onProceed 并带忽略埋点', async () => {
    const { onProceed } = setup({ status: 'resolved', outcome: failedOutcome });
    expect(screen.getByText('忽略，继续提交试运行')).toBeInTheDocument();
    expect(screen.getByText('重试')).toBeInTheDocument();
    expect(screen.getByText('取消')).toBeInTheDocument();
    // 提醒态专属文案不出现（两个忽略出口文案不同）
    expect(screen.queryByText('忽略，提交试运行发布')).not.toBeInTheDocument();
    expect(screen.queryByText('重启 Bot')).not.toBeInTheDocument();
    fireEvent.click(screen.getByText('忽略，继续提交试运行'));
    await act(async () => {});
    expect(onProceed).toHaveBeenCalledTimes(1);
    expect(Tracert.click).toHaveBeenCalledWith(Points.botWorkshop.publishFileCheckIgnore, { bot_id: BOT.id });
  });

  it('失败态忽略按钮在 submitting 进行中禁用（防重入）', () => {
    mockHookState = { status: 'resolved', outcome: failedOutcome };
    render(
      <TrialPublishFileCheckModal open bot={BOT} submitting onProceed={jest.fn()} onClose={jest.fn()} />,
    );
    expect(screen.getByText('忽略，继续提交试运行').closest('button')).toBeDisabled();
  });

  it('第 2 次失败起出现「重启 Bot」，点击走 botWorkshopService.restart 并关闭弹窗', async () => {
    const { utils, onClose } = setup({ status: 'resolved', outcome: failedOutcome });
    expect(screen.queryByText('重启 Bot')).not.toBeInTheDocument();

    // 第 2 次失败：新 outcome 对象 → failureCount effect 计次
    mockHookState = { status: 'resolved', outcome: { kind: 'failed', errorText: '再次失败' } };
    await act(async () => {});
    utils.rerender(
      <TrialPublishFileCheckModal
        open
        bot={BOT}
        submitting={false}
        onProceed={jest.fn()}
        onClose={onClose}
      />,
    );
    await act(async () => {}); // 等 failureCount effect 累加
    expect(screen.getByText('重启 Bot')).toBeInTheDocument();

    const restartResponse = { status: 'PENDING' };
    (botWorkshopService.restart as jest.Mock).mockResolvedValue(restartResponse);
    fireEvent.click(screen.getByText('重启 Bot'));
    await act(async () => {});
    expect(botWorkshopService.restart).toHaveBeenCalledWith(BOT);
    // 重启受理后立即用响应修正列表内该 Bot 的状态（需求 2026-12-10）
    expect(applyRestartOutcome).toHaveBeenCalledWith(BOT, restartResponse);
    expect(onClose).toHaveBeenCalled();
  });

  it('重试按钮调用 check 重新发起预检', () => {
    setup({ status: 'resolved', outcome: failedOutcome });
    fireEvent.click(screen.getByText('重试'));
    expect(mockCheck).toHaveBeenCalledWith(BOT);
  });
});

describe('TrialPublishFileCheckModal — 统计中', () => {
  it('统计提示只出现一次（加载图标旁），标题下方不重复渲染', () => {
    // 需求 2026121100121480672：checking 阶段弹窗内「正在统计…」仅保留加载行那一条
    setup({ status: 'checking' });
    expect(
      screen.getAllByText(/正在统计「测试 Bot」工作区（workspace）目录的文件数量/),
    ).toHaveLength(1);
    expect(screen.getByText('发布文件数检查')).toBeInTheDocument();
  });
});

describe('TrialPublishFileCheckModal — 数量合理确认弹窗', () => {
  it('direct-publish 不静默直发：展示数量合理文案，点「确认提交试运行」才提交且带确认埋点', async () => {
    const { onProceed } = setup({
      status: 'resolved',
      outcome: {
        kind: 'direct-publish',
        rows: [
          { instanceId: 'device-uuid-1', kind: 'complete', count: 120, skillsLocalFileCount: 3, provider: 'baas' },
        ],
      },
    });
    // 渲染本身不得触发提交（静默直发已下线）
    expect(onProceed).not.toHaveBeenCalled();
    expect(screen.getByText(/120 个文件/)).toBeInTheDocument();
    // 文案要求（2026-12-10）：弹窗标明统计范围是 Bot 的工作区（workspace）目录
    expect(screen.getByText(/工作区（workspace）目录/)).toBeInTheDocument();
    expect(screen.queryByText(/忽略，提交试运行发布/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByText('确认提交试运行'));
    await act(async () => {});
    expect(onProceed).toHaveBeenCalledTimes(1);
    expect(Tracert.click).toHaveBeenCalledWith(Points.botWorkshop.publishFileCheckConfirm, { bot_id: BOT.id });
  });

  it('多实例数量不一致时合一行展示，不铺实例明细行', () => {
    setup({
      status: 'resolved',
      outcome: {
        kind: 'direct-publish',
        rows: [
          { instanceId: 'device-uuid-1', kind: 'complete', count: 100, skillsLocalFileCount: 1, provider: 'baas' },
          { instanceId: 'device-uuid-2', kind: 'complete', count: 200, skillsLocalFileCount: 2, provider: 'baas' },
        ],
      },
    });
    expect(screen.getByText(/各实例文件数：100 \/ 200/)).toBeInTheDocument();
    expect(screen.queryByText('instance-1')).not.toBeInTheDocument();
  });

  it('not-deployed（404 支线）自动提交且 console.warn 降级原因，不展示失败视图', async () => {
    const warnSpy = jest.spyOn(console, 'warn').mockImplementation(() => {});
    const { onProceed } = setup({
      status: 'resolved',
      outcome: { kind: 'not-deployed', reason: 'openapi-route-missing' },
    });
    await act(async () => {});
    expect(onProceed).toHaveBeenCalledTimes(1);
    expect(warnSpy).toHaveBeenCalledWith(expect.stringContaining('[TrialPublishFileCheck] 预检未生效'));
    expect(screen.queryByText('重试')).not.toBeInTheDocument();
    warnSpy.mockRestore();
  });
});
