/** @jest-environment jsdom */
import { getCapabilities } from '@/capabilities';
import { useFriendBots } from '@/pages/Workspace/hooks/useFriendBots';
import { collaborationCandidateService } from '@/services/workspace/collaborationCandidateService';
import { beforeEach, expect, it, jest } from '@jest/globals';
import { act, renderHook } from '@testing-library/react';

jest.mock('@/capabilities');
jest.mock('@/services/workspace/collaborationCandidateService');

const mockedGetCurrentOpenApiUserId = getCapabilities as jest.Mock;
const mockedListFriends = collaborationCandidateService.listFriends as jest.Mock;

beforeEach(() => {
  jest.resetAllMocks();
  mockedGetCurrentOpenApiUserId.mockReturnValue({
    getCurrentOpenApiUserId: () => ({ status: 'available', value: '900003' }),
  });
  mockedListFriends.mockResolvedValue({
    ok: true,
    data: {
      items: [{ id: 'friend-bot:900003', name: '好友 Bot', online: true }],
      total: 1,
    },
  });
});

it('queries Human friends with the Human actor type', async () => {
  const { result } = renderHook(() => useFriendBots('human_900003', true, true));

  await act(async () => Promise.resolve());

  expect(mockedListFriends).toHaveBeenCalledWith('900003', {
    actorType: 'human',
    offset: 0,
    limit: 100,
  });
  expect(result.current.friendBots).toEqual([
    expect.objectContaining({ botId: 'friend-bot:900003', displayName: '好友 Bot' }),
  ]);
});

it('marks a friend Bot as unavailable when metadata details are unresolved', async () => {
  mockedListFriends.mockResolvedValue({
    ok: true,
    data: {
      items: [{ id: 'missing-bot:900003', name: 'missing-bot:900003', online: false, detailsResolved: false }],
      total: 1,
    },
  });

  const { result } = renderHook(() => useFriendBots('human_900003', true, true));
  await act(async () => Promise.resolve());

  expect(result.current.friendBots[0]).toMatchObject({
    botId: 'missing-bot:900003',
    displayName: 'missing-bot:900003',
    chatable: false,
    detailsResolved: false,
    isFriendBot: true,
  });
});

it('folds a friend service Bot without online publication into unavailability (2026-12-21 对话菜单口径对齐)', async () => {
  mockedListFriends.mockResolvedValue({
    ok: true,
    data: {
      items: [
        {
          id: 'service-friend:900003',
          name: '好友服务 Bot',
          online: false,
          botType: 'service',
          onlineAvailable: false,
        },
      ],
      total: 1,
    },
  });

  const { result } = renderHook(() => useFriendBots('human_900003', true, true));
  await act(async () => Promise.resolve());

  expect(result.current.friendBots[0]).toMatchObject({
    botId: 'service-friend:900003',
    chatable: false,
    onlineAvailable: false,
    isFriendBot: true,
  });
});

it('passes through the friend Bot instance status for row-level unavailability (2026-10-21)', async () => {
  mockedListFriends.mockResolvedValue({
    ok: true,
    data: {
      items: [{ id: 'failed-friend-bot:900003', name: '挂掉的好友 Bot', online: false, botStatus: 'FAILED' }],
      total: 1,
    },
  });

  const { result } = renderHook(() => useFriendBots('human_900003', true, true));
  await act(async () => Promise.resolve());

  expect(result.current.friendBots[0]).toMatchObject({
    botId: 'failed-friend-bot:900003',
    status: 'FAILED',
    online: false,
  });
});

it('queries Bot friends with the full Bot uuid as actor_id', async () => {
  const { result } = renderHook(() => useFriendBots('friend-owner-bot:900003', false, true));

  await act(async () => Promise.resolve());

  expect(mockedListFriends).toHaveBeenCalledWith('friend-owner-bot:900003', {
    actorType: 'bot',
    offset: 0,
    limit: 100,
  });
  expect(result.current.friendBots).toEqual([
    expect.objectContaining({ botId: 'friend-bot:900003', displayName: '好友 Bot' }),
  ]);
});

it('preserves runtime template metadata used to identify a friend Coding Bot', async () => {
  mockedListFriends.mockResolvedValue({
    ok: true,
    data: {
      items: [
        {
          id: 'coding-friend:900003',
          name: '好友 Coding Bot',
          online: true,
          engine: 'claude_code',
          templateType: 'application_coding',
          templateName: '应用研发 Bot',
        },
      ],
      total: 1,
    },
  });

  const { result } = renderHook(() => useFriendBots('human_900003', true, true));
  await act(async () => Promise.resolve());

  expect(result.current.friendBots[0]).toMatchObject({
    botId: 'coding-friend:900003',
    engine: 'claude_code',
    templateType: 'application_coding',
    templateName: '应用研发 Bot',
    isFriendBot: true,
  });
});
