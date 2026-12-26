/** @jest-environment jsdom */
import { AddMemberDialog } from '@/pages/Workspace/components/ManagePanel/AddMemberDialog';
import { collaborationCandidateService } from '@/services/workspace/collaborationCandidateService';
import { beforeEach, expect, it, jest } from '@jest/globals';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';

jest.mock('@/services/workspace/collaborationCandidateService');

const cs = collaborationCandidateService as unknown as Record<string, jest.Mock<any>>;

beforeEach(() => {
  jest.resetAllMocks();
  cs.listFriends.mockResolvedValue({
    ok: true,
    data: {
      items: [
        { id: 'b1', name: 'Alpha', online: true, status: 'online', reachability: 'reachable', visibility: 'public' },
      ],
      total: 1,
      offset: 0,
      limit: 50,
      hasMore: false,
    },
  });
  cs.listMine.mockResolvedValue({ ok: true, data: { items: [], total: 0, offset: 0, limit: 100, hasMore: false } });
  cs.listCandidates.mockResolvedValue({
    ok: true,
    data: { items: [], total: 0, offset: 0, limit: 50, hasMore: false },
  });
});

it('adds selected collaborator bots from the friend tab', async () => {
  const onAddMany = jest.fn(async (ids: string[]) => ids.length);
  const view = render(
    <AddMemberDialog
      open
      existingIds={[]}
      activeIdentity={{ id: 'user-1', kind: 'user', displayName: '我', online: true }}
      onClose={jest.fn()}
      onAddMany={onAddMany}
    />,
  );

  expect(screen.getByRole('button', { name: '好友 Bot' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '已管理 Bot' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '可协作 Bot' })).toBeInTheDocument();

  fireEvent.click(await screen.findByRole('button', { name: /Alpha/ }));
  fireEvent.click(screen.getByRole('button', { name: '确认添加' }));

  await waitFor(() => expect(onAddMany).toHaveBeenCalledWith(['b1']));
  view.unmount();
});

const identity = { id: 'user-1', kind: 'user' as const, displayName: '我', online: true };

it.each([46, 50])('reaches the next friend page without scrolling when %i friends are already members', async (count) => {
  const friends = Array.from({ length: 51 }, (_, i) => ({
    id: 'b' + (i + 1),
    name: 'Friend ' + (i + 1),
    online: true,
  }));
  cs.listFriends
    .mockResolvedValueOnce({
      ok: true,
      data: { items: friends.slice(0, 50), total: 51, offset: 0, limit: 50, hasMore: true },
    })
    .mockResolvedValueOnce({
      ok: true,
      data: { items: friends.slice(50), total: 51, offset: 50, limit: 50, hasMore: false },
    });
  const onAddMany = jest.fn(async (ids: string[]) => ids.length);
  render(
    <AddMemberDialog
      open
      existingIds={friends.slice(0, count).map((friend) => friend.id)}
      activeIdentity={identity}
      onClose={jest.fn()}
      onAddMany={onAddMany}
    />,
  );

  const more = await screen.findByRole('button', { name: '加载更多好友' });
  expect(cs.listFriends).toHaveBeenCalledTimes(1);
  expect(screen.queryByText('暂无好友 Bot')).not.toBeInTheDocument();
  fireEvent.click(more);
  const last = await screen.findByRole('button', { name: /Friend 51/ });
  expect(last).toBeEnabled();
  fireEvent.click(last);
  expect(cs.listFriends).toHaveBeenLastCalledWith(identity.id, { offset: 50, limit: 50, detailSource: 'collaboration' });
  expect(screen.queryByRole('button', { name: '加载更多好友' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '确认添加' }));
  await waitFor(() => expect(onAddMany).toHaveBeenCalledWith(['b51']));
});

it('drops previous selections even if the next identity needs to retry its first page', async () => {
  const onAddMany = jest.fn(async (ids: string[]) => ids.length);
  const props = { open: true, existingIds: [], onClose: jest.fn(), onAddMany };
  const view = render(<AddMemberDialog {...props} activeIdentity={identity} />);
  fireEvent.click(await screen.findByRole('button', { name: /Alpha/ }));
  view.rerender(<AddMemberDialog {...props} activeIdentity={{ ...identity, displayName: '新名称' }} />);
  expect(screen.getByRole('button', { name: '确认添加' })).toBeEnabled();

  cs.listFriends
    .mockResolvedValueOnce({ ok: false, error: { friendlyMessage: '好友加载失败' } })
    .mockResolvedValueOnce({
      ok: true,
      data: { items: [{ id: 'b2', name: 'Beta', online: true }], total: 1, offset: 0, limit: 50, hasMore: false },
    });
  view.rerender(<AddMemberDialog {...props} activeIdentity={{ ...identity, id: 'user-2' }} />);
  await screen.findByText('好友加载失败');
  expect(screen.queryByTestId('group-participant-selected')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '确认添加' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: '重试' }));
  fireEvent.click(await screen.findByRole('button', { name: /Beta/ }));
  fireEvent.click(screen.getByRole('button', { name: '确认添加' }));
  await waitFor(() => expect(onAddMany).toHaveBeenCalledWith(['b2']));
});

it('ignores a completed submission from the previous add-member dialog', async () => {
  let finish!: (count: number) => void;
  const pending = new Promise<number>((resolve) => {
    finish = resolve;
  });
  const props = { open: true, existingIds: [], onClose: jest.fn(), onAddMany: jest.fn(() => pending) };
  const view = render(<AddMemberDialog {...props} activeIdentity={identity} />);
  fireEvent.click(await screen.findByRole('button', { name: /Alpha/ }));
  fireEvent.click(screen.getByRole('button', { name: '确认添加' }));
  expect(props.onAddMany).toHaveBeenCalledWith(['b1']);
  view.rerender(<AddMemberDialog {...props} activeIdentity={{ ...identity, id: 'user-2' }} />);
  await act(async () => {
    finish(1);
    await pending;
  });
  expect(props.onClose).not.toHaveBeenCalled();
});
