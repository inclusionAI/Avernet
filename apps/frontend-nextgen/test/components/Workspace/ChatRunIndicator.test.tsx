/** @jest-environment jsdom */
import { act, render, screen } from '@testing-library/react';
import { ChatRunIndicator } from '@/components/Workspace/ChatPanel/ChatRunIndicator';

it('shows activity throughout a silent run without duplicate stop controls', () => {
  jest.useFakeTimers();
  const view = render(<ChatRunIndicator />);
  expect(screen.getByRole('status').textContent).toBe('正在处理');
  act(() => { jest.advanceTimersByTime(45_000); });
  expect(screen.getByLabelText('本轮已等待').textContent).toBe('45 秒');
  expect(screen.queryByRole('button')).toBeNull();
  view.unmount();
  expect(jest.getTimerCount()).toBe(0);
  jest.useRealTimers();
});
