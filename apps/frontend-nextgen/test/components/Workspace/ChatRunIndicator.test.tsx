/** @jest-environment jsdom */
import { act, fireEvent, render, screen } from '@testing-library/react';
import { ChatRunIndicator } from '@/components/Workspace/ChatPanel/ChatRunIndicator';

it('shows activity throughout a silent run and preserves the stop action', () => {
  jest.useFakeTimers();
  const stop = jest.fn();
  const view = render(<ChatRunIndicator onStop={stop} />);
  expect(screen.getByRole('status').textContent).toBe('正在处理');
  act(() => { jest.advanceTimersByTime(45_000); });
  expect(screen.getByLabelText('本轮已等待').textContent).toBe('45 秒');
  fireEvent.click(screen.getByRole('button', { name: '停止本轮回复' }));
  expect(stop).toHaveBeenCalledTimes(1);
  view.unmount();
  expect(jest.getTimerCount()).toBe(0);
  jest.useRealTimers();
});
