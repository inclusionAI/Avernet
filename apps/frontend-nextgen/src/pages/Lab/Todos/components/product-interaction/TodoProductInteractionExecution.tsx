import { Button } from '@/components/ui';
import type { TodoArtifact, TodoProductInteraction, TodoProductInteractionTimelineEvent } from '@/domain/todos/models';
import { Bot, ChevronDown, ChevronRight } from 'lucide-react';
import type { ReactElement, ReactNode } from 'react';
import { TodoArtifactItem } from '../TodoArtifactList';
import { formatInteractionTime, TODO_ASSISTANT_NAME } from './interactionConversation';
import type { TodoProductInteractionSessionView } from './productInteractionSessions';

const RECEIVED_MESSAGE = '已收到当前任务，开始处理。';

export interface TodoStageExecutionBlock {
  id: string;
  rolloutId?: number;
  stageCode?: string;
  stageName: string;
  events: TodoProductInteractionTimelineEvent[];
}

export type TodoSessionContentBlock =
  | { kind: 'stage'; stage: TodoStageExecutionBlock }
  | { kind: 'interaction'; interaction: TodoProductInteraction };

function timestamp(value: string): number {
  const parsed = Date.parse(value);
  return Number.isNaN(parsed) ? 0 : parsed;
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
    case 'automatic_adjustment':
      return event.description?.trim() || title || '根据门禁反馈自动调整执行方案';
    case 'stage_started':
      if (stageName) return `开始${stageName}`;
      return title && title !== '阶段开始' ? `开始${title}` : '开始处理阶段';
    case 'progress':
      return `进度：${title}`;
    case 'artifact':
      return `产出产物「${title}」`;
    case 'clarification_required':
      return `需求确认：${event.clarificationQuestion?.trim() || title}`;
    case 'clarification_result':
      return `确认结果：${event.clarificationConclusion?.trim() || event.clarificationResult?.trim() || title}`;
  }
}

function eventDescription(event: TodoProductInteractionTimelineEvent): string | undefined {
  if (event.eventType === 'progress') return event.description;
  if (event.eventType === 'clarification_required') {
    return (
      [event.clarificationContext?.trim(), event.clarificationRef ? `确认项：${event.clarificationRef}` : undefined]
        .filter(Boolean)
        .join('\n') || undefined
    );
  }
  if (event.eventType === 'clarification_result') {
    return (
      [
        event.clarificationResult ? `结果：${event.clarificationResult}` : undefined,
        event.clarificationParticipants?.length ? `参与人：${event.clarificationParticipants.join('、')}` : undefined,
        event.confirmedAt ? `确认时间：${formatInteractionTime(event.confirmedAt)}` : undefined,
        event.clarificationRef ? `确认项：${event.clarificationRef}` : undefined,
      ]
        .filter(Boolean)
        .join('\n') || undefined
    );
  }
  return undefined;
}

function artifactHref(artifact: TodoArtifact): string | undefined {
  if (artifact.kind === 'url_link') return artifact.content.url;
  if (artifact.kind === 'code') {
    return artifact.content.prLink || artifact.content.codeBaseAddress;
  }
  return undefined;
}

function ArtifactEventMessage({
  event,
  artifact,
  onOpenFile,
}: {
  event: TodoProductInteractionTimelineEvent;
  artifact?: TodoArtifact;
  onOpenFile?: (artifact: Extract<TodoArtifact, { kind: 'file' }>) => void;
}) {
  const message = eventMessage(event);
  if (!artifact) {
    return <p className="m-0 text-sm leading-6 text-foreground/85">{message}</p>;
  }

  if (artifact.kind === 'file' && onOpenFile) {
    return (
      <Button
        variant="ghost"
        aria-label={`打开产物 ${event.title}`}
        className="h-auto justify-start rounded-none p-0 text-left text-sm font-normal leading-6 text-primary hover:bg-transparent hover:text-primary hover:underline"
        onClick={() => onOpenFile(artifact)}
      >
        {message}
      </Button>
    );
  }

  const href = artifactHref(artifact);
  if (href) {
    return (
      <a
        href={href}
        target="_blank"
        rel="noreferrer"
        aria-label={`打开产物 ${event.title}`}
        className="text-sm leading-6 text-primary hover:underline"
      >
        {message}
      </a>
    );
  }

  if (artifact.kind === 'text') {
    return (
      <details className="min-w-0 text-sm text-foreground/85">
        <summary className="cursor-pointer text-primary hover:underline">{message}</summary>
        <p className="m-0 mt-1 whitespace-pre-wrap break-words text-xs leading-5 text-muted-foreground">
          {artifact.content.text}
        </p>
      </details>
    );
  }

  return <p className="m-0 text-sm leading-6 text-foreground/85">{message}</p>;
}

function eventTimelineEntry(
  event: TodoProductInteractionTimelineEvent,
  artifactById: ReadonlyMap<string, TodoArtifact>,
  onOpenFile?: (artifact: Extract<TodoArtifact, { kind: 'file' }>) => void,
) {
  const description = eventDescription(event);
  const artifact = event.artifactId ? artifactById.get(event.artifactId) : undefined;

  return (
    <li key={`event-${event.eventId}`} className="relative pl-4">
      <span className="absolute left-0 top-2 size-1.5 rounded-full bg-primary/60" aria-hidden />
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
        <time dateTime={event.occurredAt} className="text-xs text-muted-foreground/70">
          {formatInteractionTime(event.occurredAt)}
        </time>
        {event.eventType === 'artifact' ? (
          <ArtifactEventMessage event={event} artifact={artifact} onOpenFile={onOpenFile} />
        ) : (
          <p className="m-0 text-sm leading-6 text-foreground/85">{eventMessage(event)}</p>
        )}
      </div>
      {description ? (
        <p className="m-0 mt-1 whitespace-pre-wrap text-xs leading-5 text-muted-foreground">{description}</p>
      ) : null}
    </li>
  );
}

export function assistantIntro(
  session: TodoProductInteractionSessionView,
): TodoProductInteractionTimelineEvent | undefined {
  if (session.speaker !== 'todo_assistant') return undefined;
  return session.events.find(
    (event) => event.eventType === 'todo_started' || event.eventType === 'automatic_adjustment',
  );
}

/**
 * 把一次 session 内的执行轨迹按 stage 分组。产物事件带有 stageCode/stageName，
 * 与执行步骤落在同一分组下，保证「每张 session 卡内按 stage 展示执行轨迹与产物」。
 */
export function buildStageExecutionBlocks(
  session: TodoProductInteractionSessionView,
  introEventId?: string,
): TodoStageExecutionBlock[] {
  const grouped = new Map<string, TodoStageExecutionBlock & { firstOccurredAt: number }>();

  session.events.forEach((event) => {
    if (event.eventId === introEventId) return;
    const stageCode = event.stageCode?.trim();
    const stageName = event.stageName?.trim();
    const stageKey = stageCode ? `code:${stageCode}` : stageName ? `name:${stageName}` : 'unscoped';
    const key = event.rolloutId === undefined ? stageKey : `rollout:${event.rolloutId}:${stageKey}`;
    const existing = grouped.get(key);
    if (existing) {
      existing.events.push(event);
      return;
    }
    const occurredAt = timestamp(event.occurredAt);
    grouped.set(key, {
      id: `${session.sessionId}:stage:${key}`,
      rolloutId: event.rolloutId,
      stageCode,
      stageName: stageName || stageCode || '其他进展',
      events: [event],
      firstOccurredAt: occurredAt,
    });
  });

  return Array.from(grouped.values())
    .sort((left, right) => left.firstOccurredAt - right.firstOccurredAt)
    .map((block) => ({
      id: block.id,
      rolloutId: block.rolloutId,
      stageCode: block.stageCode,
      stageName: block.stageName,
      events: [...block.events].sort((left, right) => timestamp(left.occurredAt) - timestamp(right.occurredAt)),
    }));
}

export function buildSessionContent(
  session: TodoProductInteractionSessionView,
  stages: TodoStageExecutionBlock[],
): TodoSessionContentBlock[] {
  const interactionBlocks = [...session.interactions]
    .sort((left, right) => timestamp(left.createdAt) - timestamp(right.createdAt))
    .map((interaction): TodoSessionContentBlock => ({ kind: 'interaction', interaction }));
  const stageBlocks = [...stages]
    .sort((left, right) => timestamp(left.events[0]?.occurredAt ?? '') - timestamp(right.events[0]?.occurredAt ?? ''))
    .map((stage): TodoSessionContentBlock => ({ kind: 'stage', stage }));

  if (session.speaker === 'human') {
    const stagesByTrigger = new Map<string, TodoSessionContentBlock[]>();
    const unassignedStages: TodoSessionContentBlock[] = [];

    stageBlocks.forEach((block) => {
      if (block.kind !== 'stage') return;
      const triggerInteractionId = block.stage.events.find((event) => event.triggerInteractionId)?.triggerInteractionId;
      if (!triggerInteractionId) {
        unassignedStages.push(block);
        return;
      }
      const triggered = stagesByTrigger.get(triggerInteractionId);
      if (triggered) triggered.push(block);
      else stagesByTrigger.set(triggerInteractionId, [block]);
    });

    // Runtime timestamps can be coarse or arrive out of order. A rollout must
    // still appear after the human interaction that triggered it, while older
    // multi-turn sessions keep each response next to its own execution result.
    return [
      ...interactionBlocks.flatMap((block) =>
        block.kind === 'interaction'
          ? [block, ...(stagesByTrigger.get(block.interaction.interactionId) ?? [])]
          : [block],
      ),
      ...unassignedStages,
    ];
  }

  return [...interactionBlocks, ...stageBlocks].sort((left, right) => {
    const leftAt =
      left.kind === 'interaction'
        ? timestamp(left.interaction.createdAt)
        : timestamp(left.stage.events[0]?.occurredAt ?? '');
    const rightAt =
      right.kind === 'interaction'
        ? timestamp(right.interaction.createdAt)
        : timestamp(right.stage.events[0]?.occurredAt ?? '');
    return leftAt - rightAt;
  });
}

export function AssistantIntroMessage({
  event,
  startedAt,
}: {
  event?: TodoProductInteractionTimelineEvent;
  startedAt: string;
}) {
  const occurredAt = event?.occurredAt || startedAt;

  return (
    <div className="flex items-start gap-2">
      <span className="mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-full bg-primary/10 text-primary">
        <Bot className="size-3.5" aria-hidden />
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-sm font-medium text-foreground">{TODO_ASSISTANT_NAME}</span>
          {occurredAt ? (
            <time dateTime={occurredAt} className="text-xs text-muted-foreground/70">
              {formatInteractionTime(occurredAt)}
            </time>
          ) : null}
        </div>
        <p className="m-0 mt-1 whitespace-pre-wrap text-sm leading-6 text-foreground/85">
          {event ? eventMessage(event) : RECEIVED_MESSAGE}
        </p>
      </div>
    </div>
  );
}

interface FileArtifact {
  artifact: Extract<TodoArtifact, { kind: 'file' }>;
  event: TodoProductInteractionTimelineEvent;
  previewArtifactId: string | null;
  busyAction: string | null;
  onPreview: (artifact: Extract<TodoArtifact, { kind: 'file' }>) => void;
  onDownload: (artifact: Extract<TodoArtifact, { kind: 'file' }>) => void;
}

function fileArtifactTimelineEntry({
  artifact,
  event,
  previewArtifactId,
  busyAction,
  onPreview,
  onDownload,
}: FileArtifact): ReactElement {
  return (
    <li key={`file-artifact-${event.eventId}`} className="relative pl-4">
      <span className="absolute left-0 top-2 size-1.5 rounded-full bg-primary/60" aria-hidden />
      <time dateTime={event.occurredAt} className="mb-1 block text-xs text-muted-foreground/70">
        {formatInteractionTime(event.occurredAt)}
      </time>
      <TodoArtifactItem
        artifact={artifact}
        previewArtifactId={previewArtifactId}
        busyAction={busyAction}
        onPreview={() => onPreview(artifact)}
        onDownload={(fileArtifact) => onDownload(fileArtifact)}
      />
    </li>
  );
}

export function StageExecutionSection({
  stage,
  expanded,
  onToggle,
  artifactById,
  onPreviewFile,
  onDownloadFile,
  previewArtifactId,
  busyAction,
  footer,
}: {
  stage: TodoStageExecutionBlock;
  expanded: boolean;
  onToggle: () => void;
  artifactById: ReadonlyMap<string, TodoArtifact>;
  onPreviewFile: (artifact: Extract<TodoArtifact, { kind: 'file' }>) => void;
  onDownloadFile: (artifact: Extract<TodoArtifact, { kind: 'file' }>) => void;
  previewArtifactId: string | null;
  busyAction: string | null;
  footer?: ReactNode;
}) {
  return (
    <section
      className="overflow-hidden rounded-lg border border-border bg-muted/20"
      aria-label={`${stage.stageName} 阶段执行情况`}
    >
      <Button
        type="button"
        variant="ghost"
        className="flex h-auto w-full items-center gap-2 rounded-none px-3 py-2 text-left hover:bg-muted/30"
        aria-expanded={expanded}
        aria-label={`${stage.stageName}阶段执行详情`}
        onClick={onToggle}
      >
        {expanded ? (
          <ChevronDown className="size-4 shrink-0 text-muted-foreground" aria-hidden />
        ) : (
          <ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden />
        )}
        <span className="text-sm font-medium text-foreground">{stage.stageName}</span>
        <span className="text-xs text-muted-foreground">执行轨迹与产物</span>
        <span className="ml-auto text-xs text-muted-foreground">{stage.events.length} 条</span>
      </Button>
      {expanded ? (
        <>
          {stage.events.length ? (
            <ol className="m-0 list-none space-y-3 border-t border-border px-3 py-3">
              {stage.events.map((event) => {
                const artifact = event.artifactId ? artifactById.get(event.artifactId) : undefined;
                if (artifact?.kind === 'file') {
                  return fileArtifactTimelineEntry({
                    artifact,
                    event,
                    previewArtifactId,
                    busyAction,
                    onPreview: onPreviewFile,
                    onDownload: onDownloadFile,
                  });
                }
                return eventTimelineEntry(event, artifactById, onPreviewFile);
              })}
            </ol>
          ) : null}
          {footer}
        </>
      ) : null}
    </section>
  );
}
