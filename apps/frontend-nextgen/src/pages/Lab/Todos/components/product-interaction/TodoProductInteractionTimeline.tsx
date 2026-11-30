import { Badge, Button, Card } from '@/components/ui';
import type {
  TodoProductInteractionTimeline,
  TodoProductInteractionTimelineEvent,
} from '@/domain/todos/models';
import { Bot, CheckCircle2, ChevronDown, ChevronRight, Circle, FileText } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';
import { formatInteractionTime, TODO_ASSISTANT_NAME } from './interactionConversation';

interface TimelineGroup {
  groupId: string;
  name: string;
  events: TodoProductInteractionTimelineEvent[];
}

const EVENT_LABELS: Record<TodoProductInteractionTimelineEvent['eventType'], string> = {
  todo_started: '开始',
  stage_started: '阶段',
  progress: '进度',
  artifact: '产物',
};

function groupEvents(events: TodoProductInteractionTimelineEvent[]): TimelineGroup[] {
  const groups = new Map<string, TimelineGroup>();
  events.forEach((event) => {
    const groupId = event.stageCode ?? '__todo__';
    const current = groups.get(groupId);
    if (current) {
      current.events.push(event);
      return;
    }
    groups.set(groupId, {
      groupId,
      name: event.stageName || '待办',
      events: [event],
    });
  });
  return [...groups.values()];
}

export function TodoProductInteractionTimelineView({
  todoId,
  timeline,
}: {
  todoId: string;
  timeline: TodoProductInteractionTimeline;
}) {
  const groups = useMemo(
    () => groupEvents(timeline.events),
    [timeline.events],
  );
  const latestStageGroupId =
    [...groups].reverse().find((group) => group.groupId !== '__todo__')?.groupId ?? '__todo__';
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});

  useEffect(() => {
    setCollapsed(Object.fromEntries(groups.map((group) => [
      group.groupId,
      group.groupId !== latestStageGroupId,
    ])));
  }, [groups, latestStageGroupId, todoId]);

  if (!timeline.events.length) {
    return (
      <section
        role="region"
        aria-label={`${TODO_ASSISTANT_NAME}历史`}
        className="overflow-hidden rounded-xl border-border bg-card shadow-none"
      >
        <div className="flex items-center gap-2 border-b border-divider px-3 py-2.5">
          <span className="flex size-7 shrink-0 items-center justify-center rounded-full bg-primary/10 text-primary">
            <Bot className="size-3.5" aria-hidden />
          </span>
          <span className="text-sm font-medium text-foreground">{TODO_ASSISTANT_NAME}</span>
        </div>
        <div className="flex flex-col gap-2 p-3">
          <p className="m-0 text-sm text-muted-foreground">待办助手还没有可展示的历史。</p>
          {timeline.errorCode ? (
            <p className="m-0 text-xs text-warning">部分运行历史暂不可用，已展示待办本地事实。</p>
          ) : null}
        </div>
      </section>
    );
  }

  return (
    <section
      role="region"
      aria-label={`${TODO_ASSISTANT_NAME}历史`}
      className="overflow-hidden rounded-xl border-border bg-card shadow-none"
    >
      <div className="flex items-center gap-2 border-b border-divider px-3 py-2.5">
        <span className="flex size-7 shrink-0 items-center justify-center rounded-full bg-primary/10 text-primary">
          <Bot className="size-3.5" aria-hidden />
        </span>
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
          <span className="text-sm font-medium text-foreground">{TODO_ASSISTANT_NAME}</span>
          <Badge className="border border-primary/20 bg-primary/10 px-1.5 py-0.5 text-[10px] text-primary">
            历史
          </Badge>
          {timeline.errorCode ? (
            <span className="text-xs text-warning">部分运行历史暂不可用</span>
          ) : null}
        </div>
        <span className="text-xs text-muted-foreground">{timeline.events.length} 条</span>
      </div>

      <div className="space-y-3 p-3">
        {groups.map((group) => {
          const groupCollapsed = collapsed[group.groupId] ?? false;
          return (
            <Card key={group.groupId} className="rounded-xl border-border bg-background shadow-none">
              <Button
                type="button"
                variant="ghost"
                className="h-auto w-full justify-start gap-2 rounded-none px-3 py-2.5 text-left hover:bg-muted/30"
                aria-expanded={!groupCollapsed}
                onClick={() =>
                  setCollapsed((current) => ({
                    ...current,
                    [group.groupId]: !groupCollapsed,
                  }))
                }
              >
                {groupCollapsed ? (
                  <ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                ) : (
                  <ChevronDown className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                )}
                <span className="truncate text-sm font-medium text-foreground">
                  {group.groupId === '__todo__' ? TODO_ASSISTANT_NAME : group.name}
                </span>
                <span className="ml-auto shrink-0 text-xs text-muted-foreground">
                  {group.events.length} 条
                </span>
              </Button>

              {!groupCollapsed ? (
                <ol className="m-0 list-none space-y-3 px-3 pb-3">
                  {group.events.map((event) => (
                    <li key={event.eventId} className="flex items-start gap-2">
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
                          <Badge className="border border-border bg-muted/40 px-1.5 py-0.5 text-[10px] text-muted-foreground">
                            {EVENT_LABELS[event.eventType]}
                          </Badge>
                        </div>
                        <p className="m-0 mt-1 text-sm font-medium text-foreground">
                          {event.title}
                        </p>
                        {event.description ? (
                          <p className="m-0 mt-1 text-xs leading-5 text-muted-foreground">
                            {event.description}
                          </p>
                        ) : null}
                      </div>
                    </li>
                  ))}
                </ol>
              ) : null}
            </Card>
          );
        })}
      </div>
    </section>
  );
}
