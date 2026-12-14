/** @jest-environment jsdom */
import { DesktopStartProgress } from '@/components/BotWorkshop/BotCard/DesktopStartProgress';
import '@testing-library/jest-dom';
import { render, screen } from '@testing-library/react';

const mockRetry = jest.fn();

jest.mock('@/hooks/useDesktopStartProgress', () => ({
  useDesktopStartProgress: () => ({
    state: {
      stepIndex: 0,
      outcome: 'running',
      percent: 0,
      message: '未启动：等待设备就绪',
      waitingState: 'waiting_device',
    },
    error: '',
    retry: mockRetry,
  }),
}));

test('waiting device renders 0% progress and 未启动 copy', () => {
  render(<DesktopStartProgress botId="bot-1" />);

  expect(screen.getByText('未启动，等待设备就绪')).toBeInTheDocument();
  expect(screen.getByText('启动进度')).toBeInTheDocument();
  expect(screen.getByLabelText('下载进度')).toHaveValue(0);
  expect(screen.queryByRole('button', { name: '重新查询' })).not.toBeInTheDocument();
});
