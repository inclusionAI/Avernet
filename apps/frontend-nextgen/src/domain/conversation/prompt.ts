// 会话入口 URL 的 prompt 参数契约(外部链接直达会话并预填输入框)。
// 纯函数,不依赖 React/Router;URLSearchParams 负责 percent-decoding。
//
// 约定:链接在既有会话深链上追加 `prompt=<encodeURIComponent(text)>`,例如
//   /workspace/chat?section=managed&bot=<bot>&origin=mine&prompt=%E4%BD%A0%E5%A5%BD
// 页面只把内容预填进输入框,不自动发送;空值/纯空白视同未提供。

export const CONVERSATION_PROMPT_PARAM = 'prompt';

/** URL 参数长度上限;超出时截断并追加省略号,避免超长链接撑爆输入框。 */
export const CONVERSATION_PROMPT_MAX_LENGTH = 2000;

/**
 * 读取并规范化会话入口 URL 中的 prompt 参数。
 *
 * - 缺失、空串或纯空白 → null(与无参数 URL 行为一致);
 * - 超过上限 → 截断到上限并追加 `…`;
 * - 其余原样返回(保留换行/符号,不做 HTML 处理;输入框按文本渲染)。
 */
export function readConversationPrompt(input: URLSearchParams | string): string | null {
  const params = typeof input === 'string' ? new URLSearchParams(input) : input;
  const raw = params.get(CONVERSATION_PROMPT_PARAM);
  if (raw === null || raw.trim() === '') return null;
  // 按 Unicode code point 截断,避免把 emoji 等代理对切成孤立字符。
  const chars = Array.from(raw);
  if (chars.length <= CONVERSATION_PROMPT_MAX_LENGTH) return raw;
  return `${chars.slice(0, CONVERSATION_PROMPT_MAX_LENGTH).join('')}…`;
}
