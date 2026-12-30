import type { ChatMessage, TextBlock } from '@tc-chat/core';
import { extractMessageContent } from './messageMapperHelpers';

const NO_REPLY = 'NO_REPLY';

/** 与 BCS 的 OpenClaw 历史口径一致，只识别完整控制词或单字段 action。 */
export function isSilentReply(text: string): boolean {
  const value = text.trim();
  if (value.length === NO_REPLY.length && value.toUpperCase() === NO_REPLY) return true;
  if (!value.startsWith('{') || !value.endsWith('}') || !value.includes(NO_REPLY)) return false;
  try {
    const action = JSON.parse(value);
    return Object.keys(action).length === 1 && typeof action.action === 'string' && action.action.trim().toUpperCase() === NO_REPLY;
  } catch {
    return false;
  }
}

/**
 * 只投影到展示层，原消息仍交给 SDK 完成 run、合并流和处理并发回复。
 * 流式快照暂缓显示可能的前缀。终态 NO 是正常回答，除非原始 final 明确给出静默标记。
 */
export function visibleGroupReply(message: ChatMessage): ChatMessage | null {
  if (message.role !== 'assistant' || message.status === 'error' || message.status === 'aborted') return message;
  const text = message.content?.trim();
  if (text && text.length > NO_REPLY.length && !text.startsWith('{')) return message;
  const blocks = message.blocks ?? [];
  const blockText = blocks.filter((block): block is TextBlock => block.type === 'text')
    .map((block) => block.content).join('').trim();
  const payload = message.extra?.payload;
  const streaming = message.status === 'streaming' || message.status === 'pending';
  const hidden = (value: string) => isSilentReply(value) || (
    NO_REPLY.startsWith(value) &&
    (streaming || (payload?.state === 'final' && isSilentReply(extractMessageContent(payload.message?.content))))
  );
  if ((!text && !blockText) || (text && !hidden(text)) || (blockText && !hidden(blockText))) return message;

  // 静默时不单独留下思考气泡。保留同一轮中的工具、图片、卡片和附件。
  const remaining = blocks.filter((block) => block.type !== 'text' && block.type !== 'thinking');
  return remaining.length || message.attachments?.length || message.extra?.attachments?.length
    ? { ...message, content: '', blocks: remaining }
    : null;
}
