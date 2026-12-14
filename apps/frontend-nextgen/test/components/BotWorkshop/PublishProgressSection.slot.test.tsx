/** @jest-environment jsdom */
/**
 * PublishProgressSection 插槽门控（service-bot-retry-failed-devices 回归锁）：
 * rollbackSlot 承载 重试失败设备/失败回滚（FAILED 终态）与 成功回滚/重新发布（SUCCESS 终态），
 * 中间态一律不渲染。此前 slot 被 status==='SUCCESS' 单态门控，FAILED 下按钮根本不出现。
 */
import { PublishProgressSection } from '@/components/BotWorkshop/PublishProgressSection';
import { render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';

jest.mock('@/services/botWorkshop/botEditorService', () => ({
  botEditorService: {
    getPublishProgress: jest.fn(),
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
  failed_devices: [],
});

const SLOT = <button type="button">SLOT-ACTION</button>;

beforeEach(() => {
  jest.clearAllMocks();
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
