import { requestJson } from './api';
import type { UndercoverGamePanelParams } from './types';

export interface PrivateWord {
  actorId?: string;
  word?: string;
}

export async function fetchPrivateWord(params: UndercoverGamePanelParams, signal: AbortSignal): Promise<PrivateWord> {
  const base = new URL(params.apiBaseUrl ?? '/', window.location.origin);
  if (base.origin !== window.location.origin || base.username || base.password || base.search || base.hash) {
    throw new Error('Private words require a same-origin API.');
  }
  const options: RequestInit = { signal, cache: 'no-store', redirect: 'error' };
  const identity = await requestJson<{ actor_id: string }>(base.href, '/groupcontext/me', options);
  if (typeof identity?.actor_id !== 'string' || !identity.actor_id) throw new Error('Invalid Human identity.');
  const entries = params.privateWordEntries ?? {};
  if (!Object.prototype.hasOwnProperty.call(entries, identity.actor_id)) return {};
  const query = new URLSearchParams({ session_id: params.sessionId, name: entries[identity.actor_id] });
  const entry = await requestJson<{ actor_id: string; content: string }>(base.href, `/groupcontext/session-entry?${query}`, options);
  if (entry?.actor_id !== identity.actor_id || typeof entry.content !== 'string' || !entry.content.trim()) {
    throw new Error('Invalid private word response.');
  }
  return { actorId: identity.actor_id, word: entry.content };
}
