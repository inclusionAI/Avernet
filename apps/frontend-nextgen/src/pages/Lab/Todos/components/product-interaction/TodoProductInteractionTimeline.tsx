import { Badge, Card } from '@/components/ui';
import type {
  TodoProductInteraction,
  TodoProductInteractionTimeline,
  TodoProductInteractionTimelineEvent,
} from '@/domain/todos/models';
import { Bot, CheckCircle2, ChevronDown, ChevronRight, Circle, FileText, User } from 'lucide-react';
import type { ReactNode } from 'react';
import { useEffect, useMemo, useState } from 'react';
import { InteractionMessage } from './InteractionMessage';
import { formatInteractionTime, TODO_ASSISTANT_NAME } from './interactionConversation';
import {
  buildProductInteractionSessionViews,
  TodoProductInteractionSessionView,
} from './productInteractionSessions';

const LABELS = {
  event: {
    todo_started: '开始',
    stage_started: '阶段',
    progress: '进度',
    artifact: '产物',
  } as const,
  empty: '该会话还没有可展示的待办进展。',
};

type ContentEntry =
  | { kind: 'event'; time: string; event: TodoProductInteractionTimelineEvent }
  | { kind: 'interaction'; time: string; interaction: TodoProductInteraction };

function sessionMessages(interactions: TodoProductInteraction[]): number {
  return interactions.reduce(
    (total, interaction) => total + 1 + (interaction.response ? 1 : 0),
    0,
  );
}

function eventTimelineEntry(event: TodoProductInteractionTimelineEvent) {
  return (
//

    <li key={`event-${event.eventId}`} className="flex items-start gap-2">
      <span className="mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-full bg-primary/10 text-primary">
        {event.eventType === 'artifact' ? (
          <FileText className="size-3.5" aria-hidden />
        ) : event.eventType === 'todo_started' || event.eventType === 'stage_started' ? (
          <CheckCircle2 className="size-3.5" aria-hidden />
        ) : (
          <Circle className="size-3" aria-hidden />
        )}
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-xs text-muted-foreground/70">
            {formatInteractionTime(event.occurredAt)}
          </span>
          {event.stageName ? (
            <span className="truncate text-xs font-medium text-foreground/70">
              {event.stageName}
            </span>
          ) : null}
          <Badge className="border border-border bg-muted/40 px-1.5 py-0.5 text-[10px] text-muted-foreground">
            {LABELS.event[event.eventType]}
          </Badge>
        </div>
        <p className="m-0 mt-1 text-sm font-medium text-foreground">{event.title}</p>
        {event.description ? (
          <p className="m-0 mt-1 text-xs leading-5 text-muted-foreground">
            {event.description}
          </p>
        ) : null}
      </div>
    </li>
  );
}

function sessionContent(session: TodoProductInteractionSessionView): ContentEntry[] {
  const entries: ContentEntry[] = [
    ...session.events.map(
      (event): ContentEntry => ({
        kind: 'event',
        time: event.occurredAt,
        event,
      }),
    ),
    ...session.interactions.map(
      (interaction): ContentEntry => ({
        kind: 'interaction',
        time: interaction.createdAt,
        interaction,
      }),
    ),
  ];
  return entries.sort((left, right) => left.time.localeCompare(right.time));
}

interface TodoProductInteractionTimelineViewProps {
  timeline: TodoProductInteractionTimeline;
  interactions: TodoProductInteraction[];
  blockingInteractionId?: string;
  loading: boolean;
  humanName: string;
  onCancel: (interactionId: string) => Promise<boolean> | boolean;
  renderReply?: (interaction?: TodoProductInteraction) => ReactNode;
}

export function TodoProductInteractionTimelineView({
  timeline,
  interactions,
  blockingInteractionId,
  loading,
  humanName,
  onCancel,
  renderReply,
}: TodoProductInteractionTimelineViewProps) {
  const sessions = useMemo(
    () => buildProductInteractionSessionViews(timeline, interactions),
    [timeline, interactions],
  );
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});

  const latestSessionIndex = sessions.length - 1;
  useEffect(() => {
    setCollapsed(
      Object.fromEntries(
        sessions.map((session, index) => [session.sessionId, index !== latestSessionIndex]),
      ),
    );
  }, [latestSessionIndex, sessions]);

  if (!sessions.length) {
    return null;
  }

  return (
    <ol
      className="m-0 list-none space-y-3 p-0"
      aria-label={`${TODO_ASSISTANT_NAME}互动会话`}
    >
      {sessions.map((session, sessionIndex) => {
        const isCollapsed = collapsed[session.sessionId] ?? sessionIndex !== latestSessionIndex;
        const entries = sessionContent(session);
        const firstInteraction = session.interactions[0];
        const latestInteraction = session.interactions.at(-1);
        const speakerIcon =
          session.speaker === 'todo_assistant' ? (
            <Bot className="size-3.5" aria-hidden />
          ) : (
            <User className="size-3.5" aria-hidden />
          );

        return (
          <Card
            key={session.sessionId}
            className="overflow-hidden rounded-xl border-border bg-background shadow-none"
          >
            <button
              type="button"
              className="flex h-auto w-full items-center gap-2 rounded-none px-3 py-2.5 text-left hover:bg-muted/30"
              aria-expanded={!isCollapsed}
              onClick={() =>
                setCollapsed((current) => ({
                  ...current,
                  [session.sessionId]: !isCollapsed,
                }))
              }
            >
              {isCollapsed ? <ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden /> : <ChevronDown className="size-4 shrink-0 text-muted-foreground" aria-hidden />}
              <span
                className={`flex size-7 shrink-0 items-center justify-center rounded-full ${
                  session.speaker === 'todo_assistant'
                    ? 'bg-primary/10 text-primary'
                    : 'bg-muted text-foreground'
                }`}
              >
                {speakerIcon}
              </span>
              <span className="shrink-0 text-sm font-medium text-foreground">
                {session.speaker === 'todo_assistant'
                  ? TODO_ASSISTANT_NAME
                  : session.actorName || humanName}
              </span>
              <span className="truncate text-xs text-muted-foreground">
                {isCollapsed
                  ? session.speaker === 'todo_assistant'
                    ? '初始执行历史'
                    : firstInteraction?.requestMessage || '人工互动'
                  : `${formatInteractionTime(session.startedAt)} 开始`}
              </span>
              <span className="ml-auto shrink-0 text-xs text-muted-foreground">
                {session.events.length + sessionMessages(session.interactions)} 条
              </span>
            </button>
            {!isCollapsed ? (
              <div className="px-3 pb-3">
                <ol className="m-0 list-none space-y-4">
                  {entries.map((entry) => {
                    if (entry.kind === 'event') {
                      return (
                        eventTimelineEntry(entry.event)
                      );
                    }
                    return (
                      <InteractionMessage
                        key={`interaction-${entry.interaction.interactionId}`}
                        interaction={entry.interaction}
                        blocking={
                          entry.interaction.kind === 'human_message' &&
                          entry.interaction.interactionId === blockingInteractionId
                        }
                        loading={loading}
                        humanName={humanName}
                        onCancel={onCancel}
                      />
                    );
                  })}
                </ol>
                {!entries.length ? (
                  <p className="m-0 text-sm text-muted-foreground">{LABELS.empty}</p>
                ) : null}
                {timeline.errorCode && session.speaker === 'todo_assistant' ? (
                  <p className="m-0 mt-3 text-xs text-warning">
                    部分运行历史暂不可用，已展示待办本地事实。
                  </p>
                ) : null}
                {sessionIndex === latestSessionIndex && renderReply
                  ? renderReply(latestInteraction)
                  : null}
              </div>
            ) : null}
          </Card>
        );
      })}
    </ol>
  );
}
