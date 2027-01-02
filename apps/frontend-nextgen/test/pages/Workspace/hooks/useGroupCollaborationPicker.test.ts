/** @jest-environment jsdom */
import { useGroupCollaborationPicker } from '@/pages/Workspace/hooks/useGroupCollaborationPicker';
import { collaborationCandidateService } from '@/services/workspace/collaborationCandidateService';
import { beforeEach, expect, it, jest } from '@jest/globals';
import { act, renderHook, waitFor } from '@testing-library/react';

jest.mock('@/services/workspace/collaborationCandidateService');

const cs = collaborationCandidateService as unknown as Record<string, jest.Mock<any>>;

function page(items: Array<{ id: string; name: string }>, total: number, offset: number, hasMore: boolean) {
  return {
    ok: true,
    data: {
      items: items.map((item) => ({
        ...item,
        online: true,
        status: 'online',
        reachability: 'reachable',
        visibility: 'public',
      })),
      total,
      offset,
      limit: 50,
      hasMore,
    },
  };
}

function recommendResult(
  items: Array<{ id: string; name: string; recommendScore: number; shortProfile?: string }>,
) {
  return {
    ok: true,
    data: items.map((item) => ({
      online: true,
      status: 'online',
      reachability: 'reachable',
      visibility: 'public',
      ...item,
    })),
  };
}

beforeEach(() => {
  jest.resetAllMocks();
});

it('loads more friends with the next offset', async () => {
  cs.listFriends
    .mockResolvedValueOnce(page([{ id: 'b1', name: 'Alpha' }], 60, 0, true))
    .mockResolvedValueOnce(page([{ id: 'b2', name: 'Beta' }], 60, 50, false));

  const { result } = renderHook(() => useGroupCollaborationPicker('actor-1', true));
  await waitFor(() => expect(result.current.friends).toHaveLength(1));

  act(() => result.current.loadMore());
  await waitFor(() => expect(result.current.friends).toHaveLength(2));

  expect(cs.listFriends).toHaveBeenNthCalledWith(1, 'actor-1', {
    offset: 0,
    limit: 50,
    detailSource: 'collaboration',
  });
  expect(cs.listFriends).toHaveBeenNthCalledWith(2, 'actor-1', {
    offset: 50,
    limit: 50,
    detailSource: 'collaboration',
  });
  expect(result.current.friendsHasMore).toBe(false);
});

it('requests a pending friend page only once when loadMore fires twice before render', async () => {
  let finish!: (value: unknown) => void;
  const pending = new Promise((resolve) => {
    finish = resolve;
  });
  cs.listFriends
    .mockResolvedValueOnce(page([{ id: 'a', name: 'Alpha' }], 51, 0, true))
    .mockReturnValue(pending);

  const { result } = renderHook(() => useGroupCollaborationPicker('actor-1', true));
  await waitFor(() => expect(result.current.friendsHasMore).toBe(true));
  act(() => {
    result.current.loadMore();
    result.current.loadMore();
  });
  expect(result.current.isLoadingMore).toBe(true);
  await act(async () => {
    finish(page([{ id: 'b', name: 'Beta' }], 51, 50, false));
    await pending;
  });

  expect(result.current.friends.map((bot) => bot.id)).toEqual(['a', 'b']);
  expect(result.current.isLoadingMore).toBe(false);
  expect(cs.listFriends).toHaveBeenCalledTimes(2);
});

it('restarts an interrupted first page but keeps completed pages on reopen', async () => {
  let finishOld!: (value: unknown) => void;
  const oldPage = new Promise((resolve) => {
    finishOld = resolve;
  });
  cs.listFriends
    .mockReturnValueOnce(oldPage)
    .mockResolvedValueOnce(page([{ id: 'a', name: 'Alpha' }], 51, 0, true))
    .mockResolvedValueOnce(page([{ id: 'b', name: 'Beta' }], 51, 50, false));

  const { result, rerender } = renderHook((open) => useGroupCollaborationPicker('actor-1', open), {
    initialProps: true,
  });
  expect(result.current.isLoadingFriends).toBe(true);
  rerender(false);
  rerender(true);
  expect(cs.listFriends).toHaveBeenNthCalledWith(2, 'actor-1', {
    offset: 0,
    limit: 50,
    detailSource: 'collaboration',
  });
  await waitFor(() => expect(result.current.friendsHasMore).toBe(true));
  act(() => result.current.loadMore());
  await waitFor(() => expect(result.current.friends).toHaveLength(2));

  await act(async () => {
    finishOld(page([{ id: 'old', name: 'Old' }], 1, 0, false));
    await oldPage;
  });
  rerender(false);
  rerender(true);
  expect(cs.listFriends).toHaveBeenCalledTimes(3);
  expect(result.current.friends.map((item) => item.id)).toEqual(['a', 'b']);
  expect(result.current.isLoadingFriends).toBe(false);
  expect(result.current.friendsHasMore).toBe(false);
});

it('retries the failed friend page without discarding earlier pages', async () => {
  cs.listFriends
    .mockResolvedValueOnce(page([{ id: 'a', name: 'Alpha' }], 101, 0, true))
    .mockResolvedValueOnce(page([{ id: 'b', name: 'Beta' }], 101, 50, true))
    .mockResolvedValueOnce({ ok: false, error: { friendlyMessage: 'Friend error' } })
    .mockResolvedValueOnce(page([{ id: 'c', name: 'Gamma' }], 101, 100, false));

  const { result } = renderHook(() => useGroupCollaborationPicker('actor-1', true));
  await waitFor(() => expect(result.current.friendsHasMore).toBe(true));
  act(() => result.current.loadMore());
  await waitFor(() => expect(result.current.friends).toHaveLength(2));
  act(() => result.current.loadMore());
  await waitFor(() => expect(result.current.error).toBe('Friend error'));
  act(() => result.current.loadMore());
  expect(cs.listFriends).toHaveBeenCalledTimes(3);

  act(() => result.current.retry());
  await waitFor(() => expect(result.current.friendsHasMore).toBe(false));
  expect(cs.listFriends).toHaveBeenNthCalledWith(4, 'actor-1', {
    offset: 100,
    limit: 50,
    detailSource: 'collaboration',
  });
  expect(result.current.friends.map((bot) => bot.id)).toEqual(['a', 'b', 'c']);
  expect(result.current.error).toBeUndefined();
});

it('keeps paged friends when retrying a managed bot request', async () => {
  cs.listFriends
    .mockResolvedValue(page([{ id: 'a', name: 'Alpha' }], 51, 0, true))
    .mockResolvedValueOnce(page([{ id: 'a', name: 'Alpha' }], 51, 0, true))
    .mockResolvedValueOnce(page([{ id: 'b', name: 'Beta' }], 51, 50, false));
  cs.listMine
    .mockResolvedValueOnce({ ok: false, error: { friendlyMessage: 'Mine error' } })
    .mockResolvedValueOnce(page([{ id: 'm', name: 'Mine' }], 1, 0, false));

  const { result } = renderHook(() => useGroupCollaborationPicker('actor-1', true, true));
  await waitFor(() => expect(result.current.friendsHasMore).toBe(true));
  act(() => result.current.loadMore());
  await waitFor(() => expect(result.current.friends).toHaveLength(2));
  act(() => result.current.setTab('mine'));
  await waitFor(() => expect(result.current.error).toBe('Mine error'));
  act(() => result.current.retry());
  await waitFor(() => expect(result.current.mine).toHaveLength(1));
  expect(cs.listFriends).toHaveBeenCalledTimes(2);
  expect(result.current.friends.map((bot) => bot.id)).toEqual(['a', 'b']);
  expect(result.current.error).toBeUndefined();
});

it('clears the friend page when the identity falls back to me', async () => {
  cs.listFriends.mockResolvedValue(page([{ id: 'a', name: 'Alpha' }], 51, 0, true));
  const { result, rerender } = renderHook((actor) => useGroupCollaborationPicker(actor, true), {
    initialProps: 'actor-1',
  });
  await waitFor(() => expect(result.current.friendsHasMore).toBe(true));
  rerender('me');
  expect(result.current.friends).toEqual([]);
  expect(result.current.friendsHasMore).toBe(false);
  expect(cs.listFriends).toHaveBeenCalledTimes(1);
  rerender('actor-1');
  await waitFor(() => expect(result.current.friendsHasMore).toBe(true));
  expect(cs.listFriends).toHaveBeenCalledTimes(2);
});

it('retries offset zero if the new actor failed to load the first page', async () => {
  cs.listFriends
    .mockResolvedValueOnce(page([{ id: 'a', name: 'Alpha' }], 51, 0, true))
    .mockResolvedValueOnce({ ok: false, error: { friendlyMessage: 'Friend error' } })
    .mockResolvedValueOnce(page([{ id: 'b', name: 'Beta' }], 1, 0, false));

  const { result, rerender } = renderHook((actor) => useGroupCollaborationPicker(actor, true), {
    initialProps: 'actor-1',
  });
  await waitFor(() => expect(result.current.friendsHasMore).toBe(true));
  rerender('actor-2');
  await waitFor(() => expect(result.current.error).toBe('Friend error'));
  expect(result.current.friends).toEqual([]);
  act(() => result.current.retry());
  await waitFor(() => expect(result.current.friends[0]?.id).toBe('b'));
  expect(cs.listFriends).toHaveBeenNthCalledWith(3, 'actor-2', {
    offset: 0,
    limit: 50,
    detailSource: 'collaboration',
  });
  expect(result.current.error).toBeUndefined();
});

it.each(['success', 'failure'])('ignores a late friend page %s after reopening for another actor', async (outcome) => {
  let finishOld!: (value: unknown) => void;
  let finishNew!: (value: unknown) => void;
  const oldPage = new Promise((resolve) => {
    finishOld = resolve;
  });
  const newPage = new Promise((resolve) => {
    finishNew = resolve;
  });
  cs.listFriends
    .mockResolvedValueOnce(page([{ id: 'a', name: 'Alpha' }], 51, 0, true))
    .mockReturnValueOnce(oldPage)
    .mockResolvedValueOnce(page([{ id: 'b', name: 'Beta' }], 51, 0, true))
    .mockReturnValueOnce(newPage);

  const { result, rerender } = renderHook(
    ({ actor, open }) => useGroupCollaborationPicker(actor, open),
    { initialProps: { actor: 'actor-1', open: true } },
  );
  await waitFor(() => expect(result.current.friendsHasMore).toBe(true));
  act(() => result.current.loadMore());
  rerender({ actor: 'actor-1', open: false });
  rerender({ actor: 'actor-2', open: false });
  rerender({ actor: 'actor-2', open: true });
  await waitFor(() => expect(result.current.friends[0]?.id).toBe('b'));
  act(() => result.current.loadMore());

  await act(async () => {
    finishOld(
      outcome === 'success'
        ? page([{ id: 'old', name: 'Old' }], 51, 50, false)
        : { ok: false, error: { friendlyMessage: 'Old error' } },
    );
    await oldPage;
  });
  expect(result.current.friends.map((item) => item.id)).toEqual(['b']);
  expect(result.current.error).toBeUndefined();
  expect(result.current.friendsHasMore).toBe(true);
  expect(result.current.isLoadingMore).toBe(true);
  expect(cs.listFriends).toHaveBeenNthCalledWith(4, 'actor-2', {
    offset: 50,
    limit: 50,
    detailSource: 'collaboration',
  });

  await act(async () => {
    finishNew(page([{ id: 'new', name: 'New' }], 51, 50, false));
    await newPage;
  });
  expect(result.current.friends.map((item) => item.id)).toEqual(['b', 'new']);
  expect(result.current.friendsHasMore).toBe(false);
  expect(result.current.isLoadingMore).toBe(false);
});

it.each(['success', 'failure'])('keeps a late friend page %s local to the friends tab', async (outcome) => {
  let finishFriends!: (value: unknown) => void;
  let finishMine!: (value: unknown) => void;
  const friendPage = new Promise((resolve) => {
    finishFriends = resolve;
  });
  const minePage = new Promise((resolve) => {
    finishMine = resolve;
  });
  cs.listFriends
    .mockResolvedValueOnce(page([{ id: 'f1', name: 'Friend' }], 51, 0, true))
    .mockReturnValueOnce(friendPage);
  cs.listMine
    .mockResolvedValueOnce(page([{ id: 'm1', name: 'Mine' }], 51, 0, true))
    .mockReturnValueOnce(minePage);

  const { result } = renderHook(() => useGroupCollaborationPicker('actor-1', true, true));
  await waitFor(() => expect(result.current.friendsHasMore).toBe(true));
  act(() => result.current.loadMore());
  act(() => result.current.setTab('mine'));
  await waitFor(() => expect(result.current.mineHasMore).toBe(true));
  expect(result.current.isLoadingMore).toBe(false);
  act(() => result.current.loadMore());
  expect(cs.listMine).toHaveBeenCalledTimes(2);

  await act(async () => {
    finishFriends(
      outcome === 'success'
        ? page([{ id: 'f2', name: 'Other' }], 51, 50, false)
        : { ok: false, error: { friendlyMessage: 'Friend error' } },
    );
    await friendPage;
  });
  expect(result.current.error).toBeUndefined();
  expect(result.current.isLoadingMore).toBe(true);
  await act(async () => {
    finishMine(page([{ id: 'm2', name: 'Also mine' }], 51, 50, false));
    await minePage;
  });
  expect(result.current.mine.map((item) => item.id)).toEqual(['m1', 'm2']);
  expect(result.current.isLoadingMore).toBe(false);

  act(() => result.current.setTab('friends'));
  expect(result.current.error).toBe(outcome === 'success' ? undefined : 'Friend error');
  expect(result.current.friends.map((item) => item.id)).toEqual(outcome === 'success' ? ['f1', 'f2'] : ['f1']);
  expect(cs.listFriends).toHaveBeenCalledTimes(2);
});

it('loads more candidates with the current search term', async () => {
  cs.listFriends.mockResolvedValue(page([], 0, 0, false));
  cs.listCandidates
    .mockResolvedValueOnce(page([{ id: 'b3', name: 'Gamma' }], 58, 0, true))
    .mockResolvedValueOnce(page([{ id: 'b4', name: 'Delta' }], 58, 50, false));

  const { result } = renderHook(() => useGroupCollaborationPicker('actor-1', true));
  act(() => result.current.setTab('candidates'));
  await waitFor(() => expect(result.current.candidates).toHaveLength(1));

  act(() => result.current.loadMore());
  await waitFor(() => expect(result.current.candidates).toHaveLength(2));

  expect(cs.listCandidates).toHaveBeenNthCalledWith(2, 'actor-1', {
    name: undefined,
    offset: 50,
    limit: 50,
  });
  expect(result.current.candidatesHasMore).toBe(false);
});

it('loads the user-owned bots tab when showMineTab is enabled', async () => {
  cs.listFriends.mockResolvedValue(page([], 0, 0, false));
  cs.listMine.mockResolvedValueOnce(page([{ id: 'mine-1', name: '我的 Bot' }], 1, 0, false));

  const { result } = renderHook(() => useGroupCollaborationPicker('actor-1', true, true));
  act(() => result.current.setTab('mine'));
  await waitFor(() => expect(result.current.mine).toHaveLength(1));

  expect(cs.listMine).toHaveBeenCalledWith({ offset: 0, limit: 50 });
  expect(result.current.mineHasMore).toBe(false);
});

it('runs profile-mode discovery with loaded candidates only as metadata input', async () => {
  cs.listFriends.mockResolvedValue(page([], 0, 0, false));
  cs.listCandidates.mockResolvedValue(page([{ id: 'b1', name: 'Alpha' }], 1, 0, false));
  cs.recommendCandidates.mockResolvedValue(
    recommendResult([{ id: 'b1', name: 'Alpha', recommendScore: 0.9, shortProfile: '值班相关' }]),
  );

  const { result } = renderHook(() => useGroupCollaborationPicker('actor-1', true, false, 'bot'));
  act(() => result.current.setTab('candidates'));
  await waitFor(() => expect(result.current.candidates).toHaveLength(1));
  act(() => result.current.setFilterMode('profile'));
  act(() => result.current.setSearch('值班'));
  await waitFor(() => expect(result.current.recommendations).toHaveLength(1));

  expect(cs.recommendCandidates).toHaveBeenCalledTimes(1);
  expect(cs.recommendCandidates).toHaveBeenCalledWith(
    expect.objectContaining({
      actorId: 'actor-1',
      actorKind: 'bot',
      keyword: '值班',
      candidates: [expect.objectContaining({ id: 'b1', name: 'Alpha' })],
    }),
  );
  expect(result.current.recommendations[0]).toMatchObject({
    id: 'b1',
    recommendScore: 0.9,
    shortProfile: '值班相关',
  });
  // 原可协作列表不被推荐结果覆盖。
  expect(result.current.candidates).toEqual([expect.objectContaining({ id: 'b1', name: 'Alpha' })]);
  expect(result.current.isLoadingRecommend).toBe(false);
  expect(result.current.recommendError).toBeUndefined();
});

it('clears recommendations when the profile keyword is emptied', async () => {
  cs.listFriends.mockResolvedValue(page([], 0, 0, false));
  cs.listCandidates.mockResolvedValue(page([{ id: 'b1', name: 'Alpha' }], 1, 0, false));
  cs.recommendCandidates.mockResolvedValue(
    recommendResult([{ id: 'b1', name: 'Alpha', recommendScore: 0.9 }]),
  );

  const { result } = renderHook(() => useGroupCollaborationPicker('actor-1', true, false, 'bot'));
  act(() => result.current.setTab('candidates'));
  act(() => result.current.setFilterMode('profile'));
  act(() => result.current.setSearch('值班'));
  await waitFor(() => expect(result.current.recommendations).toHaveLength(1));

  act(() => result.current.setSearch(''));
  await waitFor(() => expect(result.current.recommendations).toHaveLength(0));
  expect(cs.recommendCandidates).toHaveBeenCalledTimes(1);
});

it('keeps name mode on listCandidates and reuses the keyword after switching back from profile', async () => {
  cs.listFriends.mockResolvedValue(page([], 0, 0, false));
  cs.listCandidates.mockReset();
  cs.listCandidates.mockResolvedValue(page([{ id: 'b3', name: 'Gamma' }], 1, 0, false));
  cs.recommendCandidates.mockResolvedValue(
    recommendResult([{ id: 'b3', name: 'Gamma', recommendScore: 0.5 }]),
  );

  const { result } = renderHook(() => useGroupCollaborationPicker('actor-1', true, false, 'bot'));
  act(() => result.current.setTab('candidates'));
  await waitFor(() => expect(result.current.candidates).toHaveLength(1));
  expect(result.current.filterMode).toBe('name');

  act(() => result.current.setFilterMode('profile'));
  act(() => result.current.setSearch('值班'));
  await waitFor(() => expect(result.current.recommendations).toHaveLength(1));
  expect(cs.recommendCandidates).toHaveBeenCalledTimes(1);

  cs.listCandidates.mockClear();
  act(() => result.current.setFilterMode('name'));
  await waitFor(() => expect(cs.listCandidates).toHaveBeenCalledWith('actor-1', {
    name: '值班',
    offset: 0,
    limit: 50,
  }));
  expect(result.current.recommendations).toHaveLength(0);
});

it('recommendByGoal switches to the candidates tab in profile mode and triggers recommendation', async () => {
  cs.listFriends.mockResolvedValue(page([], 0, 0, false));
  cs.listCandidates.mockResolvedValue(page([{ id: 'b2', name: 'Beta' }], 1, 0, false));
  cs.recommendCandidates.mockResolvedValue(
    recommendResult([{ id: 'b2', name: 'Beta', recommendScore: 0.4, shortProfile: '分析相关' }]),
  );

  const { result } = renderHook(() => useGroupCollaborationPicker('human_1', true, true, 'user'));
  act(() => result.current.recommendByGoal('优化 Feature 开发效率'));
  await waitFor(() => expect(result.current.recommendations).toHaveLength(1));

  expect(result.current.tab).toBe('candidates');
  expect(result.current.filterMode).toBe('profile');
  expect(result.current.search).toBe('优化 Feature 开发效率');
  expect(result.current.recommendSource).toBe('goal');
  expect(cs.recommendCandidates).toHaveBeenCalledWith(
    expect.objectContaining({ actorId: 'human_1', actorKind: 'user', keyword: '优化 Feature 开发效率' }),
  );
});

it('marks manual search edits as profile source after a goal recommendation', async () => {
  cs.listFriends.mockResolvedValue(page([], 0, 0, false));
  cs.listCandidates.mockResolvedValue(page([{ id: 'b2', name: 'Beta' }], 1, 0, false));
  cs.recommendCandidates.mockResolvedValue(
    recommendResult([{ id: 'b2', name: 'Beta', recommendScore: 0.4, shortProfile: '分析相关' }]),
  );

  const { result } = renderHook(() => useGroupCollaborationPicker('human_1', true, true, 'user'));
  act(() => result.current.recommendByGoal('优化 Feature 开发效率'));
  await waitFor(() => expect(result.current.recommendations).toHaveLength(1));
  expect(result.current.recommendSource).toBe('goal');

  act(() => result.current.setSearch('值班'));
  expect(result.current.recommendSource).toBe('profile');
});

it('exposes recommend error without breaking the original list', async () => {
  cs.listFriends.mockResolvedValue(page([], 0, 0, false));
  cs.listCandidates.mockResolvedValue(page([{ id: 'b1', name: 'Alpha' }], 1, 0, false));
  cs.recommendCandidates.mockResolvedValue({
    ok: false,
    error: { code: 'COLLABORATION_RECOMMEND_FAILED', friendlyMessage: '推荐可协作 Bot 失败，请稍后重试。', canRetry: false },
  });

  const { result } = renderHook(() => useGroupCollaborationPicker('actor-1', true, false, 'bot'));
  act(() => result.current.setTab('candidates'));
  await waitFor(() => expect(result.current.candidates).toHaveLength(1));
  act(() => result.current.setFilterMode('profile'));
  act(() => result.current.setSearch('值班'));
  await waitFor(() => expect(result.current.recommendError).toBe('推荐可协作 Bot 失败，请稍后重试。'));

  expect(result.current.recommendations).toHaveLength(0);
  expect(result.current.candidates).toEqual([expect.objectContaining({ id: 'b1', name: 'Alpha' })]);
});

it('resets filter mode and recommendations after the dialog closes and reopens', async () => {
  cs.listFriends.mockResolvedValue(page([], 0, 0, false));
  cs.listCandidates.mockResolvedValue(page([{ id: 'b1', name: 'Alpha' }], 1, 0, false));
  cs.recommendCandidates.mockResolvedValue(
    recommendResult([{ id: 'b1', name: 'Alpha', recommendScore: 0.9 }]),
  );

  const { result, rerender } = renderHook(({ enabled }: { enabled: boolean }) =>
    useGroupCollaborationPicker('actor-1', enabled, false, 'bot'),
    { initialProps: { enabled: true } },
  );
  act(() => result.current.setTab('candidates'));
  act(() => result.current.setFilterMode('profile'));
  act(() => result.current.setSearch('值班'));
  await waitFor(() => expect(result.current.recommendations).toHaveLength(1));

  act(() => rerender({ enabled: false }));
  await waitFor(() => {
    expect(result.current.filterMode).toBe('name');
    expect(result.current.search).toBe('');
    expect(result.current.tab).toBe('friends');
  });
  expect(result.current.recommendations).toHaveLength(0);
  expect(result.current.recommendError).toBeUndefined();
  expect(result.current.recommendSource).toBeNull();
});

it('runs discovery without requiring an ordinary candidates request to succeed', async () => {
  cs.listFriends.mockResolvedValue(page([], 0, 0, false));
  cs.listCandidates.mockResolvedValue({ ok: false, error: { friendlyMessage: '普通候选请求失败' } });
  cs.recommendCandidates.mockResolvedValue(recommendResult([{ id: 'new:owner', name: '发现的 Bot', recommendScore: 0.9 }]));
  const { result } = renderHook(() => useGroupCollaborationPicker('actor-1', true, false, 'bot'));
  act(() => {
    result.current.setTab('candidates');
    result.current.setFilterMode('profile');
    result.current.setSearch('数据分析');
  });
  await waitFor(() => expect(result.current.recommendations).toHaveLength(1));
  expect(result.current.recommendError).toBeUndefined();
  expect(cs.listCandidates).not.toHaveBeenCalled();
});
