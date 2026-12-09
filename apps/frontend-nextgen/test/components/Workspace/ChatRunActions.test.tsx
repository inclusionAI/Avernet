/** @jest-environment jsdom */
import { fireEvent, render, screen } from '@testing-library/react';
import { ChatRunActions } from '@/components/Workspace/ChatPanel/ChatRunActions';

it('allows stopping while the adjacent send button remains disabled', () => {
  const stop = jest.fn();
  render(<ChatRunActions onStop={stop} />);
  const stopButton = screen.getByRole('button', { name: '停止本轮回复' });
  expect(stopButton.hasAttribute('title')).toBe(false);
  expect((screen.getByRole('button', { name: '发送消息' }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(stopButton);
  expect(stop).toHaveBeenCalledTimes(1);
});
