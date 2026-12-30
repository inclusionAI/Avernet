/**
 * Tab-scoped sessionStorage persistence for active OpenClaw chat runs.
 *
 * Keeps the server-issued resume ticket and run metadata across Bot/session
 * switches within the same browser tab while isolating entries by Bot, runtime
 * stage, instance, subject scope and session key.
 */

export interface BotChatResumeScope {
  botId: string;
  ownerId?: string;
  stage?: string;
  deviceUuid?: string;
  subject?: string;
  sessionKey: string;
}

export interface PersistedBotChatRun {
  runId: string;
  resumeTicket: string;
  startedAt?: number;
  updatedAt: number;
}

const STORAGE_PREFIX = 'openclaw-chat-run-resume:v1';
const MAX_STORED_ENTRY_LENGTH = 2048;
const MAX_PERSISTED_AGE_MS = 6 * 60 * 60 * 1000;

function getStorage(): Storage | undefined {
  try {
    return typeof sessionStorage !== 'undefined' ? sessionStorage : undefined;
  } catch {
    return undefined;
  }
}

export function buildBotChatResumeStorageKey(scope: BotChatResumeScope): string {
  return [
    STORAGE_PREFIX,
    encodeURIComponent(scope.botId),
    encodeURIComponent(scope.ownerId ?? ''),
    encodeURIComponent(scope.stage ?? ''),
    encodeURIComponent(scope.deviceUuid ?? ''),
    encodeURIComponent(scope.subject ?? ''),
    encodeURIComponent(scope.sessionKey),
  ].join(':');
}

export function readPersistedBotChatRun(
  scope: BotChatResumeScope,
  now = Date.now(),
): PersistedBotChatRun | undefined {
  if (!scope.botId.trim() || !scope.sessionKey.trim()) return undefined;
  const storage = getStorage();
  if (!storage) return undefined;
  const key = buildBotChatResumeStorageKey(scope);
  try {
    const raw = storage.getItem(key);
    if (!raw || raw.length > MAX_STORED_ENTRY_LENGTH) {
      if (raw) storage.removeItem(key);
      return undefined;
    }
    let parsed: unknown;
    try {
      parsed = JSON.parse(raw);
    } catch {
      storage.removeItem(key);
      return undefined;
    }
    if (!parsed || typeof parsed !== 'object') {
      storage.removeItem(key);
      return undefined;
    }
    const entry = parsed as Partial<PersistedBotChatRun>;
    if (
      typeof entry.runId !== 'string' ||
      !entry.runId.trim() ||
      typeof entry.resumeTicket !== 'string' ||
      !entry.resumeTicket.trim() ||
      typeof entry.updatedAt !== 'number' ||
      !Number.isFinite(entry.updatedAt)
    ) {
      storage.removeItem(key);
      return undefined;
    }
    if (now - entry.updatedAt > MAX_PERSISTED_AGE_MS || entry.updatedAt - now > MAX_PERSISTED_AGE_MS) {
      storage.removeItem(key);
      return undefined;
    }
    const startedAt =
      typeof entry.startedAt === 'number' && Number.isFinite(entry.startedAt) && entry.startedAt >= 0
        ? entry.startedAt
        : undefined;
    return {
      runId: entry.runId,
      resumeTicket: entry.resumeTicket,
      ...(startedAt !== undefined ? { startedAt } : {}),
      updatedAt: entry.updatedAt,
    };
  } catch {
    return undefined;
  }
}

export function savePersistedBotChatRun(
  scope: BotChatResumeScope,
  run: PersistedBotChatRun,
): void {
  if (!scope.botId.trim() || !scope.sessionKey.trim()) return;
  if (!run.runId.trim() || !run.resumeTicket.trim()) return;
  const storage = getStorage();
  if (!storage) return;
  try {
    const payload: PersistedBotChatRun = {
      runId: run.runId,
      resumeTicket: run.resumeTicket,
      ...(typeof run.startedAt === 'number' && Number.isFinite(run.startedAt) && run.startedAt >= 0
        ? { startedAt: run.startedAt }
        : {}),
      updatedAt: Number.isFinite(run.updatedAt) ? run.updatedAt : Date.now(),
    };
    storage.setItem(buildBotChatResumeStorageKey(scope), JSON.stringify(payload));
  } catch {
    // Storage may be unavailable or full; in-memory recovery still works.
  }
}

export function clearPersistedBotChatRun(
  scope: BotChatResumeScope,
  expectedRunId?: string,
  now = Date.now(),
): void {
  if (!scope.botId.trim() || !scope.sessionKey.trim()) return;
  const storage = getStorage();
  if (!storage) return;
  const key = buildBotChatResumeStorageKey(scope);
  try {
    if (expectedRunId) {
      const existing = readPersistedBotChatRun(scope, now);
      if (existing && existing.runId !== expectedRunId) return;
    }
    storage.removeItem(key);
  } catch {
    // Ignore restricted storage environments.
  }
}
