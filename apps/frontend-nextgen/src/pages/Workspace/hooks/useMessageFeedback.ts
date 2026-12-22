/**
 * useMessageFeedback - 消息 like/dislike 反馈 hook（Bot 单聊）
 *
 * 职责：
 * - 封装对 messageFeedbackController 的调用，组装含工具调用摘要的 message_content 快照
 * - 维护当前消息在本地的 feedback 选中状态（后端未暴露单条查询接口，刷新/重进后重置，
 *   后端按 message_id+user_id+env 幂等 upsert 兜底）
 * - 成功经 notifySuccess 提示；失败经 safeReportError 收口（协议层已提示的不再重复）
 */
import type { Block } from '@tc-chat/core';
import { notifySuccess } from '@/components/ui/notify';
import type { MessageFeedbackType, SubmitMessageFeedbackParams } from '@/services/workspace/messageFeedbackService';
import { submitMessageFeedback } from '@/services/workspace/messageFeedbackService';
import { safeReportError } from '@/utils/errorToast';
import { buildFeedbackMessageContent } from '@/utils/messageFeedbackContent';
import { useCallback, useState } from 'react';

export type UseMessageFeedbackOptions = Omit<
  SubmitMessageFeedbackParams,
  'feedbackType' | 'reason' | 'comment'
> & {
  /** assistant 消息的结构化 blocks，会把 tool_execution 序列化进 message_content */
  blocks?: Block[];
};

export interface UseMessageFeedbackReturn {
  /** 当前本地已选中的反馈类型（null = 未反馈） */
  feedbackType: MessageFeedbackType | null;
  /** 是否正在提交 */
  isLoading: boolean;
  /** 提交 like（已选 like 时幂等跳过） */
  submitLike: () => Promise<void>;
  /** 提交 dislike，可附带原因与补充说明 */
  submitDislike: (reason?: string, comment?: string) => Promise<void>;
}

/**
 * @param options 除 feedbackType / reason / comment 外的反馈元数据
 *                通常由调用方从消息上下文注入（messageId / messageContent / sessionKey / botId 等）
 */
export function useMessageFeedback(options: UseMessageFeedbackOptions): UseMessageFeedbackReturn {
  const [feedbackType, setFeedbackType] = useState<MessageFeedbackType | null>(null);
  const [isLoading, setIsLoading] = useState(false);

  // 已选中同一反馈类型时跳过，防重复提交（后端幂等 upsert 语义上可覆盖，前端直接短路）
  const isSameType = (type: MessageFeedbackType) => feedbackType === type;

  const submit = useCallback(
    async (type: MessageFeedbackType, reason?: string, comment?: string): Promise<void> => {
      if (!options.messageId) {
        safeReportError(new Error('消息 ID 缺失，无法提交反馈'), { title: '提交反馈失败' });
        return;
      }
      const { blocks, ...baseParams } = options;

      setIsLoading(true);
      try {
        await submitMessageFeedback({
          ...baseParams,
          messageContent: buildFeedbackMessageContent(baseParams.messageContent, blocks),
          feedbackType: type,
          reason,
          comment,
        });
        setFeedbackType(type);
        notifySuccess(type === 'like' ? '已点赞' : '已提交反馈');
      } catch (err) {
        safeReportError(err, { title: '提交反馈失败' });
      } finally {
        setIsLoading(false);
      }
    },
    [options],
  );

  const submitLike = useCallback(async () => {
    if (isSameType('like')) return;
    await submit('like');
  }, [feedbackType, submit]);

  const submitDislike = useCallback(
    async (reason?: string, comment?: string) => {
      if (isSameType('dislike')) return;
      await submit('dislike', reason, comment);
    },
    [feedbackType, submit],
  );

  return {
    feedbackType,
    isLoading,
    submitLike,
    submitDislike,
  };
}
