import { requestJson } from './api';
import type { UndercoverGamePanelParams, ViewerScope } from './types';

/**
 * Multi-Human games (#2609): whether the viewer is in the Participant view is
 * server-side session membership state, not a panel parameter. The panel reads
 * it from `GET /sessions/{sessionId}` with the caller's own authenticated
 * identity, so a client cannot declare Full view to bypass the Participant-view
 * ballot withholding. Missing or unrecognised state returns `undefined`, which
 * the panel treats as Participant (fail closed).
 */
interface SessionParticipantScope {
  bot_uuid?: string;
  actor_kind?: string;
  message_view_scope?: string;
}

export async function resolveViewerScope(
  params: Pick<UndercoverGamePanelParams, 'sessionId' | 'apiBaseUrl'>,
  actorId: string | undefined,
  signal?: AbortSignal,
  fetchImpl: typeof fetch = fetch,
): Promise<ViewerScope | undefined> {
  if (!actorId) return undefined;
  const body = await requestJson<{ participants?: SessionParticipantScope[] }>(
    params.apiBaseUrl ?? '',
    `/sessions/${encodeURIComponent(params.sessionId)}`,
    { signal },
    fetchImpl,
  );
  const me = (body?.participants ?? []).find(
    (participant) => participant.actor_kind === 'human' && participant.bot_uuid === actorId,
  );
  const scope = me?.message_view_scope;
  return scope === 'full' || scope === 'participant' ? scope : undefined;
}
