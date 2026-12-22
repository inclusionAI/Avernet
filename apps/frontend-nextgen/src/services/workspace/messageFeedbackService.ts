import {
  MessageFeedbackBusinessError,
  submitMessageFeedback as submitViaController,
  type MessageFeedbackRecord,
  type MessageFeedbackType,
  type SubmitMessageFeedbackParams,
} from '@/services/backendApi/chat/messageFeedbackController';

export type {
  MessageFeedbackRecord,
  MessageFeedbackType,
  SubmitMessageFeedbackParams,
};

/**
 * 提交 Bot 单聊消息的 like/dislike 反馈（workspace 门面）。
 *
 * 分层口径（TC-G002）：pages 下的 hook 不得直接触碰 backendApi controller，
 * 经由本 service 转发；契约细节（legacy-agentclaw 宿主、幂等 upsert、
 * business error 语义）见 messageFeedbackController 头注释。
 */
export function submitMessageFeedback(
  params: SubmitMessageFeedbackParams,
): Promise<MessageFeedbackRecord> {
  return submitViaController(params);
}

export { MessageFeedbackBusinessError };
