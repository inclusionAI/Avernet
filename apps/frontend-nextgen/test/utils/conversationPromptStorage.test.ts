/** @jest-environment jsdom */
import {
  clearPersistedConversationPrompt,
  persistConversationPrompt,
  readPersistedConversationPrompt,
} from '@/utils/conversationPromptStorage';

beforeEach(() => {
  window.sessionStorage.clear();
});

afterEach(() => {
  jest.restoreAllMocks();
});

describe('conversationPromptStorage', () => {
  it('persists and reads a one-shot prompt', () => {
    persistConversationPrompt('你好\n请分析: #bug');
    expect(readPersistedConversationPrompt()).toBe('你好\n请分析: #bug');
    clearPersistedConversationPrompt();
    expect(readPersistedConversationPrompt()).toBeNull();
  });

  it('drops an expired prompt instead of applying it to a later session', () => {
    persistConversationPrompt('过期 prompt');
    jest.spyOn(Date, 'now').mockReturnValue(Date.now() + 11 * 60 * 1000);
    expect(readPersistedConversationPrompt()).toBeNull();
    expect(window.sessionStorage.getItem('teamclaw:conversation-prompt')).toBeNull();
  });

  it('ignores malformed storage values', () => {
    window.sessionStorage.setItem('teamclaw:conversation-prompt', 'not-json');
    expect(readPersistedConversationPrompt()).toBeNull();
  });
});
