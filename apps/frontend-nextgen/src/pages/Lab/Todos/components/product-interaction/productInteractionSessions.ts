import type {
  TodoProductInteraction,
  TodoProductInteractionSession,
  TodoProductInteractionTimeline,
  TodoProductInteractionTimelineEvent,
} from '@/domain/todos/models';
import { buildInteractionConversations, TODO_ASSISTANT_NAME } from './interactionConversation';

export interface TodoProductInteractionSessionView {
  sessionId: string;
  speaker: 'todo_assistant' | 'human';
  startedAt: string;
  actorName?: string;
  interactions: TodoProductInteraction[];
  events: TodoProductInteractionTimelineEvent[];
}

const FALLBACK_ASSISTANT_SESSION_ID = 'timeline_todo_assistant';

function userVisibleInteractions(
  interactions: TodoProductInteraction[],
): TodoProductInteraction[] {
  return interactions.filter((interaction) => interaction.kind !== 'gate_failure');
}

function fallbackSessions(
  timeline: TodoProductInteractionTimeline,
  interactions: TodoProductInteraction[],
): TodoProductInteractionSession[] {
  const visibleInteractionIds = new Set(
    interactions.map((interaction) => interaction.interactionId),
  );
  const eventIdsByInteractionId = new Map<string, string[]>();
  const assistantEventIds: string[] = [];

  timeline.events.forEach((event) => {
    const triggerInteractionId = event.triggerInteractionId;
    if (!triggerInteractionId || !visibleInteractionIds.has(triggerInteractionId)) {
      assistantEventIds.push(event.eventId);
      return;
    }
    const eventIds = eventIdsByInteractionId.get(triggerInteractionId);
    if (eventIds) eventIds.push(event.eventId);
    else eventIdsByInteractionId.set(triggerInteractionId, [event.eventId]);
  });

  const assistantSession: TodoProductInteractionSession = {
    sessionId: FALLBACK_ASSISTANT_SESSION_ID,
    speaker: 'todo_assistant',
    startedAt: timeline.events[0]?.occurredAt ?? interactions[0]?.createdAt ?? '',
    actorId: undefined,
    actorName: TODO_ASSISTANT_NAME,
    interactionIds: [],
    eventIds: assistantEventIds,
  };
  const humanSessions = buildInteractionConversations(interactions).map(
    (conversation): TodoProductInteractionSession => {
      const first = conversation.interactions[0];
      return {
        sessionId: `timeline_session_${first.interactionId}`,
        speaker: 'human',
        startedAt: first.createdAt,
        actorId: first.actorId,
        actorName: first.actorName,
        interactionIds: conversation.interactions.map(
          (interaction) => interaction.interactionId,
        ),
        eventIds: conversation.interactions.flatMap(
          (interaction) => eventIdsByInteractionId.get(interaction.interactionId) ?? [],
        ),
      };
    },
  );

  return [assistantSession, ...humanSessions];
}

function withLocalInteractions(
  sessions: TodoProductInteractionSession[],
  interactions: TodoProductInteraction[],
): TodoProductInteractionSession[] {
  if (!interactions.length) {
    return sessions;
  }
  const resolved = sessions.map((session) => ({ ...session }));
  const conversations = buildInteractionConversations(interactions);
  const positioned = new Set(
    resolved.flatMap((session) => session.interactionIds),
  );

  conversations.forEach((conversation) => {
    const conversationIds = new Set(
      conversation.interactions.map((interaction) => interaction.interactionId),
    );
    const existing = resolved.find(
      (session) =>
        session.speaker === 'human' &&
        session.interactionIds.some((interactionId) =>
          conversationIds.has(interactionId),
        ),
    );
    if (existing) {
      conversation.interactions.forEach((interaction) => {
        if (!positioned.has(interaction.interactionId)) {
          existing.interactionIds.push(interaction.interactionId);
          positioned.add(interaction.interactionId);
        }
      });
      return;
    }
    const first = conversation.interactions[0];
    const newSession: TodoProductInteractionSession = {
      sessionId: `timeline_session_${first.interactionId}`,
      speaker: 'human',
      startedAt: first.createdAt,
      actorId: first.actorId,
      actorName: first.actorName,
      interactionIds: conversation.interactions.map(
        (interaction) => interaction.interactionId,
      ),
      eventIds: [],
    };
    conversation.interactions.forEach((interaction) =>
      positioned.add(interaction.interactionId),
    );
    resolved.push(newSession);
  });
  return resolved;
}

export function buildProductInteractionSessionViews(
  timeline: TodoProductInteractionTimeline,
  interactions: TodoProductInteraction[],
): TodoProductInteractionSessionView[] {
  const visibleInteractions = userVisibleInteractions(interactions);
  const nativeSessions = timeline.sessions.length
    ? timeline.sessions
    : fallbackSessions(timeline, visibleInteractions);
  const sessions = withLocalInteractions(nativeSessions, visibleInteractions);
  const eventById = new Map(timeline.events.map((event) => [event.eventId, event]));
  const interactionById = new Map(
    visibleInteractions.map((interaction) => [interaction.interactionId, interaction]),
  );

  return sessions.map((session) => ({
    sessionId: session.sessionId,
    speaker: session.speaker,
    startedAt: session.startedAt,
    actorName:
      session.speaker === 'todo_assistant' ? TODO_ASSISTANT_NAME : session.actorName,
    interactions: session.interactionIds
      .map((interactionId) => interactionById.get(interactionId))
      .filter((interaction): interaction is TodoProductInteraction =>
        Boolean(interaction),
      ),
    events: session.eventIds
      .map((eventId) => eventById.get(eventId))
      .filter((event): event is TodoProductInteractionTimelineEvent =>
        Boolean(event),
      ),
  }));
}
