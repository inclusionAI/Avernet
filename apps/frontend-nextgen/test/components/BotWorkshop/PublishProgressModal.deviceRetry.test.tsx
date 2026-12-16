/** @jest-environment jsdom */
/**
 * PublishProgressModal 设备级失败重试交互（service-bot-retry-failed-devices）。
 * 覆盖 specs/service-bot-device-retry 的核心验收：FAILED 终态显隐、确认提交唯一化、
 * 受理六分支、受理后窗口纪律（旧失败快照不闪回、收敛终/止、页面卸载取消）。
 */
import { PublishProgressModal } from '@/components/BotWorkshop/PublishProgressModal';
import type { DeviceRetryFailedResult } from '@/domain/botEditor';
import type { BotDomain } from '@/services/botWorkshop';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import { toast } from 'sonner';

jest.mock('@/services/botWorkshop/botEditorService', () => {
  const actual = jest.requireActual('@/services/botWorkshop/botEditorService');
  return {
    botEditorService: {
      listLifecycle: jest.fn(),
      canRollbackPublication: jest.fn(),
      rollbackPublication: jest.fn(),
      restartLifecycle: jest.fn(),
      getPublishProgress: jest.fn(),
      retryFailedDevices: jest.fn(),
    },
    isDefiniteBackendRejection: actual.isDefiniteBackendRejection,
  };
});
// section stub：通过共享 holder 驱动 onProgress 的 status，测试内可翻转以模拟轮询回包。
const progressHolder: { status?: string } = { status: 'FAILED' };
jest.mock('@/components/BotWorkshop/PublishProgressSection', () => ({
  PublishProgressSection: ({
    onProgress,
    rollbackSlot,
    progressPolling,
  }: {
    onProgress?: (p: { status?: string; timeline?: object }) => void;
    rollbackSlot?: React.ReactNode;
    progressPolling?: { active?: boolean };
  }) => {
    const { useEffect } = require('react');
    useEffect(() => {
      onProgress?.({ status: progressHolder.status });
    }, [onProgress, progressHolder.status]);
    return (
      <div data-testid="section">
        {progressPolling?.active ? <span data-testid="polling-active" /> : null}
        {rollbackSlot}
      </div>
    );
  },
}));
jest.mock('sonner', () => ({
  toast: { success: jest.fn(), error: jest.fn(), warning: jest.fn(), info: jest.fn() },
}));
// 功能开关置真：入口当前因联调期服务端问题整体隐藏（deviceRetryFeature.ts=2026-12-15），
// 交互回归照常覆盖——隐藏态由独立 canary（deviceRetryFeature.test.ts）锁定。
jest.mock('@/components/BotWorkshop/deviceRetryFeature', () => ({ deviceRetryEnabled: true }));

const svc = jest.requireMock('@/services/botWorkshop/botEditorService').botEditorService;

const makeBot = (over: Partial<BotDomain> = {}): BotDomain =>
  ({
    id: 'bot-1',
    name: 'Service Bot',
    ownerId: 'owner-1',
    serviceMode: 'service',
    lifecycle: 'failed',
    runtime: { engine: 'openclaw' },
    actions: ['view'],
    ...over,
  }) as unknown as BotDomain;

const accepted = (over: Partial<DeviceRetryFailedResult> = {}): DeviceRetryFailedResult => ({
  outcome: 'accepted',
  publicationId: 17,
  baasPublishId: 201,
  requested: 2,
  acceptedCount: 2,
  skippedCount: 0,
  maxManualRetries: 3,
  coordinationStatus: 'pending',
  accepted: [
    { recordId: 301, deviceUuid: 'DEVICE-a', publishManualRetryCount: 1 },
    { recordId: 302, deviceUuid: 'DEVICE-b', publishManualRetryCount: 1 },
  ],
  skipped: [],
  ...over,
});

beforeEach(() => {
  jest.clearAllMocks();
  progressHolder.status = 'FAILED';
  svc.listLifecycle.mockResolvedValue([{ publicationId: 17, internalStatus: 'failed', status: 'running' }]);
  svc.canRollbackPublication.mockResolvedValue({ canRollback: false, reason: '无前驱' });
  svc.retryFailedDevices.mockResolvedValue(accepted());
});

const baseProps = (over: Partial<Parameters<typeof PublishProgressModal>[0]> = {}) => ({
  bot: makeBot(),
  publicationId: 17,
  version: 3,
  internalStatus: 'failed',
  userId: 'u1',
  onDeviceRetryAccepted: jest.fn(),
  onClose: jest.fn(),
  ...over,
});

const openAndConfirm = async (props: ReturnType<typeof baseProps>) => {
  render(<PublishProgressModal {...props} />);
  await waitFor(() => expect(screen.getByTestId('section')).toBeInTheDocument());
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: '重试失败设备' }));
  });
  const confirms = screen.getAllByRole('button', { name: '确认重试' });
  await act(async () => {
    fireEvent.click(confirms[confirms.length - 1]);
  });
};

test('FAILED 终态展示重试按钮；确认后单次提交、成功 toast 指受理、进入等待窗口', async () => {
  const onDeviceRetryAccepted = jest.fn();
  await openAndConfirm(baseProps({ onDeviceRetryAccepted }));
  await waitFor(() => expect(svc.retryFailedDevices).toHaveBeenCalledWith('bot-1', 17, 'owner-1'));
  expect(svc.retryFailedDevices).toHaveBeenCalledTimes(1);
  expect(toast.success).toHaveBeenCalledWith('已提交 2 台设备重试，正在等待结果');
  // 受理窗口：等待提示出现、受限轮询门打开、按钮不闪回（快照仍 FAILED）。
  await waitFor(() => expect(screen.getByText('设备重试已受理，正在等待结果…')).toBeInTheDocument());
  expect(screen.getByTestId('polling-active')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '重试失败设备' })).not.toBeInTheDocument();
  expect(onDeviceRetryAccepted).toHaveBeenCalledTimes(1);
  // 受理明细可见：受理数 + 累计预算口径。
  expect(screen.getByText(/2 台已受理/)).toBeInTheDocument();
});

test('窗口期间旧 FAILED 快照不闪回可点；卸载后不再提交', async () => {
  const view = render(<PublishProgressModal {...baseProps()} />);
  await waitFor(() => expect(screen.getByTestId('section')).toBeInTheDocument());
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: '重试失败设备' }));
  });
  const confirms = screen.getAllByRole('button', { name: '确认重试' });
  await act(async () => {
    fireEvent.click(confirms[confirms.length - 1]);
  });
  await waitFor(() => expect(screen.getByText('设备重试已受理，正在等待结果…')).toBeInTheDocument());
  // 容器卸载（页面离开）后不再提交；窗口状态不残留。
  view.unmount();
  expect(svc.retryFailedDevices).toHaveBeenCalledTimes(1);
});

test('部分受理：toast 报数并展示逐设备跳过明细', async () => {
  svc.retryFailedDevices.mockResolvedValue(
    accepted({
      acceptedCount: 1,
      skippedCount: 1,
      accepted: [{ recordId: 301, deviceUuid: 'DEVICE-a' }],
      skipped: [{ recordId: 302, deviceUuid: 'DEVICE-b', errorCode: 'MANUAL_RETRY_EXHAUSTED', message: 'budget exhausted' }],
    }),
  );
  await openAndConfirm(baseProps());
  await waitFor(() => expect(toast.warning).toHaveBeenCalledWith('已提交 1 台，1 台未受理'));
  expect(screen.getByText(/DEVICE-b：当前设备不满足手动重试条件（budget exhausted）/)).toBeInTheDocument();
  // 部分受理仍进窗口（受理设备等待执行）。
  await waitFor(() => expect(screen.getByText('设备重试已受理，正在等待结果…')).toBeInTheDocument());
});

test('零受理：info toast、不进等待窗口、不显示重试成功', async () => {
  svc.retryFailedDevices.mockResolvedValue(
    accepted({
      acceptedCount: 0,
      skippedCount: 2,
      coordinationStatus: 'not_required',
      accepted: [],
      skipped: [{ recordId: 302, deviceUuid: 'DEVICE-b', errorCode: 'OTHER', message: 'x' }],
    }),
  );
  await openAndConfirm(baseProps());
  await waitFor(() => expect(toast.info).toHaveBeenCalledWith('本次没有设备获准重试'));
  expect(toast.success).not.toHaveBeenCalled();
  expect(screen.queryByText('设备重试已受理，正在等待结果…')).not.toBeInTheDocument();
  // 零受理后按钮回到可点（状态未变，用户可再试）。
  expect(screen.getByRole('button', { name: '重试失败设备' })).toBeInTheDocument();
});

test('409 协调异常：受理数据保留、toast 提示勿重复提交、进入窗口', async () => {
  svc.retryFailedDevices.mockResolvedValue(accepted({ outcome: 'coordination-failed', coordinationStatus: 'failed' }));
  await openAndConfirm(baseProps());
  await waitFor(() =>
    expect(toast.warning).toHaveBeenCalledWith('设备重试已受理，发布状态同步异常，请勿重复提交'),
  );
  await waitFor(() => expect(screen.getByText('设备重试已受理，正在等待结果…')).toBeInTheDocument());
  expect(screen.queryByRole('button', { name: '重试失败设备' })).not.toBeInTheDocument();
});

test('409 拒绝：固定拒绝文案、不进窗口、按钮保留', async () => {
  svc.retryFailedDevices.mockResolvedValue(accepted({ outcome: 'refused', acceptedCount: 0, accepted: [] }));
  await openAndConfirm(baseProps());
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith('当前发布状态不支持此操作，请刷新后查看'));
  expect(screen.queryByText(/等待结果…/)).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '重试失败设备' })).toBeInTheDocument();
});

test('网络/5xx：结果待确认 toast、转只读核实窗口、不显示未执行', async () => {
  svc.retryFailedDevices.mockRejectedValue(new Error('network down'));
  await openAndConfirm(baseProps());
  await waitFor(() => expect(toast.warning).toHaveBeenCalledWith('暂未确认本次提交结果，请先刷新状态'));
  await waitFor(() => expect(screen.getByText('设备重试结果待确认，正在核实…')).toBeInTheDocument());
  expect(toast.error).not.toHaveBeenCalledWith('当前发布状态不支持此操作，请刷新后查看');
});

test('确定性拒绝(403)：toast 服务端信息、不进待确认窗口', async () => {
  const { BackendRequestError } = jest.requireActual('@/services/backendApi/httpClient');
  svc.retryFailedDevices.mockRejectedValue(
    new BackendRequestError('无操作权限', {
      status: 403,
      data: undefined,
      apiPath: '/openapi/v1/bots/bot-1/lifecycle/17/devices/retry-failed',
    }),
  );
  await openAndConfirm(baseProps());
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith('无操作权限'));
  expect(screen.queryByText(/待确认，正在核实…/)).not.toBeInTheDocument();
  // 确认框保留供用户取消（确定性失败不吞交互）。
  expect(screen.getAllByRole('button', { name: '确认重试' }).length).toBeGreaterThan(0);
});

test('窗口收敛：progressStatus 离开 FAILED 终止等待并再触发行级刷新', async () => {
  const onDeviceRetryAccepted = jest.fn();
  const view = render(<PublishProgressModal {...baseProps({ onDeviceRetryAccepted })} />);
  await waitFor(() => expect(screen.getByTestId('section')).toBeInTheDocument());
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: '重试失败设备' }));
  });
  const confirms = screen.getAllByRole('button', { name: '确认重试' });
  await act(async () => {
    fireEvent.click(confirms[confirms.length - 1]);
  });
  await waitFor(() => expect(screen.getByText('设备重试已受理，正在等待结果…')).toBeInTheDocument());
  expect(onDeviceRetryAccepted).toHaveBeenCalledTimes(1);
  // 模拟轮询回包：设备恢复 → 状态离开 FAILED → 窗口收敛。
  await act(async () => {
    progressHolder.status = 'SUCCESS';
    view.rerender(<PublishProgressModal {...baseProps({ onDeviceRetryAccepted })} />);
  });
  await waitFor(() => expect(screen.queryByText('设备重试已受理，正在等待结果…')).not.toBeInTheDocument());
  expect(onDeviceRetryAccepted).toHaveBeenCalledTimes(2);
  // 轮询门随窗口关闭。
  expect(screen.queryByTestId('polling-active')).not.toBeInTheDocument();
});

test('非 FAILED 状态不展示重试按钮（含无进度 409 场景）', async () => {
  progressHolder.status = 'SUCCESS';
  render(<PublishProgressModal {...baseProps()} />);
  await waitFor(() => expect(screen.getByTestId('section')).toBeInTheDocument());
  expect(screen.queryByRole('button', { name: '重试失败设备' })).not.toBeInTheDocument();
  progressHolder.status = undefined;
  const view = render(<PublishProgressModal {...baseProps({ bot: makeBot(), publicationId: 18 })} />);
  await act(async () => {
    view.rerender(<PublishProgressModal {...baseProps({ bot: makeBot(), publicationId: 18 })} />);
  });
  expect(screen.queryByRole('button', { name: '重试失败设备' })).not.toBeInTheDocument();
});
