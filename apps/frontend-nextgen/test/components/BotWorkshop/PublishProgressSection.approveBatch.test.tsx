/** @jest-environment jsdom */
import { PublishProgressSection } from '@/components/BotWorkshop/PublishProgressSection';
import type { PublishProgress } from '@/domain/botEditor';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import { toast } from 'sonner';

const mockProgressRef: { current: { progress?: PublishProgress; loading: boolean; error: string; retry: jest.Mock } } = {
  current: { loading: false, error: '', retry: jest.fn() },
};

jest.mock('@/hooks/usePublishProgress', () => ({
  usePublishProgress: () => mockProgressRef.current,
}));
jest.mock('@/services/botWorkshop/botEditorService', () => ({
  botEditorService: { approveNextBatchLifecycle: jest.fn() },
}));
jest.mock('@/services/botWorkshop/botContainerService', () => ({
  botContainerService: { list: jest.fn().mockResolvedValue({ instances: [] }) },
}));
jest.mock('sonner', () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

const svc = jest.requireMock('@/services/botWorkshop/botEditorService').botEditorService;
const retry = jest.fn();

function progress(over: Partial<PublishProgress> = {}): PublishProgress {
  return {
    publish_id: 77,
    status: 'APPROVING',
    publish_mode: 'manual',
    overall_progress: {
      total_batches: 2,
      completed_batches: 1,
      total_devices: 2,
      processed_devices: 1,
      failed_devices: 0,
      progress_percentage: 50,
    },
    stages: [],
    device_details: [],
    ...over,
  };
}

function renderSection() {
  render(<PublishProgressSection botId="bot-1" ownerId="owner-1" publicationId={17} />);
}

beforeEach(() => {
  jest.clearAllMocks();
  mockProgressRef.current = {
    progress: progress(),
    loading: false,
    error: '',
    retry,
  };
});

test('manual + APPROVING：渲染「确认推进下一批」并调用 approve-next-batch service', async () => {
  svc.approveNextBatchLifecycle.mockResolvedValue(undefined);
  renderSection();

  const button = await screen.findByRole('button', { name: '确认推进下一批' });
  fireEvent.click(button);

  await waitFor(() =>
    expect(svc.approveNextBatchLifecycle).toHaveBeenCalledWith('bot-1', 17, 'owner-1'),
  );
  expect(toast.success).toHaveBeenCalledWith('已确认推进下一批');
  expect(retry).toHaveBeenCalled();
});

test('auto + APPROVING：不渲染推进按钮（自动模式无新增入口）', async () => {
  mockProgressRef.current = {
    progress: progress({ publish_mode: 'auto' }),
    loading: false,
    error: '',
    retry,
  };
  renderSection();

  await screen.findByText('待确认');
  expect(screen.queryByRole('button', { name: '确认推进下一批' })).not.toBeInTheDocument();
});

test('manual 但非 APPROVING：不渲染推进按钮', async () => {
  mockProgressRef.current = {
    progress: progress({ status: 'ACTIVE' }),
    loading: false,
    error: '',
    retry,
  };
  renderSection();

  await screen.findByText('发布中');
  expect(screen.queryByRole('button', { name: '确认推进下一批' })).not.toBeInTheDocument();
});
