/** @jest-environment jsdom */
import { CodingRestartProgress } from '@/components/BotWorkshop/BotCard/CodingRestartProgress';
import type { BotRestartTracking } from '@/domain/botWorkshop';
import { act, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
const progress: BotRestartTracking = {
  operationId: 'op-1',
  startedAt: 1000,
  status: 'RUNNING',
  phase: 'BACKING_UP',
  phaseStartedAt: 1000,
};
afterEach(() => jest.useRealTimers());
it('opens a horizontal four-step flow with completed circles and a current spinner', async () => {
  render(<CodingRestartProgress progress={progress} />);
  fireEvent.click(screen.getByRole('button', { name: '重启进度' }));
  const flow = await screen.findByRole('list', { name: 'Bot 重启流程' });
  expect(flow.className).toContain('grid-cols-4');
  expect(screen.getByText('等待重启')).toBeTruthy();
  expect(screen.getByText('准备数据').closest('li')?.getAttribute('aria-current')).toBe('step');
  expect(screen.getByLabelText('等待重启：已完成')).toBeTruthy();
  expect(screen.getByLabelText('准备数据：进行中')).toBeTruthy();
});
it('only shows the backup warning after sixty seconds and updates while open', async () => {
  jest.useFakeTimers();
  jest.setSystemTime(60_999);
  render(<CodingRestartProgress progress={progress} />);
  fireEvent.click(screen.getByRole('button', { name: '重启进度' }));
  expect(screen.queryByText('Bot 工作空间数据过多，备份还需要一段时间。')).toBeNull();
  await act(async () => {
    jest.advanceTimersByTime(1001);
  });
  expect(screen.getByText('Bot 工作空间数据过多，备份还需要一段时间。')).toBeTruthy();
});
it('uses the recovery wording only for WAITING_READY, not other slow stages', () => {
  jest.spyOn(Date, 'now').mockReturnValue(100_000);
  const { rerender } = render(<CodingRestartProgress progress={{ ...progress, phase: 'WAITING_READY' }} />);
  fireEvent.click(screen.getByRole('button', { name: '重启进度' }));
  expect(screen.getByText('Bot 工作空间数据过多，恢复还需要一段时间。')).toBeTruthy();
  rerender(<CodingRestartProgress progress={{ ...progress, phase: 'RESTARTING' }} />);
  expect(screen.queryByText(/Bot 工作空间数据过多/)).toBeNull();
  jest.restoreAllMocks();
});
it('does not invent a current step for missing or future phases, and explains failures', () => {
  const { rerender } = render(<CodingRestartProgress progress={{ ...progress, phase: 'NEW_SERVER_PHASE' }} />);
  fireEvent.click(screen.getByRole('button', { name: '重启进度' }));
  expect(screen.queryByRole('list')).toBeNull();
  expect(screen.getByText('正在确认重启进度，请稍候。')).toBeTruthy();
  rerender(<CodingRestartProgress progress={{ ...progress, status: 'FAILED', message: '备份未完成' }} />);
  expect(screen.getByText('备份未完成')).toBeTruthy();
});

it('keeps the shared Button keyboard-accessible without navigating the parent bot card', async () => {
  const user = userEvent.setup();
  const onCardClick = jest.fn();
  render(
    <div onClick={onCardClick}>
      <CodingRestartProgress progress={progress} />
    </div>,
  );
  const trigger = screen.getByRole('button', { name: '重启进度' });
  await user.tab();
  expect(document.activeElement).toBe(trigger);
  await user.keyboard('{Enter}');
  expect(await screen.findByRole('list', { name: 'Bot 重启流程' })).toBeTruthy();
  expect(trigger.getAttribute('aria-expanded')).toBe('true');
  expect(onCardClick).not.toHaveBeenCalled();
  await user.click(trigger);
  expect(trigger.getAttribute('aria-expanded')).toBe('false');
  expect(onCardClick).not.toHaveBeenCalled();
});
