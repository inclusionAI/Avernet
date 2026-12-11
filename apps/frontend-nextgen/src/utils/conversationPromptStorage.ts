// 会话入口 prompt 的一次性暂存:登录是当前标签页硬跳转(oauth)或弹窗重登(ace)时,
// React state 可能随页面卸载丢失;sessionStorage 在同一标签页内跨导航保留,且不落盘。
// 消费后立即清除;所有访问都做异常兜底(隐私模式/禁用存储时静默降级)。

const CONVERSATION_PROMPT_STORAGE_KEY = 'teamclaw:conversation-prompt';
/** 登录往返/刷新窗口足够;超时视为用户已放弃该链接,避免在后续会话里意外回填。 */
const CONVERSATION_PROMPT_TTL_MS = 10 * 60 * 1000;

function promptStorage(): Storage | null {
  try {
    if (typeof window === 'undefined') return null;
    return window.sessionStorage ?? null;
  } catch {
    return null;
  }
}

export function persistConversationPrompt(prompt: string): void {
  try {
    promptStorage()?.setItem(
      CONVERSATION_PROMPT_STORAGE_KEY,
      JSON.stringify({ prompt, savedAt: Date.now() }),
    );
  } catch {
    // 存储不可用时只依赖 URL/内存态;不阻断会话页。
  }
}

export function clearPersistedConversationPrompt(): void {
  try {
    promptStorage()?.removeItem(CONVERSATION_PROMPT_STORAGE_KEY);
  } catch {
    // 同 persist:清理失败不影响页面。
  }
}

export function readPersistedConversationPrompt(): string | null {
  try {
    const raw = promptStorage()?.getItem(CONVERSATION_PROMPT_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as { prompt?: unknown; savedAt?: unknown };
    if (typeof parsed?.prompt !== 'string' || parsed.prompt.trim() === '') return null;
    if (typeof parsed.savedAt !== 'number' || Date.now() - parsed.savedAt > CONVERSATION_PROMPT_TTL_MS) {
      clearPersistedConversationPrompt();
      return null;
    }
    return parsed.prompt;
  } catch {
    return null;
  }
}
