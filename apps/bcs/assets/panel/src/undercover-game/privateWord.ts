import { requestJson } from './api';
import type { UndercoverGamePanelParams } from './types';

export interface PrivateWord {
  actorId?: string;
  word?: string;
}

function actorFrom(value: unknown): string | undefined {
  if (!value || typeof value !== 'object') return undefined;
  const record = value as Record<string, unknown>;
  for (const key of ['actor_uuid', 'actor_id']) {
    if (typeof record[key] === 'string' && record[key].trim()) return record[key].trim();
  }
  if (typeof record.user_id === 'string' && record.user_id.trim()) {
    return record.user_id.startsWith('human_') ? record.user_id : `human_${record.user_id}`;
  }
  return undefined;
}

function contentFrom(value: unknown, name: string): string | undefined {
  if (!value || typeof value !== 'object') return undefined;
  const record = value as Record<string, unknown>;
  if (typeof record.content === 'string' && record.content.trim()) return record.content.trim();
  if (!Array.isArray(record.items)) return undefined;
  const item = record.items.find((entry) => entry && typeof entry === 'object'
    && (entry as Record<string, unknown>).name === name);
  const content = item && typeof item === 'object' ? (item as Record<string, unknown>).content : undefined;
  return typeof content === 'string' && content.trim() ? content.trim() : undefined;
}

export async function fetchPrivateWord(params: UndercoverGamePanelParams, signal: AbortSignal): Promise<PrivateWord> {
  const base = new URL(params.apiBaseUrl ?? '/', window.location.origin);
  if (base.origin !== window.location.origin || base.username || base.password || base.search || base.hash) {
    throw new Error('私词只允许从同源接口读取。');
  }
  const options: RequestInit = { signal, cache: 'no-store', redirect: 'error' };
  const candidates = [
    () => requestJson<unknown>(base.href, '/me', options),
    () => requestJson<unknown>(base.href, '/groupcontext/me', options),
    () => requestJson<unknown>(base.origin, '/openapi/v1/collaboration/me', options),
  ];
  let actorId: string | undefined;
  for (const read of candidates) {
    try {
      actorId = actorFrom(await read());
    } catch (error) {
      if (error instanceof Error && error.name === 'AbortError') throw error;
    }
    if (actorId) break;
  }
  if (!actorId) throw new Error('无法确认当前登录的玩家身份。');
  const entries = params.privateWordEntries ?? {};
  const name = entries[actorId];
  if (!name) return { actorId };
  const sessionQuery = new URLSearchParams({ session_id: params.sessionId, name });
  const getQuery = new URLSearchParams({ groupId: params.groupId, sessionId: params.sessionId });
  const reads = [
    async () => {
      const entry = await requestJson<unknown>(base.href, `/groupcontext/session-entry?${sessionQuery}`, options);
      const record = entry && typeof entry === 'object' ? entry as Record<string, unknown> : undefined;
      if (record?.actor_id !== actorId) throw new Error('私词响应与当前玩家不一致。');
      return record?.content;
    },
    async () => {
      const body = JSON.stringify({ name });
      const entry = await requestJson<unknown>(base.href, `/groupcontext/get?${getQuery}`, {
        ...options, method: 'POST', headers: { 'content-type': 'application/json' }, body,
      });
      return contentFrom(entry, name);
    },
  ];
  for (const read of reads) {
    try {
      const content = await read();
      if (typeof content === 'string' && content.trim()) return { actorId, word: content.trim() };
    } catch (error) {
      if (error instanceof Error && error.name === 'AbortError') throw error;
    }
  }
  throw new Error('无法读取你的私有词。请确认当前登录的是本局玩家，或刷新重试。');
}
