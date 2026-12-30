/** @jest-environment jsdom */
import {
  buildBotChatResumeStorageKey,
  clearPersistedBotChatRun,
  readPersistedBotChatRun,
  savePersistedBotChatRun,
  type BotChatResumeScope,
} from '@/services/workspace/botChatRunResumeStorage';
import { beforeEach, describe, expect, it, jest } from '@jest/globals';

const baseScope: BotChatResumeScope = {
  botId: 'bot-a',
  ownerId: 'owner-1',
  stage: 'online',
  deviceUuid: 'dev-1',
  subject: 'user-1',
  sessionKey: 'agent:main:main',
};

describe('botChatRunResumeStorage', () => {
  beforeEach(() => {
    sessionStorage.clear();
    jest.restoreAllMocks();
  });

  it('persists and reads run metadata by isolated scope', () => {
    savePersistedBotChatRun(baseScope, {
      runId: 'run-1',
      resumeTicket: 'ticket-abc',
      startedAt: 1_700_000_000_000,
      updatedAt: 1_700_000_001_000,
    });

    expect(readPersistedBotChatRun(baseScope, 1_700_000_005_000)).toEqual({
      runId: 'run-1',
      resumeTicket: 'ticket-abc',
      startedAt: 1_700_000_000_000,
      updatedAt: 1_700_000_001_000,
    });
  });

  it('isolates entries across botId, ownerId, stage, deviceUuid, subject and sessionKey', () => {
    savePersistedBotChatRun(baseScope, {
      runId: 'run-a',
      resumeTicket: 'ticket-a',
      updatedAt: 1_000,
    });

    const variants: BotChatResumeScope[] = [
      { ...baseScope, botId: 'bot-b' },
      { ...baseScope, ownerId: 'owner-2' },
      { ...baseScope, stage: 'draft' },
      { ...baseScope, deviceUuid: 'dev-2' },
      { ...baseScope, subject: 'operator' },
      { ...baseScope, sessionKey: 'agent:main:other' },
    ];

    for (const variant of variants) {
      expect(buildBotChatResumeStorageKey(variant)).not.toBe(buildBotChatResumeStorageKey(baseScope));
      expect(readPersistedBotChatRun(variant, 2_000)).toBeUndefined();
    }
  });

  it('clears only when expectedRunId matches, preserving newer runs', () => {
    savePersistedBotChatRun(baseScope, {
      runId: 'run-new',
      resumeTicket: 'ticket-new',
      updatedAt: 5_000,
    });

    clearPersistedBotChatRun(baseScope, 'run-old', 6_000);
    expect(readPersistedBotChatRun(baseScope, 6_000)?.runId).toBe('run-new');

    clearPersistedBotChatRun(baseScope, 'run-new', 6_000);
    expect(readPersistedBotChatRun(baseScope, 6_000)).toBeUndefined();
  });

  it('evicts expired or malformed records', () => {
    const key = buildBotChatResumeStorageKey(baseScope);
    sessionStorage.setItem(key, '{bad-json');
    expect(readPersistedBotChatRun(baseScope, 10_000)).toBeUndefined();
    expect(sessionStorage.getItem(key)).toBeNull();

    savePersistedBotChatRun(baseScope, {
      runId: 'run-stale',
      resumeTicket: 'ticket-stale',
      updatedAt: 1_000,
    });
    expect(readPersistedBotChatRun(baseScope, 1_000 + 7 * 60 * 60 * 1000)).toBeUndefined();
    expect(sessionStorage.getItem(key)).toBeNull();
  });

  it('degrades gracefully when sessionStorage throws', () => {
    jest.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('QuotaExceeded');
    });
    jest.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('SecurityError');
    });
    expect(() =>
      savePersistedBotChatRun(baseScope, { runId: 'r1', resumeTicket: 't1', updatedAt: 1 }),
    ).not.toThrow();
    expect(readPersistedBotChatRun(baseScope, 2)).toBeUndefined();
  });
});
