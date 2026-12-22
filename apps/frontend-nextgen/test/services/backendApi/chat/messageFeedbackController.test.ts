import {
  MessageFeedbackBusinessError,
  submitMessageFeedback,
} from '@/services/backendApi/chat/messageFeedbackController';
import * as httpClient from '@/services/backendApi/httpClient';
import { beforeEach, describe, expect, it, jest } from '@jest/globals';

jest.mock('@/services/backendApi/httpClient');
const backendRequest = (httpClient as unknown as { backendRequest: jest.Mock<any> }).backendRequest;

/** 读取最近一次 backendRequest 调用的请求体。 */
function lastBody(): Record<string, unknown> {
  const [, options] = backendRequest.mock.calls[backendRequest.mock.calls.length - 1];
  return options.data as Record<string, unknown>;
}

beforeEach(() => {
  backendRequest.mockReset().mockResolvedValue({
    success: true,
    message: 'ok',
    error_code: 200,
    data: { id: 1, message_id: 'm1', feedback_type: 'like' },
  });
});

describe('messageFeedbackController', () => {
  it('组合 botId:ownerId 复合 bot_id 并 POST 到消息路径', async () => {
    await submitMessageFeedback({
      messageId: 'm/1',
      feedbackType: 'dislike',
      messageContent: '答非所问',
      userMessageId: 'u1',
      userMessageContent: '帮我查天气',
      sessionKey: 'sk-1',
      botId: 'bot-a',
      ownerId: 'owner-b',
      reason: '回答不相关',
      comment: '没有给出城市天气',
    });

    expect(backendRequest).toHaveBeenCalledTimes(1);
    const [url, options] = backendRequest.mock.calls[0];
    // 消息 ID 需 URL 编码后作为路径段
    expect(url).toBe('/api/v1/bot-message-feedback/m%2F1');
    expect(options.method).toBe('POST');
    expect(lastBody()).toEqual({
      feedback_type: 'dislike',
      message_content: '答非所问',
      user_message_id: 'u1',
      user_message_content: '帮我查天气',
      bot_id: 'bot-a:owner-b',
      session_key: 'sk-1',
      reason: '回答不相关',
      comment: '没有给出城市天气',
    });
  });

  it('仅 botId 时回退裸 botId，ownerId 缺失不拼接冒号', async () => {
    await submitMessageFeedback({
      messageId: 'm1',
      feedbackType: 'like',
      botId: 'bot-a',
    });
    expect(lastBody().bot_id).toBe('bot-a');
  });

  it('botId 缺失时空串回退（后端必填契约，不省略字段）', async () => {
    await submitMessageFeedback({ messageId: 'm1', feedbackType: 'like' });
    expect(lastBody()).toEqual({
      feedback_type: 'like',
      message_content: '',
      user_message_id: '',
      user_message_content: '',
      bot_id: '',
    });
  });

  it('点赞不携带 reason/comment，即使误传也不序列化', async () => {
    await submitMessageFeedback({
      messageId: 'm1',
      feedbackType: 'like',
      reason: '误传的原因',
      comment: '误传的评论',
    });
    expect(lastBody()).not.toHaveProperty('reason');
    expect(lastBody()).not.toHaveProperty('comment');
  });

  it('点踩时空原因与空评论不序列化；sessionKey 缺失同样省略', async () => {
    await submitMessageFeedback({
      messageId: 'm1',
      feedbackType: 'dislike',
      reason: '',
      comment: undefined,
    });
    expect(lastBody()).not.toHaveProperty('reason');
    expect(lastBody()).not.toHaveProperty('comment');
    expect(lastBody()).not.toHaveProperty('session_key');
  });

  it('业务失败（success=false）抛 MessageFeedbackBusinessError 携带错误码', async () => {
    backendRequest.mockResolvedValueOnce({
      success: false,
      message: 'feedback_type must be one of...',
      error_code: 4000,
      data: null,
    });

    const promise = submitMessageFeedback({ messageId: 'm1', feedbackType: 'like' });
    await expect(promise).rejects.toBeInstanceOf(MessageFeedbackBusinessError);
    await expect(promise).rejects.toMatchObject({ errorCode: 4000 });
  });

  it('成功时返回后端记录（snake_case data）', async () => {
    const record = await submitMessageFeedback({ messageId: 'm1', feedbackType: 'like' });
    expect(record).toMatchObject({ id: 1, message_id: 'm1', feedback_type: 'like' });
  });
});
