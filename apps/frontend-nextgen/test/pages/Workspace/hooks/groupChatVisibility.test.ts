/** @jest-environment jsdom */
import { filterVisibleGroupMessages } from '@/pages/Workspace/hooks/groupChatHistoryUtils';
import { useGroupChatDisplayStatus } from '@/pages/Workspace/hooks/useGroupChatDisplayStatus';
import { EMPTY_CONFIRM_MS } from '@/pages/Workspace/hooks/useMessageAreaSkeleton';
import { mapGroupHistoryMessages, type GroupHistoryDto } from '@/services/workspace/groupMessageMapper';
import { afterEach, describe, expect, it, jest } from '@jest/globals';
import type { ChatMessage, TextBlock, ToolExecutionBlock } from '@tc-chat/core';
import { act, renderHook } from '@testing-library/react';

function reply(content: string, status: ChatMessage['status'] = 'done'): ChatMessage {
  return {
    id: 'reply', role: 'assistant', status, createdAt: 1, content,
    blocks: [{ type: 'text', content } as TextBlock],
  };
}

describe('协作群静默回复', () => {
  afterEach(() => { jest.useRealTimers(); });

  it.each(['N', 'NO', 'NO_', 'NO_REPL', 'NO_REPLY'])('暂缓流式前缀 %s，正文出现即展示', (prefix) => {
    expect(filterVisibleGroupMessages([reply(prefix, 'streaming')])).toEqual([]);
    const normal = reply('NOTICE', 'streaming');
    expect(filterVisibleGroupMessages([normal])).toEqual([normal]);
  });

  it.each([' NO_REPLY\n', 'no_reply', '{"action": "NO_REPLY"}'])('终态和历史不渲染 %s', (text) => {
    expect(filterVisibleGroupMessages([reply(text), reply(text, 'history')])).toEqual([]);
  });

  it('保留真实 NO，仅在 final 证明是静默控制词时隐藏残留前缀', () => {
    const normal = reply('NO');
    const truncated = { ...normal, extra: { payload: {
      state: 'final', message: { content: [{ type: 'text', text: 'NO_REPLY' }] },
    } } };
    expect(filterVisibleGroupMessages([truncated])).toEqual([]);
    expect(filterVisibleGroupMessages([normal, reply('NO', 'history')])).toHaveLength(2);
  });

  it('不改写用户提问、系统消息、正文、异常和已终止消息', () => {
    const messages: ChatMessage[] = [
      { ...reply('NO_REPLY'), role: 'user' }, { ...reply('NO_REPLY'), role: 'system' },
      reply('请解释 NO_REPLY'), reply('{"action":"NO_REPLY","reason":"test"}'),
      reply('NO_REPLY', 'aborted'), reply('NO_REPLY', 'error'),
    ];
    expect(filterVisibleGroupMessages(messages)).toEqual(messages);
  });

  it('只移除静默文本块，保留工具记录且不修改 SDK 原消息', () => {
    const message = reply('NO_REPLY');
    const tool: ToolExecutionBlock = { type: 'tool_execution', steps: [] };
    message.blocks = [...message.blocks!, tool];
    const [visible] = filterVisibleGroupMessages([message]);
    expect(visible.content).toBe('');
    expect(visible.blocks).toEqual([tool]);
    expect(message.content).toBe('NO_REPLY');
    expect(message.blocks).toHaveLength(2);
  });

  it('静默回复不残留单独的思考气泡，但保留附件', () => {
    const message = reply('NO_REPLY');
    message.blocks = [{ type: 'thinking' }, ...message.blocks!];
    expect(filterVisibleGroupMessages([message])).toEqual([]);
    message.attachments = [{ type: 'image', fileName: 'file.png', mimeType: 'image/png', content: 'image' }];
    expect(filterVisibleGroupMessages([message])).toEqual([{ ...message, content: '', blocks: [] }]);
  });

  it.each([['进度', 'NO_REPLY'], ['NO_REPLY', '进度']])('同轮历史聚合保留正文（%s / %s）', (a, b) => {
    const rows = [a, b].map((content, index): GroupHistoryDto => ({
      id: String(index), timestamp: index + 1, sender: 'bot', role: 'assistant', message_type: 'bot', run_id: 'run', content,
    }));
    const [visible] = filterVisibleGroupMessages(mapGroupHistoryMessages(rows));
    expect(visible.content).toBe('进度');
    expect(visible.blocks).toEqual([{ type: 'text', content: '进度' }]);
  });

  it('只有静默终态的历史可进入空态，只有流式占位时仍等待', () => {
    jest.useFakeTimers();
    const { result, rerender } = renderHook((messages: ChatMessage[]) => useGroupChatDisplayStatus({
      sessionId: 'session', rawStatus: 'connected', provider: null, messages,
    }), { initialProps: [reply('NO', 'streaming')] });
    act(() => result.current.onEnterOutcome('ready', false));
    act(() => { jest.advanceTimersByTime(EMPTY_CONFIRM_MS); });
    expect(result.current.status).toBe('connecting');
    rerender([reply('NO_REPLY', 'history')]);
    act(() => { jest.advanceTimersByTime(EMPTY_CONFIRM_MS); });
    expect(result.current.status).toBe('connected');
  });
});
