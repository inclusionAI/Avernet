import { backendRequest } from '../httpClient';

/**
 * MessageFeedbackController - 单条 Bot 消息 like/dislike 反馈接口
 *
 * 对接社区后端 /api/v1/bot-message-feedback（agentclaw.community.adapters.http.bot_message_feedback.router）。
 * 该前缀不在 TeamClaw Gateway 登记面内（实测 PRE 下 /api 兜底打 Gateway 得 404001 no route），
 * 须由 dev/部署代理窄路由直连 AgentClaw 管理后端（legacy-agentclaw：dev=agentclaw-pre/prod）。
 *
 * 契约要点（与后端 SubmitFeedbackRequest 对齐）：
 * - message_content / user_message_id / user_message_content / bot_id 为必填，
 *   上下文不可得时前端以空串回退而非省略（省略会被 pydantic 422 拒绝）；
 * - session_key / reason / comment 可空，仅非空时序列化；
 * - 幂等：同一用户对同一消息多次提交会覆盖上一次反馈记录（唯一键 message_id+user_id+env）。
 */

/** 反馈类型 */
export type MessageFeedbackType = 'like' | 'dislike';

/**
 * 构造 feedback 使用的复合 bot_id。
 *
 * bot_id 在存在多个同名 default Bot 时不唯一，因此需要把 owner_id 拼在一起
 * 构成 `${bot_id}:${owner_id}` 格式，供后端唯一识别 Bot。
 * 当只有 botId 时保持原样回退，兼容未透传 owner_id 的调用方。
 */
function buildFeedbackBotId(
  botId: string | null | undefined,
  ownerId: string | null | undefined,
): string {
  if (!botId) return '';
  if (!ownerId) return botId;
  return `${botId}:${ownerId}`;
}

/** 提交消息反馈入参 */
export interface SubmitMessageFeedbackParams {
  /** 被评价的消息 ID（URL 路径参数） */
  messageId: string;
  /** 反馈类型 */
  feedbackType: MessageFeedbackType;
  /** 被评价消息的内容（建议含工具调用摘要，见 utils/messageFeedbackContent） */
  messageContent?: string;
  /** 配对的用户问题消息 ID（不可得时传空串回退） */
  userMessageId?: string;
  /** 配对的用户问题消息内容（不可得时传空串回退） */
  userMessageContent?: string;
  /** 消息所属会话 key（可空） */
  sessionKey?: string;
  /** 消息所属 Bot ID（必填，缺失时空串回退） */
  botId?: string;
  /** 消息所属 Bot 的 owner_id（与 botId 组成唯一 `${botId}:${ownerId}`） */
  ownerId?: string;
  /** 反馈原因 / 标签（dislike 场景常用，逗号 join） */
  reason?: string;
  /** 自由文本评论 */
  comment?: string;
}

/** 后端返回的单条反馈记录（snake_case，见 BotMessageFeedbackResponse） */
export interface MessageFeedbackRecord {
  id: number;
  message_id: string;
  message_content: string;
  user_message_id: string;
  user_message_content: string;
  session_key: string | null;
  bot_id: string;
  user_id: string;
  feedback_type: string;
  reason: string | null;
  comment: string | null;
  env: string;
  created_at: string;
  updated_at: string;
}

/** 社区后端统一响应结构（agentclaw.community.core.bot_chat.schemas.ApiResponse） */
export interface MessageFeedbackApiEnvelope<T> {
  success: boolean;
  message: string;
  error_code: number;
  data: T | null;
}

/** 业务失败（HTTP 200 但 success=false，如 feedback_type 非法 / 参数缺失） */
export class MessageFeedbackBusinessError extends Error {
  readonly errorCode: number;
  readonly response: MessageFeedbackApiEnvelope<MessageFeedbackRecord>;

  constructor(response: MessageFeedbackApiEnvelope<MessageFeedbackRecord>) {
    super(response.message || '提交反馈失败');
    this.name = 'MessageFeedbackBusinessError';
    this.errorCode = response.error_code;
    this.response = response;
  }
}

/**
 * 提交消息反馈
 *
 * POST /api/v1/bot-message-feedback/{message_id}
 *
 * 点赞不传 reason / comment（后端 service 层点赞时会主动清空两个字段）。
 */
export async function submitMessageFeedback(
  params: SubmitMessageFeedbackParams,
): Promise<MessageFeedbackRecord> {
  const {
    messageId,
    feedbackType,
    messageContent,
    userMessageId,
    userMessageContent,
    sessionKey,
    botId,
    ownerId,
    reason,
    comment,
  } = params;

  const body: Record<string, unknown> = {
    feedback_type: feedbackType,
    message_content: messageContent ?? '',
    user_message_id: userMessageId ?? '',
    user_message_content: userMessageContent ?? '',
    bot_id: buildFeedbackBotId(botId, ownerId),
  };

  if (sessionKey) body.session_key = sessionKey;
  if (feedbackType === 'dislike' && reason) body.reason = reason;
  if (feedbackType === 'dislike' && comment) body.comment = comment;

  const response = await backendRequest<MessageFeedbackApiEnvelope<MessageFeedbackRecord>>(
    `/api/v1/bot-message-feedback/${encodeURIComponent(messageId)}`,
    {
      method: 'POST',
      data: body,
      operation: 'bot-message-feedback',
      // 与 legacyCron/Yuque 控制器同款：标注请求宿主为旧 AgentClaw 管理后端，
      // dev/部署代理据此前缀族窄路由直连 agentclaw，不走 /api 兜底（TeamClaw Gateway）。
      target: 'legacy-agentclaw',
    },
  );

  if (!response?.success || !response.data) {
    throw new MessageFeedbackBusinessError(response);
  }
  return response.data;
}
