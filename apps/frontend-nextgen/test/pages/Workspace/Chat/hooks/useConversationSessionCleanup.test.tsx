/** @jest-environment jsdom */
import type { ConversationBotView } from '@/domain/conversation/types';
import { useConversationSessionCleanup } from '@/pages/Workspace/Chat/hooks/useConversationSessionCleanup';
import { botSessionService } from '@/services/workspace/botSessionService';
import { conversationService } from '@/services/workspace/conversationService';
import { conversationSessionActionService } from '@/services/workspace/conversationSessionActionService';
import { useConversationStore } from '@/stores/conversationStore';
import { beforeEach, describe, expect, it, jest } from '@jest/globals';
import { act, renderHook } from '@testing-library/react';

jest.mock('@/services/workspace/conversationService', () => ({
  conversationService: {
    listManagedSessions: require('jest-mock').fn(),
    listFriendBotSessions: require('jest-mock').fn(),
  },
}));
jest.mock('@/services/workspace/botSessionService', () => ({
  botSessionService: { deleteSession: require('jest-mock').fn() },
}));
jest.mock('@/services/workspace/conversationSessionActionService', () => ({
  conversationSessionActionService: { apply: require('jest-mock').fn() },
}));
jest.mock('@/capabilities', () => ({
  getCapabilities: () => ({ getCodingBotConversationHost: () => ({ value: null }) }),
}));

const listManagedSessions = conversationService.listManagedSessions as jest.Mock;
const deleteSession = botSessionService.deleteSession as jest.Mock;
const applyAction = conversationSessionActionService.apply as jest.Mock;

const botView: ConversationBotView = {
  section: 'managed',
  bot: {
    botId: 'bot-1',
    realBotId: 'bot-1',
    displayName: '测试 Bot',
    online: true,
    chatable: true,
  },
};

const session = (sessionId: string, title: string) => ({
  sessionId,
  botId: 'bot-1',
  title,
  messageCount: 1,
  gmtCreate: '2026-12-14T10:00:00Z',
  gmtModified: '2026-12-14T10:00:00Z',
});

const findView = (botId: string) => (botId === 'bot-1' ? botView : undefined);

const setup = () => renderHook(() => useConversationSessionCleanup({ userId: 'u1', findView }));

describe('useConversationSessionCleanup', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    useConversationStore.getState().reset();
  });

  it('空模式或非本人范围直接拒绝，不发起扫描', async () => {
    const { result } = setup();
    const empty = await act(() =>
      result.current.preview({ botId: 'bot-1', section: 'managed', origin: 'mine', scope: 'all', pattern: ' ' }),
    );
    expect(empty.ok).toBe(false);

    const others = await act(() =>
      result.current.preview({ botId: 'bot-1', section: 'managed', origin: 'others', scope: 'all', pattern: 'tmp-' }),
    );
    expect(others.ok).toBe(false);
    expect(listManagedSessions).not.toHaveBeenCalled();
  });

  it('有界翻页扫描并按模糊名称过滤命中列表', async () => {
    listManagedSessions
      .mockResolvedValueOnce({
        ok: true,
        data: { items: [session('s1', 'tmp-a'), session('s2', 'normal')], total: 3, hasMore: true },
      })
      .mockResolvedValueOnce({
        ok: true,
        data: { items: [session('s3', 'TMP-b')], total: 3, hasMore: false },
      });
    const { result } = setup();
    const preview = await act(() =>
      result.current.preview({ botId: 'bot-1', section: 'managed', origin: 'mine', scope: 'all', pattern: 'tmp-' }),
    );
    expect(listManagedSessions).toHaveBeenCalledTimes(2);
    expect(preview.ok).toBe(true);
    expect(preview.items.map((item) => item.sessionId)).toEqual(['s1', 's3']);
    expect(preview.scanned).toBe(3);
    expect(preview.truncated).toBe(false);
  });

  it('逐条删除选中会话并返回成功/失败计数，成功后失效会话列表缓存', async () => {
    deleteSession
      .mockResolvedValueOnce({ ok: true, data: null })
      .mockResolvedValueOnce({ ok: false, error: { friendlyMessage: '删除失败' } });
    const invalidate = jest.spyOn(useConversationStore.getState(), 'invalidateBotSessionList');
    const { result } = setup();
    const removed = await act(() =>
      result.current.remove({ botId: 'bot-1', section: 'managed', sessionIds: ['s1', 's2'] }),
    );
    expect(deleteSession).toHaveBeenCalledTimes(2);
    expect(applyAction).toHaveBeenCalledTimes(1);
    expect(removed).toMatchObject({ ok: false, deleted: 1, failed: 1 });
    expect(removed.message).toContain('1 个失败');
    expect(invalidate).toHaveBeenCalledWith('bot-1');
  });
});
