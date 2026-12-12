/** @jest-environment jsdom */
import type { IdentityView } from '@/domain/collaboration';
import * as sessionController from '@/services/backendApi/collaboration/sessionController';
import { BackendRequestError } from '@/services/backendApi/httpClient';
import { sessionService } from '@/services/workspace/sessionService';
import { useErrorNotifyStore } from '@/stores/errorNotifyStore';
import { useWorkspaceStore } from '@/stores/workspaceStore';
import { afterEach, beforeEach, describe, expect, it, jest } from '@jest/globals';

// 使用 auto-mock（不带 factory），避免在 hoisted factory 内引用 jest.fn() —— 与 @jest/globals 一起会触发 TDZ。
// auto-mock 会把 createSession/updateSession/deleteSession/listGroupSessions 替成 jest.fn()，下方强取即可。
jest.mock('@/services/backendApi/collaboration/sessionController');
const sc = sessionController as unknown as Record<string, jest.Mock<any>>;

beforeEach(() => {
  jest.resetAllMocks();
  window.localStorage.clear();
});

it('createNewSession maps to SessionView with favorite false', async () => {
  sc.createSession.mockResolvedValue({
    code: 20000,
    message: '',
    request_id: 'r',
    data: {
      session_id: 'g1:s9',
      group_id: 'g1',
      title: '新会话',
      status: 'running',
      participants: [],
      created_at: 1,
      updated_at: 2,
    },
  });
  const res = await sessionService.createNewSession('g1', '新会话');
  expect(res.ok && res.data).toMatchObject({
    sessionId: 'g1:s9',
    groupId: 'g1',
    title: '新会话',
    favorite: false,
    participantDetailsLoaded: true,
  });
  // acting_bot_id 取当前角色 id（创建请求时 activeIdentityId 为空则不传）。
  expect(sc.createSession).toHaveBeenCalledWith('g1', { title: '新会话', input: undefined });
});

it('createNewSession 以 activeIdentityId 作为 acting_bot_id 传递当前角色', async () => {
  useWorkspaceStore.getState().reset();
  useWorkspaceStore
    .getState()
    .setIdentities([{ id: 'human_900003', kind: 'user', displayName: '当前用户', online: true }], 'human_900003');
  try {
    sc.createSession.mockResolvedValue({
      code: 20000,
      message: '',
      request_id: 'r',
      data: {
        session_id: 'g1:s10',
        group_id: 'g1',
        title: '',
        status: 'running',
        participants: [],
        created_at: 1,
        updated_at: 2,
      },
    });
    await sessionService.createNewSession('g1', '新会话', '协作目标');
    expect(sc.createSession).toHaveBeenCalledWith('g1', {
      title: '新会话',
      input: { query: '协作目标' },
      acting_bot_id: 'human_900003',
    });
  } finally {
    useWorkspaceStore.getState().reset();
  }
});

describe('createNewSession acting_bot_id = 当前角色 id（契约锁定）', () => {
  const identities: IdentityView[] = [
    { id: 'human_1', kind: 'user', displayName: '章梧', online: true },
    { id: 'bot_a:1', kind: 'bot', displayName: 'Alpha', online: true },
  ];

  const mockCreateSession = () => {
    sc.createSession.mockResolvedValue({
      code: 20000,
      message: '',
      request_id: 'r',
      data: {
        session_id: 'g1:s1',
        group_id: 'g1',
        title: '',
        status: 'running',
        participants: [],
        created_at: 1,
        updated_at: 2,
      },
    });
  };

  beforeEach(() => {
    // reset() 为 resetWorkspace() 的超集，且额外清空 activeIdentityId（属顶层状态），保证用例间隔离。
    useWorkspaceStore.getState().reset();
  });

  afterEach(() => {
    useWorkspaceStore.getState().reset();
  });

  it('bot 身份激活时，acting_bot_id 为当前 bot 角色 id', async () => {
    useWorkspaceStore.getState().setIdentities(identities, 'bot_a:1');
    mockCreateSession();
    await sessionService.createNewSession('g1');
    const body = sc.createSession.mock.calls[0][1];
    expect(body.acting_bot_id).toBe('bot_a:1');
  });

  it('human 身份激活时，acting_bot_id 为当前 human 角色 id', async () => {
    useWorkspaceStore.getState().setIdentities(identities, 'human_1');
    mockCreateSession();
    await sessionService.createNewSession('g1');
    const body = sc.createSession.mock.calls[0][1];
    expect(body.acting_bot_id).toBe('human_1');
  });

  it('无激活身份时，请求体不含 acting_bot_id 键', async () => {
    useWorkspaceStore.getState().setIdentities(identities, null);
    mockCreateSession();
    await sessionService.createNewSession('g1');
    const body = sc.createSession.mock.calls[0][1];
    expect(Object.prototype.hasOwnProperty.call(body, 'acting_bot_id')).toBe(false);
  });
});

it('setFavorite true calls collect API and returns collected status', async () => {
  sc.collectSession.mockResolvedValue({
    code: 20000,
    message: '',
    request_id: 'r',
    data: { collected: true },
  });
  const res = await sessionService.setFavorite('me', 's1', true);
  expect(res.ok && res.data).toBe(true);
  expect(sc.collectSession).toHaveBeenCalledWith('s1', { participant: 'me' });
});

it('setFavorite false calls uncollect API and returns uncollected status', async () => {
  sc.uncollectSession.mockResolvedValue({
    code: 20000,
    message: '',
    request_id: 'r',
    data: { collected: false },
  });
  const res = await sessionService.setFavorite('me', 's1', false);
  expect(res.ok && res.data).toBe(false);
  expect(sc.uncollectSession).toHaveBeenCalledWith('s1', { participant: 'me' });
});

it('getVisibleSessions filters by tab and search, sorts by lastMessageAt desc', () => {
  const sessions = [
    {
      sessionId: 's1',
      groupId: 'g',
      title: 'hello',
      kind: 'chat',
      status: 'running',
      participants: [],
      lastMessageAt: 3,
      createdAt: 1,
      favorite: false,
    },
    {
      sessionId: 's2',
      groupId: 'g',
      title: 'World',
      kind: 'chat',
      status: 'running',
      participants: [],
      lastMessageAt: 8,
      createdAt: 2,
      favorite: false,
    },
  ] as any;
  expect(
    sessionService.getVisibleSessions(sessions, { tab: 'all', search: 'world', favorites: [] }).map((s) => s.sessionId),
  ).toEqual(['s2']);
  expect(
    sessionService
      .getVisibleSessions(sessions, { tab: 'favorite', search: '', favorites: ['s1'] })
      .map((s) => s.sessionId),
  ).toEqual(['s1']);
  expect(
    sessionService.getVisibleSessions(sessions, { tab: 'all', search: '', favorites: [] }).map((s) => s.sessionId),
  ).toEqual(['s2', 's1']);
});

it('deleteSession maps 409 to friendly conflict', async () => {
  sc.deleteSession.mockRejectedValue({ status: 409 });
  const res = await sessionService.deleteSession('s1');
  expect(res.ok).toBe(false);
  expect(!res.ok && res.error.friendlyMessage).toContain('已变更');
});

const memberDetail = {
  session_id: 's1',
  group_id: 'g1',
  title: '会话',
  status: 'running',
  participants: [
    { actor_id: 'b1', actor_kind: 'bot', name: 'Alpha', role: 'driver', mode: 'muted' },
    { actor_id: 'human_1', actor_kind: 'human', name: '章梧', role: 'consultant', mode: 'present' },
  ],
  created_at: 1,
  updated_at: 2,
};

it('updateMemberMode PATCHes mode and returns refreshed session with participants', async () => {
  sc.updateSessionMemberMode.mockResolvedValue({
    code: 20000,
    message: '',
    request_id: 'r',
    data: {
      actor_id: 'b1',
      actor_kind: 'bot',
      name: 'Alpha',
      role: 'driver',
      mode: 'muted',
    },
  });
  sc.getSession.mockResolvedValue({
    code: 20000,
    message: '',
    request_id: 'r',
    data: memberDetail,
  });
  const res = await sessionService.updateMemberMode('s1', 'b1', 'muted');
  expect(sc.updateSessionMemberMode).toHaveBeenCalledWith('s1', 'b1', { mode: 'muted' });
  expect(sc.getSession).toHaveBeenCalledWith('s1');
  expect(res.ok && res.data.participants).toEqual([
    expect.objectContaining({ actorId: 'b1', mode: 'muted' }),
    expect.objectContaining({ actorId: 'human_1', mode: 'present' }),
  ]);
});

it('updateMemberMode maps failure to friendly error', async () => {
  sc.updateSessionMemberMode.mockRejectedValue(new Error('boom'));
  const res = await sessionService.updateMemberMode('s1', 'human_1', 'present');
  expect(res.ok).toBe(false);
  expect(!res.ok && res.error.friendlyMessage).toContain('更新会话成员状态失败');
});

it('updateMemberScope PATCH 仅携带 message_view_scope（无 mode 键）并刷新会话详情', async () => {
  sc.updateSessionMemberMode.mockResolvedValue({
    code: 20000,
    message: '',
    request_id: 'r',
    data: {
      actor_id: 'human_1',
      actor_kind: 'human',
      name: '章梧',
      role: 'consultant',
      mode: 'present',
      message_view_scope: 'participant',
    },
  });
  sc.getSession.mockResolvedValue({
    code: 20000,
    message: '',
    request_id: 'r',
    data: memberDetail,
  });
  const res = await sessionService.updateMemberScope('s1', 'human_1', 'participant');
  expect(sc.updateSessionMemberMode).toHaveBeenCalledWith('s1', 'human_1', { message_view_scope: 'participant' });
  expect(sc.getSession).toHaveBeenCalledWith('s1');
  expect(res.ok).toBe(true);
});

it('updateMemberScope maps failure to friendly error', async () => {
  sc.updateSessionMemberMode.mockRejectedValue(new Error('boom'));
  const res = await sessionService.updateMemberScope('s1', 'human_1', 'participant');
  expect(res.ok).toBe(false);
  expect(!res.ok && res.error.friendlyMessage).toContain('切换消息视角失败');
});

it('loadSessionsByIds keeps identity summaries without throwing away avatars', async () => {
  sc.listGroupSessions.mockResolvedValue({
    code: 20000,
    message: '',
    request_id: 'r',
    data: {
      items: [
        {
          session_id: 's1',
          group_id: 'g1',
          title: '会话',
          status: 'running',
          participants: [
            { actor_id: 'b1', actor_kind: 'bot', name: 'Alpha', avatar_url: ' /b1.png ' },
            { actor_id: 'h1', actor_kind: 'human', name: null, avatar_url: null },
          ],
          created_at: 1,
          updated_at: 2,
        },
      ],
      offset: 0,
      limit: 50,
      total: 1,
    },
  });

  const sessions = await sessionService.loadSessionsByIds('g1', 0);

  expect(sessions[0].participants).toEqual([]);
  expect(sessions[0].participantDetailsLoaded).toBe(false);
  expect(sessions[0].participantSummaries).toEqual([
    { actorId: 'b1', kind: 'bot', name: 'Alpha', avatarUrl: '/b1.png' },
    { actorId: 'h1', kind: 'human', name: 'h1', avatarUrl: undefined },
  ]);
});

it('getSessionDetail returns SessionView with participants', async () => {
  sc.getSession.mockResolvedValue({
    code: 20000,
    message: '',
    request_id: 'r',
    data: {
      session_id: 's1',
      group_id: 'g1',
      title: '会话',
      status: 'running',
      participants: [
        { actor_id: 'b1', actor_kind: 'bot', name: 'Alpha', role: 'driver', mode: 'muted' },
        { actor_id: 'human_1', actor_kind: 'human', name: '章梧', role: 'consultant', mode: 'present' },
      ],
      created_at: 1,
      updated_at: 2,
    },
  });
  const res = await sessionService.getSessionDetail('s1');
  expect(sc.getSession).toHaveBeenCalledWith('s1');
  expect(res.ok && res.data.participants).toEqual([
    expect.objectContaining({ actorId: 'b1', mode: 'muted' }),
    expect.objectContaining({ actorId: 'human_1', mode: 'present' }),
  ]);
  expect(res.ok && res.data.participantDetailsLoaded).toBe(true);
  expect(res.ok && res.data.participantSummaries).toEqual([
    { actorId: 'b1', kind: 'bot', name: 'Alpha', avatarUrl: undefined },
    { actorId: 'human_1', kind: 'human', name: '章梧', avatarUrl: undefined },
  ]);
});

it('addMember POSTs participant and returns refreshed session', async () => {
  sc.addSessionParticipant.mockResolvedValue({
    code: 20000,
    message: '',
    request_id: 'r',
    data: { actor_id: 'bot-2', actor_kind: 'bot', name: 'Beta', role: 'member', mode: 'present' },
  });
  sc.getSession.mockResolvedValue({
    code: 20000,
    message: '',
    request_id: 'r',
    data: memberDetail,
  });
  const res = await sessionService.addMember('s1', 'bot-2');
  expect(sc.addSessionParticipant).toHaveBeenCalledWith('s1', 'bot-2');
  expect(sc.getSession).toHaveBeenCalledWith('s1');
  expect(res.ok && res.data.participants).toEqual([
    expect.objectContaining({ actorId: 'b1' }),
    expect.objectContaining({ actorId: 'human_1' }),
  ]);
});

describe('addMember conflict recovery', () => {
  function rejectAdd(code: string, status = 409) {
    sc.addSessionParticipant.mockRejectedValue(new BackendRequestError('POST failed', {
      status, apiPath: '/openapi/v1/collaboration/sessions/s1/participants',
      data: { code: status * 100, data: { error_code: code } }, toastKey: 'add-conflict',
    }));
  }

  it('uses the refreshed roster without a failure notification when the member is confirmed', async () => {
    rejectAdd('participant_already_exists');
    useErrorNotifyStore.getState().enqueue({ toastKey: 'add-conflict', message: 'POST failed' });
    sc.getSession.mockResolvedValue({ data: memberDetail });

    const result = await sessionService.addMember('s1', 'b1');

    expect(result.ok && result.data.participants.map(p => p.actorId)).toEqual(['b1', 'human_1']);
    expect(sc.getSession).toHaveBeenCalledWith('s1');
    expect(sc.addSessionParticipant).toHaveBeenCalledTimes(1);
    expect(useErrorNotifyStore.getState().drain()).toContainEqual(
      expect.objectContaining({ toastKey: 'add-conflict', cancelled: true }),
    );
  });

  it('keeps the conflict when the target is missing from the refreshed roster', async () => {
    rejectAdd('participant_already_exists');
    sc.getSession.mockResolvedValue({ data: memberDetail });
    expect(await sessionService.addMember('s1', 'missing')).toMatchObject({ ok: false, error: { code: 'SESSION_CONFLICT' } });
    expect(sc.getSession).toHaveBeenCalledTimes(1);
  });

  it('returns the read error when membership cannot be verified', async () => {
    rejectAdd('participant_already_exists');
    sc.getSession.mockRejectedValue(new Error('offline'));
    expect(await sessionService.addMember('s1', 'b1')).toMatchObject({ ok: false, error: { code: 'SESSION_DETAIL_FAILED' } });
  });

  it.each([[409, 'state_conflict'], [403, 'participant_already_exists']] as const)(
    'does not reconcile HTTP %i with code %s', async (status, code) => {
      rejectAdd(code, status);
      expect((await sessionService.addMember('s1', 'b1')).ok).toBe(false);
      expect(sc.getSession).not.toHaveBeenCalled();
    },
  );
});

// round-7 静默错误呈现族:错误语义不可再压平为「请稍后重试」,按状态透传语义化文案。
it('addMember maps 403 to permission-denied semantics instead of generic retry copy', async () => {
  sc.addSessionParticipant.mockRejectedValue({ status: 403 });
  const res = await sessionService.addMember('s1', 'bot-2');
  expect(res.ok).toBe(false);
  expect(!res.ok && res.error.friendlyMessage).toBe('当前账号暂无权限执行该操作');
});

it('removeMember maps 404 to resource-gone semantics', async () => {
  sc.deleteSessionParticipant.mockRejectedValue({ status: 404 });
  const res = await sessionService.removeMember('s1', 'bot-2');
  expect(res.ok).toBe(false);
  expect(!res.ok && res.error.friendlyMessage).toBe('访问的资源不存在或已被移除');
});

it('addMember keeps operation-specific fallback for status-less failures', async () => {
  sc.addSessionParticipant.mockRejectedValue(new Error('network'));
  const res = await sessionService.addMember('s1', 'bot-2');
  expect(res.ok).toBe(false);
  expect(!res.ok && res.error.friendlyMessage).toBe('添加会话成员失败，请稍后重试。');
});

it('removeMember DELETEs participant and returns refreshed session', async () => {
  sc.deleteSessionParticipant.mockResolvedValue({
    code: 20000,
    message: '',
    request_id: 'r',
    data: { deleted: true },
  });
  sc.getSession.mockResolvedValue({
    code: 20000,
    message: '',
    request_id: 'r',
    data: memberDetail,
  });
  const res = await sessionService.removeMember('s1', 'bot-2');
  expect(sc.deleteSessionParticipant).toHaveBeenCalledWith('s1', 'bot-2');
  expect(sc.getSession).toHaveBeenCalledWith('s1');
  expect(res.ok).toBe(true);
});

it('leaveSession succeeds after DELETE without requesting the departed session detail', async () => {
  sc.deleteSessionParticipant.mockResolvedValue({ code: 20000, data: { deleted: true } });
  // 当前 Bot 已退出，详情请求必然无权限；退出成功不能依赖详情读取。
  sc.getSession.mockRejectedValue({ status: 403 });

  const res = await sessionService.leaveSession('s1', 'bot-self');

  expect(sc.deleteSessionParticipant).toHaveBeenCalledWith('s1', 'bot-self');
  expect(sc.getSession).not.toHaveBeenCalled();
  expect(res).toEqual({ ok: true, data: null });
});

it.each([
  [403, '当前账号暂无权限执行该操作'],
  [404, '访问的资源不存在或已被移除'],
  [undefined, '退出会话失败，请稍后重试。'],
])('leaveSession preserves DELETE failure semantics (status %s)', async (status, message) => {
  sc.deleteSessionParticipant.mockRejectedValue({ status });

  const res = await sessionService.leaveSession('s1', 'bot-self');

  expect(res.ok).toBe(false);
  expect(!res.ok && res.error.friendlyMessage).toBe(message);
  expect(sc.getSession).not.toHaveBeenCalled();
});

it('leaveSession maps 409 to friendly conflict', async () => {
  sc.deleteSessionParticipant.mockRejectedValue({ status: 409 });
  const res = await sessionService.leaveSession('s1', 'human_1');
  expect(res.ok).toBe(false);
  expect(!res.ok && res.error.code).toBe('SESSION_CONFLICT');
});

it('getSessionDetail 失败：取消协议层全局错误提示（读侧静默用途，调用方均自行处理失败）', async () => {
  // 协议层（backendRequest）失败时会 enqueue 默认提示并抛出携带 toastKey 的错误；
  // 会话详情查询的调用方（成员补齐/陈旧选中兜底探测/深链反查）全部自行静默处理失败，
  // 已退出/已删除会话的反查「必然失败」不应变成用户可见报错。
  useErrorNotifyStore.getState().reset();
  useErrorNotifyStore.getState().enqueue({ toastKey: 'k-detail-1', message: 'boom', apiPath: '/sessions/s1' });
  sc.getSession.mockRejectedValue(Object.assign(new Error('boom'), { toastKey: 'k-detail-1' }));

  const res = await sessionService.getSessionDetail('s1');

  expect(res.ok).toBe(false);
  const items = useErrorNotifyStore.getState().drain();
  expect(items.some((it) => it.toastKey === 'k-detail-1' && it.cancelled)).toBe(true);
  useErrorNotifyStore.getState().reset();
});

it.each(['send', 'inject'] as const)(
  'createNewSession forwards context_delivery=%s with message scope',
  async (delivery) => {
    sc.createSession.mockResolvedValue({
      data: {
        session_id: 'g1:s11',
        group_id: 'g1',
        status: 'running',
        participants: [],
        created_at: 1,
        updated_at: 1,
      },
    });
    await sessionService.createNewSession('g1', undefined, undefined, 'participant', delivery);
    expect(sc.createSession).toHaveBeenCalledWith(
      'g1',
      expect.objectContaining({
        context_delivery: delivery,
        message_view_scope: 'participant',
      }),
    );
  },
);
