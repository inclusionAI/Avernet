import {
  CONVERSATION_PROMPT_MAX_LENGTH,
  readConversationPrompt,
} from '@/domain/conversation/prompt';

describe('readConversationPrompt', () => {
  it('decodes a percent-encoded prompt from the URL search', () => {
    const search = `?prompt=${encodeURIComponent('你好，请帮我分析这段代码')}`;
    expect(readConversationPrompt(search)).toBe('你好，请帮我分析这段代码');
  });

  it('preserves newlines, symbols and markup as plain text', () => {
    const raw = '你好\n请分析: #bug & <script>alert(1)</script>';
    expect(readConversationPrompt(new URLSearchParams({ prompt: raw }))).toBe(raw);
  });

  it.each(['', '?foo=bar', '?prompt=', '?prompt=%20%20'])(
    'returns null when no usable prompt is present: %s',
    (search) => {
      expect(readConversationPrompt(search)).toBeNull();
    },
  );

  it('reads prompt even when unrelated parameters are present', () => {
    expect(readConversationPrompt('?foo=bar&prompt=%E6%B5%8B%E8%AF%95&baz=123')).toBe('测试');
  });

  it('truncates an overlong prompt and appends an ellipsis', () => {
    const long = 'a'.repeat(CONVERSATION_PROMPT_MAX_LENGTH + 10);
    const result = readConversationPrompt(`?prompt=${long}`);
    expect(result).toBe(`${'a'.repeat(CONVERSATION_PROMPT_MAX_LENGTH)}…`);
    expect(result).toHaveLength(CONVERSATION_PROMPT_MAX_LENGTH + 1);
  });

  it('does not split surrogate pairs when truncating', () => {
    const emoji = '😀';
    const long = emoji.repeat(CONVERSATION_PROMPT_MAX_LENGTH + 1);
    const result = readConversationPrompt(new URLSearchParams({ prompt: long }));
    expect(result).toBe(`${emoji.repeat(CONVERSATION_PROMPT_MAX_LENGTH)}…`);
    expect(result).not.toContain('\uFFFD');
  });
});
