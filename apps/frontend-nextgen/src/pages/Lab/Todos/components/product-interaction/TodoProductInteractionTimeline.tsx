import { Button, Card } from '@/components/ui';
import type {
  TodoProductInteraction,
  TodoProductInteractionTimeline,
  TodoProductInteractionTimelineEvent,
} from '@/domain/todos/models';
import { Bot, ChevronDown, ChevronRight, User } from 'lucide-react';
import type { ReactNode } from 'react';
import { useEffect, useMemo, useState } from 'react';
import { InteractionMessage } from './InteractionMessage';
import { formatInteractionTime, TODO_ASSISTANT_NAME } from './interactionConversation';
import {
  buildProductInteractionSessionViews,
  TodoProductInteractionSessionView,
} from './productInteractionSessions';

const LABELS = {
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

function eventMessage(event: TodoProductInteractionTimelineEvent): string {
  const title = event.title.trim();
  const stageName = event.stageName?.trim();

  switch (event.eventType) {
    case 'todo_started': {
      const todoTitle = event.description?.trim();
      if (todoTitle) return `开始处理待办「${todoTitle}」`;
      return title && title !== '待办开始' ? `开始处理待办「${title}」` : '开始处理待办';
    }
    case 'stage_started':
      if (stageName) return `开始${stageName}`;
      return title && title !== '阶段开始' ? `开始${title}` : '开始处理阶段';
    case 'progress':
      return `进度：${title}`;
    case 'artifact':
      return `产出产物「${title}」`;
  }
}

function eventTimelineEntry(event: TodoProductInteractionTimelineEvent) {
  const description =
    event.eventType === 'progress' || event.eventType === 'artifact'
      ? event.description
      : undefined;

  return (
    <li key={`event-${event.eventId}`} className="flex items-start gap-2">
      <span className="mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-full bg-primary/10 text-primary">
        <Bot className="size-3.5" aria-hidden />
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-sm font-medium text-foreground">{TODO_ASSISTANT_NAME}</span>
          <time dateTime={event.occurredAt} className="text-xs text-muted-foreground/70">
            {formatInteractionTime(event.occurredAt)}
          </time>
        </div>
        <p className="m-0 mt-1 text-sm leading-6 text-foreground/85">
          {eventMessage(event)}
        </p>
        {description ? (
          <p className="m-0 mt-1 text-xs leading-5 text-muted-foreground">
            {description}
          </p>
        ) : null}
      </div>
    </li>
  );
}

function sessionContent(session: TodoProductInteractionSessionView): ContentEntry[] {
  const interactionIndex = new Map(
    session.interactions.map((interaction, index) => [interaction.interactionId, index]),
  );
  const interactionTimes = session.interactions.map((interaction) => {
    const timestamp = Date.parse(interaction.createdAt);
    return Number.isNaN(timestamp) ? 0 : timestamp;
  });
  const entries: ContentEntry[] = [
    ...session.events.map((event) => ({
      kind: 'event' as const,
      time: event.occurredAt,
      event,
    })),
    ...session.interactions.map((interaction) => ({
      kind: 'interaction' as const,
      time: interaction.createdAt,
      interaction,
    })),
  ];
  return entries
    .map((entry, index) => {
      const parsedTime = Date.parse(entry.time);
      const timestamp = Number.isNaN(parsedTime) ? 0 : parsedTime;
      if (entry.kind === 'interaction') {
        return {
          entry,
          index,
          group: (interactionIndex.get(entry.interaction.interactionId) ?? 0) * 2,
          timestamp,
        };
      }
      const triggerIndex = entry.event.triggerInteractionId
        ? interactionIndex.get(entry.event.triggerInteractionId)
        : undefined;
      const precedingInteractions = interactionTimes.filter((time) => time <= timestamp).length;
      return {
        entry,
        index,
        group:
          triggerIndex === undefined
            ? precedingInteractions * 2 - 1
            : triggerIndex * 2 + 1,
        timestamp,
      };
    })
    .sort((left, right) =>
      left.group - right.group || left.timestamp - right.timestamp || left.index - right.index,
    )
    .map(({ entry }) => entry);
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
    setCollapsed((current) => {
      let changed = Object.keys(current).length !== sessions.length;
      const next: Record<string, boolean> = {};

      sessions.forEach((session, index) => {
        const hasExistingState = Object.prototype.hasOwnProperty.call(
          current,
          session.sessionId,
        );
        next[session.sessionId] = hasExistingState
          ? current[session.sessionId]
          : index !== latestSessionIndex;
        if (!hasExistingState) changed = true;
      });

      return changed ? next : current;
    });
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
            <Button
              type="button"
              variant="ghost"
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
            </Button>
            {!isCollapsed ? (
              <div className="px-3 pb-3">
                <ol className="m-0 list-none space-y-4">
                  {entries.map((entry) => {
                    if (entry.kind === 'event') {
                      return eventTimelineEntry(entry.event);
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
