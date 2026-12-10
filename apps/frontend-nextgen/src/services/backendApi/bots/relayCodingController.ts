import { backendRequest } from '../httpClient';
import {
  buildPrivateSessionHttpRequest,
  encodeToUrlSafeBase64,
} from '../privateChat/privateSessionController';
import type { PrivateChatSessionConnection } from '../privateChat/privateChatController';
import {
  getBotConnection,
  type BotConnectionDto,
  type BotModelDto,
  type BotRequestParams,
  type BotSessionDto,
} from './privateBotSessionController';

/** A relay data-plane endpoint: the device routing target plus its proxypass credential. */
export interface RelayConnection {
  target: string;
  token: string;
}

const ENGINE_WS_PREFIX = '/openapi/v1/bots/messages/ws/';
const PROXYPASS_PREFIX = '/proxypass/';

type RelayModelDto = BotModelDto & { id?: string };

interface RelayModelsResponse {
  success?: boolean;
  data?: { models?: RelayModelDto[]; total?: number } | null;
  message?: string;
  error?: string;
}

interface RelaySessionResponse {
  success?: boolean;
  data?: BotSessionDto | null;
  message?: string;
  error?: string;
}

/**
 * The connection endpoint publishes complete gateway URLs, not their parts.
 * Coding-bot adapters live on relay behind the same proxypass the URL already
 * names, so recover `target` + token from the chat socket instead of asking the
 * management API to re-expose them. Returns null for direct/local sockets that
 * do not cross the proxypass, letting callers keep the management API fallback.
 */
export function deriveRelayConnection(connection: BotConnectionDto | null | undefined): RelayConnection | null {
  const chat = connection?.sockets?.find((socket) => socket.kind === 'chat');
  if (!chat?.url) return null;

  let url: URL;
  try {
    url = new URL(chat.url, 'http://localhost');
  } catch {
    return null;
  }
  const routeQuery = url.searchParams;
  const prefix = url.pathname.startsWith(ENGINE_WS_PREFIX)
    ? ENGINE_WS_PREFIX
    : url.pathname.startsWith(PROXYPASS_PREFIX)
      ? PROXYPASS_PREFIX
      : '';
  if (!prefix) return null;

  // Keep the path segment exactly as published: the gateway already encoded
  // the routing target once, and re-encoding or decoding it would change the
  // credential's signed target. Reuse the wire form verbatim.
  const segment = url.pathname.slice(prefix.length).split('/')[0];
  if (!segment) return null;
  return { target: segment, token: routeQuery.get('x-proxypass-token') ?? '' };
}

function asPrivateConnection(relay: RelayConnection): PrivateChatSessionConnection {
  return { type: 'remote', target: relay.target, token: relay.token, engine_type: '' };
}

/** Resolve the relay data-plane endpoint for a bot through the existing connection handoff. */
export async function getRelayConnection(
  botId: string,
  params: BotRequestParams,
): Promise<RelayConnection | null> {
  const response = await getBotConnection(botId, params, { suppressErrorNotification: true });
  return deriveRelayConnection(response.data);
}

/** GET {proxypass}/api/models — relay owns the catalog; the management API only re-projects it. */
export async function listRelayModels(relay: RelayConnection): Promise<{ items: BotModelDto[]; total: number }> {
  const request = buildPrivateSessionHttpRequest('/api/models', asPrivateConnection(relay));
  const response = await backendRequest<RelayModelsResponse>(request.url, {
    method: 'GET',
    headers: request.headers,
    retryOnTransient: true,
    suppressErrorNotification: true,
  });
  if (!response?.success) {
    throw new Error(response?.message || response?.error || '获取模型列表失败');
  }
  const items = (Array.isArray(response.data?.models) ? response.data.models : []).map((item) => ({
    ...item,
    model_id: item.model_id || item.id || '',
  }));
  return { items, total: response.data?.total ?? items.length };
}

/**
 * Best-effort catalog read for call sites that only have a bot id: returns
 * null when no relay endpoint is derivable or the relay call fails, so the
 * caller can keep the management projection as a compatibility fallback.
 */
export async function readRelayBotModels(
  botId: string,
  params: BotRequestParams,
): Promise<BotModelDto[] | null> {
  try {
    const relay = await getRelayConnection(botId, params);
    if (!relay) return null;
    return (await listRelayModels(relay)).items;
  } catch {
    return null;
  }
}

/** POST {proxypass}/api/sessions/{base64url(sessionKey)}/update — query params, not a body. */
export async function updateRelaySessionModel(
  relay: RelayConnection,
  sessionKey: string,
  model: string,
  runtime?: string,
): Promise<BotSessionDto> {
  const encoded = encodeToUrlSafeBase64(sessionKey);
  const request = buildPrivateSessionHttpRequest(`/api/sessions/${encoded}/update`, asPrivateConnection(relay));
  const response = await backendRequest<RelaySessionResponse>(request.url, {
    method: 'POST',
    headers: request.headers,
    params: { model, ...(runtime ? { runtime } : {}) },
    suppressErrorNotification: true,
  });
  if (!response?.success || !response.data) {
    throw new Error(response?.message || response?.error || '更新会话模型失败');
  }
  // Relay's engine projection uses `id`; the management DTO uses `session_id`.
  const raw = response.data as BotSessionDto & { id?: string; gmt_created?: string };
  return {
    ...raw,
    session_id: raw.session_id || raw.id || sessionKey,
    gmt_create: raw.gmt_create ?? raw.gmt_created ?? '',
  };
}
