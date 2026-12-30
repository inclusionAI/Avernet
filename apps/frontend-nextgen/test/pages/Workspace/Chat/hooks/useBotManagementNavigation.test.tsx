/** @jest-environment jsdom */
import '@testing-library/jest-dom';
import { act, fireEvent, render, renderHook, screen } from '@testing-library/react';
import { useBotManagementNavigation } from '@/pages/Workspace/Chat/hooks/useBotManagementNavigation';
import { preflightBotManagement } from '@/services/workspace/botManagementPreflight';
import type { ChatBotView } from '@/services/workspace/botSessionService';
import { useSpaceContextStore } from '@/stores/spaceContextStore';
import { history } from '@umijs/max';
jest.mock('@/services/workspace/botManagementPreflight', () => ({ preflightBotManagement: jest.fn() }));
jest.mock('@umijs/max', () => ({ history: { push: jest.fn() } }));
const check = preflightBotManagement as jest.Mock;
const bot = { displayName: '协作 Bot', spaceId: '12' } as ChatBotView;
beforeEach(() => { jest.clearAllMocks(); useSpaceContextStore.getState().reset(); });
it('failed preflight shows dismissible explanation and preserves route and space', async () => {
  check.mockResolvedValue({ message: '你尚未加入该空间' });
  function View() {
    const { openBotManagement, managementNotice } = useBotManagementNavigation('me');
    return <>{managementNotice}<button type="button" onClick={() => void openBotManagement(bot)}>管理</button></>;
  }
  render(<View />);
  fireEvent.click(screen.getByText('管理'));
  expect(await screen.findByText('暂时无法进入 Bot 管理')).toBeInTheDocument();
  expect(screen.getByText('你尚未加入该空间')).toBeInTheDocument();
  expect(history.push).not.toHaveBeenCalled();
  expect(useSpaceContextStore.getState().currentSpaceId).toBeUndefined();
  fireEvent.click(screen.getByText('我知道了'));
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
});
it('successful preflight retains keyword navigation and target space', async () => {
  check.mockResolvedValue({ spaceId: 12 });
  const { result } = renderHook(() => useBotManagementNavigation('me'));
  await act(async () => { await result.current.openBotManagement(bot); });
  expect(history.push).toHaveBeenCalledWith(`/bot-workshop?keyword=${encodeURIComponent(bot.displayName)}`);
  expect(useSpaceContextStore.getState().currentSpaceId).toBe(12);
});
it('ignores duplicate clicks and old identity results', async () => {
  let resolve!: (value: { spaceId: number }) => void;
  check.mockReturnValue(new Promise((done) => { resolve = done; }));
  const { result, rerender } = renderHook(({ user }) => useBotManagementNavigation(user), { initialProps: { user: 'me' } });
  let pending!: Promise<void>;
  act(() => { pending = result.current.openBotManagement(bot); void result.current.openBotManagement(bot); });
  expect(check).toHaveBeenCalledTimes(1);
  rerender({ user: 'other' });
  await act(async () => { resolve({ spaceId: 12 }); await pending; });
  expect(history.push).not.toHaveBeenCalled();
});
