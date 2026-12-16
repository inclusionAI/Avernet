/** @jest-environment jsdom */
/**
 * PublishProgressSection 插槽门控（service-bot-retry-failed-devices 回归锁）：
 * rollbackSlot 承载 重试失败设备/失败回滚（FAILED 终态）与 成功回滚/重新发布（SUCCESS 终态），
 * 中间态一律不渲染。此前 slot 被 status==='SUCCESS' 单态门控，FAILED 下按钮根本不出现。
 * 2026-12-15 增补：失败错误信息单一数据源——只渲染 lifecycle
 * deployment.failure.devices（逐台 code+message），progress.failed_devices 的
 * result_message（原始 stdout/stderr JSON）不再展示。
 */
import { PublishProgressSection } from '@/components/BotWorkshop/PublishProgressSection';
import { render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';

jest.mock('@/services/botWorkshop/botEditorService', () => ({
  botEditorService: {
    getPublishProgress: jest.fn(),
    listLifecycle: jest.fn(),
  },
}));
jest.mock('@/services/botWorkshop/botContainerService', () => ({
  botContainerService: {
    list: jest.fn().mockResolvedValue({ instances: [] }),
  },
}));

const svc = jest.requireMock('@/services/botWorkshop/botEditorService').botEditorService;

const progressOf = (status: string) => ({
  publish_id: 1,
  status,
  current_stage: 'PROD_FIRST_BATCH',
  overall_progress: {
    total_batches: 1,
    completed_batches: 0,
    total_devices: 1,
    processed_devices: 1,
    failed_devices: status === 'FAILED' ? 1 : 0,
    progress_percentage: 100,
  },
  stages: [],
  timeline: { gmt_create: 't', gmt_modified: 't' },
  device_details: [],
  failed_devices: status === 'FAILED'
    ? [{ device_uuid: 'DEVICE-a', result_status: 'FAILED', result_message: 'deploy error' }]
    : [],
});

const SLOT = <button type="button">SLOT-ACTION</button>;

beforeEach(() => {
  jest.clearAllMocks();
  // 默认无 lifecycle 明细（无 failure 卡）——单一数据源口径下不渲染失败实例块。
  svc.listLifecycle.mockResolvedValue([]);
});

test('FAILED 终态渲染 rollbackSlot（重试失败设备/失败回滚宿主）', async () => {
  svc.getPublishProgress.mockResolvedValue(progressOf('FAILED'));
  render(
    <PublishProgressSection
      botId="bot-1"
      ownerId="owner-1"
      userId="u1"
      publicationId={17}
      rollbackSlot={SLOT}
    />,
  );
  await waitFor(() => expect(screen.getByRole('button', { name: 'SLOT-ACTION' })).toBeInTheDocument());
});

test('SUCCESS 终态维持渲染 rollbackSlot（成功回滚/重新发布宿主）', async () => {
  svc.getPublishProgress.mockResolvedValue(progressOf('SUCCESS'));
  render(
    <PublishProgressSection
      botId="bot-1"
      ownerId="owner-1"
      userId="u1"
      publicationId={17}
      rollbackSlot={SLOT}
    />,
  );
  await waitFor(() => expect(screen.getByRole('button', { name: 'SLOT-ACTION' })).toBeInTheDocument());
});

test('中间态不渲染 rollbackSlot', async () => {
  svc.getPublishProgress.mockResolvedValue(progressOf('ACTIVE'));
  render(
    <PublishProgressSection
      botId="bot-1"
      ownerId="owner-1"
      userId="u1"
      publicationId={17}
      rollbackSlot={SLOT}
    />,
  );
  await waitFor(() => expect(screen.getByText(/批次 /)).toBeInTheDocument());
  expect(screen.queryByRole('button', { name: 'SLOT-ACTION' })).not.toBeInTheDocument();
});

// —— 失败错误信息单一数据源（2026-12-15）：lifecycle failure.devices，progress 不兜底 ——
test('FAILED 时失败实例列表渲染 lifecycle failure.devices 的 code+message', async () => {
  svc.getPublishProgress.mockResolvedValue(progressOf('FAILED'));
  svc.listLifecycle.mockResolvedValue([
    {
      publicationId: 17,
      deployment: {
        status: 'failed',
        failure: {
          devices: [
            { instanceId: 'DEVICE-a', code: 'HOOK_FAILED', message: 'The instance startup hook failed.' },
          ],
        },
      },
    },
  ]);
  render(
    <PublishProgressSection
      botId="bot-1"
      ownerId="owner-1"
      userId="u1"
      publicationId={17}
    />,
  );
  expect(
    await screen.findByText('DEVICE-a · HOOK_FAILED：The instance startup hook failed.'),
  ).toBeInTheDocument();
  // progress 的 result_message 不作为错误信息展示（失败实例块与批次行红字皆为 lifecycle 单源）。
  expect(screen.queryByText(/deploy error/)).not.toBeInTheDocument();
});

test('lifecycle 无设备级明细时不渲染失败实例块（progress 不兜底）', async () => {
  svc.getPublishProgress.mockResolvedValue(progressOf('FAILED'));
  // 老失败单：failure.devices 为空数组（failed_count 归零的笼统失败），或整卡无 failure。
  svc.listLifecycle.mockResolvedValue([
    { publicationId: 17, deployment: { status: 'failed', failure: { devices: [] } } },
  ]);
  render(
    <PublishProgressSection
      botId="bot-1"
      ownerId="owner-1"
      userId="u1"
      publicationId={17}
    />,
  );
  expect(await screen.findByText(/批次 /)).toBeInTheDocument();
  expect(screen.queryByText(/失败实例（/)).not.toBeInTheDocument();
  expect(screen.queryByText(/deploy error/)).not.toBeInTheDocument();
});

test('lifecycle 拉取失败时静默不渲染失败实例块', async () => {
  svc.getPublishProgress.mockResolvedValue(progressOf('FAILED'));
  svc.listLifecycle.mockRejectedValue(new Error('network'));
  render(
    <PublishProgressSection
      botId="bot-1"
      ownerId="owner-1"
      userId="u1"
      publicationId={17}
    />,
  );
  expect(await screen.findByText(/批次 /)).toBeInTheDocument();
  expect(screen.queryByText(/失败实例（/)).not.toBeInTheDocument();
  expect(screen.queryByText(/deploy error/)).not.toBeInTheDocument();
});

test('progress 409（陈年失败单无工作流）时仍展示 lifecycle 逐台 code+message', async () => {
  // 真实场景：lifecycle status 仍为 deploying 的老失败单，BaaS workflow 已不可读
  //（progress 409），此时 lifecycle failure.devices 是失败明细唯一数据源
  //（spec：进度 409 不清失败信息）。
  svc.getPublishProgress.mockRejectedValue(new Error('发布单创建中，请稍后重试'));
  svc.listLifecycle.mockResolvedValue([
    {
      publicationId: 3276,
      deployment: {
        status: 'failed',
        failure: {
          code: 'HOOK_FAILED',
          message: 'The instance startup hook failed.',
          failedCount: 1,
          devices: [
            { instanceId: 'DEVICE-f496ebb80d7e41aa9a2b2eab8cccadd2', code: 'HOOK_FAILED', message: 'The instance startup hook failed.' },
          ],
        },
      },
    },
  ]);
  render(
    <PublishProgressSection
      botId="bot-1"
      ownerId="owner-1"
      userId="u1"
      publicationId={3276}
    />,
  );
  expect(await screen.findByText('发布单创建中，请稍后重试')).toBeInTheDocument();
  expect(
    await screen.findByText('DEVICE-f496ebb80d7e41aa9a2b2eab8cccadd2 · HOOK_FAILED：The instance startup hook failed.'),
  ).toBeInTheDocument();
});
