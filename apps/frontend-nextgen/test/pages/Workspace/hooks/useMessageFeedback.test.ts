/**
 * @jest-environment jsdom
 */
import { useMessageFeedback } from '@/pages/Workspace/hooks/useMessageFeedback';
import type { Block } from '@tc-chat/core';
import { notifySuccess } from '@/components/ui/notify';
import { submitMessageFeedback } from '@/services/backendApi/chat/messageFeedbackController';
import { beforeEach, describe, expect, it, jest } from '@jest/globals';
import { act, renderHook, waitFor } from '@testing-library/react';

jest.mock('@/services/backendApi/chat/messageFeedbackController');
jest.mock('@/components/ui/notify');

const submitMock = submitMessageFeedback as jest.MockedFunction<typeof submitMessageFeedback>;
const notifySuccessMock = notifySuccess as jest.MockedFunction<typeof notifySuccess>;

/** 构造 tool_execution block，验证摘要进入 message_content。 */
function toolBlocks(): Block[] {
  return [
    {
      type: 'tool_execution',
      steps: [
        { id: 's1', tool: 'search_file', title: '搜索文件', status: 'success', input: '{"q":"x"}', output: '{"hits":[]}' },
      ],
    } as Block,
  ];
}

beforeEach(() => {
  submitMock.mockReset().mockResolvedValue({ id: 1, message_id: 'm1' });
  notifySuccessMock.mockClear();
});

describe('useMessageFeedback', () => {
  const baseOptions = {
    messageId: 'm1',
    messageContent: '回答正文',
    userMessageId: 'u1',
    userMessageContent: '问题正文',
    sessionKey: 'sk-1',
    botId: 'bot-a',
    ownerId: 'owner-b',
  };

  it('提交点赞：成功后置位反馈类型并提示「已点赞」', async () => {
    const { result } = renderHook(() => useMessageFeedback(baseOptions));

    await act(async () => {
      await result.current.submitLike();
    });

    expect(result.current.feedbackType).toBe('like');
    expect(notifySuccessMock).toHaveBeenCalledWith('已点赞');
  });

  it('已选中 like 后再次点赞短路，不重复发起提交', async () => {
    const { result } = renderHook(() => useMessageFeedback(baseOptions));

    await act(async () => {
      await result.current.submitLike();
    });
    await act(async () => {
      await result.current.submitLike();
    });

    expect(submitMock).toHaveBeenCalledTimes(1);
  });

  it('点踩携带原因与补充说明提交，成功后提示「已提交反馈」', async () => {
    const { result } = renderHook(() => useMessageFeedback(baseOptions));

    await act(async () => {
      await result.current.submitDislike('回答不相关,内容不准确', '补充说明');
    });

    expect(result.current.feedbackType).toBe('dislike');
    expect(notifySuccessMock).toHaveBeenCalledWith('已提交反馈');
    expect(submitMock).toHaveBeenCalledWith(
      expect.objectContaining({
        feedbackType: 'dislike',
        reason: '回答不相关,内容不准确',
        comment: '补充说明',
      }),
    );
  });

  it('工具调用 blocks 序列化进 message_content（---\\nTool Calls: 段）', async () => {
    const { result } = renderHook(() =>
      useMessageFeedback({ ...baseOptions, blocks: toolBlocks() }),
    );

    await act(async () => {
      await result.current.submitLike();
    });

    const call = submitMock.mock.calls[0][0];
    expect(call.messageContent).toContain('回答正文');
    expect(call.messageContent).toContain('---\nTool Calls:');
    expect(call.messageContent).toContain('1. 搜索文件 (success)');
  });

  it('botId/ownerId 透传给 controller', async () => {
    const { result } = renderHook(() => useMessageFeedback(baseOptions));

    await act(async () => {
      await result.current.submitLike();
    });

    expect(submitMock).toHaveBeenCalledWith(
      expect.objectContaining({ botId: 'bot-a', ownerId: 'owner-b', sessionKey: 'sk-1' }),
    );
  });

  it('提交失败不置位反馈类型，仍可重试', async () => {
    submitMock.mockRejectedValueOnce(new Error('network down'));
    const { result } = renderHook(() => useMessageFeedback(baseOptions));

    await act(async () => {
      await result.current.submitLike();
    });

    expect(result.current.feedbackType).toBeNull();

    submitMock.mockResolvedValueOnce({ id: 1 });
    await act(async () => {
      await result.current.submitLike();
    });
    await waitFor(() => expect(result.current.feedbackType).toBe('like'));
  });
});
