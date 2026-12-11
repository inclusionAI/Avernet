import { TaskTimeBar } from '@/components/CollaborationSquare/TimeBar';
import {
  getTaskEndTimeLabel,
  TaskAvatar,
  TaskStatusBadge,
} from '@/components/CollaborationSquare/TaskCard';
import { RolloutStatusBadge, TaskVersionsPanel } from '@/components/CollaborationSquare/TaskVersionsPanel';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { Modal, ModalContent, ModalDescription, ModalHeader, ModalTitle } from '@/components/ui/Modal';
import { Segmented } from '@/components/ui/Segmented';
import { Skeleton } from '@/components/ui/Skeleton';
import {
  buildTaskTimeline,
  computeTaskDurations,
  formatTaskDuration,
  formatTaskTime,
  TASK_TIMELINE_KEY_EVENT_KINDS,
  type TaskTimelineEvent,
} from '@/domain/collaborationSquare/taskTime';
import {
  getPublicTaskStatusPresentation,
  type PublicTask,
  type PublicTaskRollout,
  type TaskTimeDisplayMode,
} from '@/domain/collaborationSquare/types';
import { useTaskClock } from '@/hooks/useTaskClock';
import { useCollaborationSquareStore } from '@/stores/collaborationSquareStore';
import { cn } from '@/utils/cn';
import { CheckCircle2, ChevronDown, ChevronUp, CircleDot, Clock3, ExternalLink } from 'lucide-react';
import { useEffect, useMemo, useState, type ReactNode } from 'react';

/** 只读详情弹层关闭按钮的可访问名称。 */
const TASK_DETAIL_MODAL_CLOSE_LABEL = '关闭任务详情';

/** 详情区属性行：小标签 + 内容，仅展示，无操作。 */
function DetailRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-1">
      <p className="m-0 text-xs font-medium text-muted-foreground">{label}</p>
      <div className="text-sm text-foreground">{children}</div>
    </div>
  );
}

function StatItem({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-lg border border-divider bg-muted/20 px-3 py-2">
      <p className="m-0 text-[11px] text-muted-foreground">{label}</p>
      <p className="m-0 mt-0.5 font-mono text-sm font-medium text-foreground">{value}</p>
    </div>
  );
}

function TimelineNode({
  event,
  timeDisplayMode,
  now,
}: {
  event: TaskTimelineEvent;
  timeDisplayMode: TaskTimeDisplayMode;
  now: number;
}) {
  const running = event.status === 'running';
  return (
    <li className="relative pl-6" data-event-kind={event.kind}>
      <span
        aria-hidden
        className={cn(
          'absolute left-0 top-1 flex h-3.5 w-3.5 items-center justify-center rounded-full border-2 border-background',
          running ? 'animate-pulse bg-brand' : 'bg-primary',
        )}
      />
      <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
        <span className="text-xs text-muted-foreground">{formatTaskTime(event.at, timeDisplayMode, now)}</span>
        <span className="text-sm font-medium text-foreground">{event.title}</span>
        {running && (
          <Badge tone="primary" className="animate-pulse">
            进行中
          </Badge>
        )}
      </div>
      {event.stageName && event.kind === 'stage_start' && (
        <p className="m-0 mt-0.5 text-xs text-muted-foreground">Stage：{event.stageName}</p>
      )}
      {event.artifactUrl ? (
        <a
          href={event.artifactUrl}
          target="_blank"
          rel="noreferrer"
          className="mt-1 inline-flex items-center gap-1 text-xs text-primary hover:underline"
        >
          查看阶段产物
          <ExternalLink aria-hidden className="h-3 w-3" />
        </a>
      ) : null}
    </li>
  );
}

export interface TaskDetailModalProps {
  /** 受控开关：由调用方 `Boolean(selectedTaskId)` 驱动。 */
  open: boolean;
  /** 任务详情；加载中或空态时可为 null。 */
  task: PublicTask | null;
  /** 详情加载态：true 时内容区渲染骨架占位。 */
  loading: boolean;
  /** 关闭回调：遮罩点击、Escape、关闭按钮均触发。 */
  onClose: () => void;
}

/**
 * 任务广场只读详情弹层。纯展示：完整任务目标、验收标准、发布/认领/完成时间线、耗时统计与多版本视图。
 * 弹层内不含任何写操作按钮（认领/提交/对话/跳转），仅提供关闭途径。状态以文字 + 语义徽标双通道呈现。
 */
export function TaskDetailModal({ open, task, loading, onClose }: TaskDetailModalProps) {
  const statusLabel = task ? getPublicTaskStatusPresentation(task.status).label : '';
  const now = useTaskClock(task);
  const timeDisplayMode = useCollaborationSquareStore((state) => state.timeDisplayMode);
  const setTimeDisplayMode = useCollaborationSquareStore((state) => state.setTimeDisplayMode);
  const rollouts = task?.rollouts ?? [];
  const [activeRolloutId, setActiveRolloutId] = useState<string | undefined>(rollouts[0]?.id);
  const [timelineExpanded, setTimelineExpanded] = useState(false);

  useEffect(() => {
    setActiveRolloutId(task?.rollouts?.[0]?.id);
    setTimelineExpanded(false);
  }, [task?.id]);

  const activeRollout = useMemo<PublicTaskRollout | undefined>(
    () => rollouts.find((rollout) => rollout.id === activeRolloutId),
    [activeRolloutId, rollouts],
  );

  const viewTask = useMemo<PublicTask | null>(() => {
    if (!task) return null;
    if (!activeRollout) return task;
    const status =
      activeRollout.status === 'completed' ? 'completed' : activeRollout.status === 'running' ? 'claimed' : task.status;
    return {
      ...task,
      status,
      relayBeginAt: activeRollout.beginAt ?? task.relayBeginAt,
      relayEndAt: activeRollout.endAt ?? task.relayEndAt,
      stages: activeRollout.stages ?? task.stages,
      ...(activeRollout.status === 'completed' && activeRollout.endAt ? { completedAt: activeRollout.endAt } : {}),
    };
  }, [activeRollout, task]);

  const durations = viewTask ? computeTaskDurations(viewTask, now) : null;
  const timeline = viewTask ? buildTaskTimeline(viewTask) : [];
  const hasStageNodes = timeline.some((event) => event.kind === 'stage_start' || event.kind === 'stage_end');
  const visibleTimeline = timelineExpanded
    ? timeline
    : timeline.filter((event) => TASK_TIMELINE_KEY_EVENT_KINDS.has(event.kind));
  const stages = viewTask?.stages ?? [];

  return (
    <Modal open={open} onOpenChange={(next) => !next && onClose()}>
      <ModalContent size="lg" closeLabel={TASK_DETAIL_MODAL_CLOSE_LABEL}>
        <ModalHeader>
          <div className="flex flex-wrap items-center gap-2">
            <ModalTitle>{task ? task.name : '任务详情'}</ModalTitle>
            {viewTask && <TaskStatusBadge status={viewTask.status} />}
          </div>
          <ModalDescription>
            只读详情，展示任务目标、验收标准、耗时统计、发布认领时间线与多版本视图，不提供任何写操作。
          </ModalDescription>
        </ModalHeader>

        {loading ? (
          <div aria-label="正在加载任务详情" className="space-y-3">
            <Skeleton.Line />
            <Skeleton.Line className="w-3/4" />
            <Skeleton.ListItem />
          </div>
        ) : viewTask ? (
          <div className="space-y-4 text-sm">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <Segmented
                aria-label="时间格式"
                value={timeDisplayMode}
                options={[
                  { value: 'relative', label: '相对时间' },
                  { value: 'absolute', label: '绝对时间' },
                ]}
                onChange={(value) => setTimeDisplayMode(value as TaskTimeDisplayMode)}
              />
              {rollouts.length > 1 && (
                <div className="flex flex-wrap gap-1" role="tablist" aria-label="版本切换">
                  {rollouts.map((rollout) => (
                    <Button
                      key={rollout.id}
                      role="tab"
                      size="sm"
                      variant={rollout.id === activeRolloutId ? 'secondary' : 'ghost'}
                      aria-selected={rollout.id === activeRolloutId}
                      onClick={() => setActiveRolloutId(rollout.id)}
                    >
                      {rollout.name}
                    </Button>
                  ))}
                </div>
              )}
            </div>

            <section aria-label="耗时统计摘要" className="space-y-2 rounded-lg border border-divider p-3">
              <div className="flex items-center gap-2">
                <Clock3 aria-hidden className="h-4 w-4 text-primary" />
                <p className="m-0 text-sm font-medium text-foreground">耗时统计</p>
              </div>
              <div className="grid grid-cols-2 gap-2 md:grid-cols-4">
                <StatItem
                  label="总耗时"
                  value={durations?.totalMs === undefined ? '—' : formatTaskDuration(durations?.totalMs)}
                />
                <StatItem
                  label="等待耗时"
                  value={durations?.waitingMs === undefined ? '—' : formatTaskDuration(durations?.waitingMs)}
                />
                <StatItem
                  label="执行耗时"
                  value={durations?.executionMs === undefined ? '—' : formatTaskDuration(durations?.executionMs)}
                />
                <StatItem
                  label="验收耗时"
                  value={durations?.acceptanceMs === undefined ? '—' : formatTaskDuration(durations?.acceptanceMs)}
                />
              </div>
              <TaskTimeBar task={viewTask} now={now} />
              {stages.length > 0 && (
                <div>
                  <p className="m-0 mb-1 text-xs font-medium text-muted-foreground">各 Stage 耗时</p>
                  <ul className="m-0 list-none space-y-1 p-0">
                    {stages.map((stage) => {
                      const begin = stage.beginAt ? new Date(stage.beginAt).getTime() : NaN;
                      const end = stage.endAt ? new Date(stage.endAt).getTime() : NaN;
                      const duration = Number.isFinite(begin) && Number.isFinite(end) && end >= begin ? end - begin : undefined;
                      return (
                        <li key={stage.id} className="flex items-center justify-between gap-2 text-xs">
                          <span className="min-w-0 truncate text-foreground">{stage.name}</span>
                          <span className="flex shrink-0 items-center gap-2">
                            <RolloutStatusBadge status={stage.status} />
                            <span className="font-mono text-muted-foreground">
                              {duration === undefined ? '—' : formatTaskDuration(duration)}
                            </span>
                          </span>
                        </li>
                      );
                    })}
                  </ul>
                </div>
              )}
            </section>

            {rollouts.length > 1 && (
              <TaskVersionsPanel rollouts={rollouts} activeId={activeRolloutId} now={now} onSelect={(rollout) => setActiveRolloutId(rollout.id)} />
            )}

            <DetailRow label="任务目标">
              <p className="m-0 break-words leading-6 text-foreground">{viewTask.goal}</p>
            </DetailRow>
            <DetailRow label="验收标准">
              {viewTask.acceptanceCriteria.length > 0 ? (
                <ul className="m-0 list-disc space-y-1 pl-5">
                  {viewTask.acceptanceCriteria.map((criterion) => (
                    <li key={criterion} className="break-words leading-6 text-foreground">
                      {criterion}
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="m-0 text-muted-foreground">暂无验收标准</p>
              )}
            </DetailRow>
            <DetailRow label="发布者">
              <div className="flex items-center gap-2.5">
                <TaskAvatar size="md" />
                <div className="min-w-0">
                  <p className="m-0 break-words font-medium text-foreground">
                    {viewTask.publisher
                      ? `${viewTask.publisher}${viewTask.publisherName ? `（${viewTask.publisherName}）` : ''}`
                      : viewTask.publisherBotName ?? '未公开'}
                  </p>
                  <p className="m-0 mt-0.5 text-xs text-muted-foreground">
                    发布于 {formatTaskTime(viewTask.publishedAt, timeDisplayMode, now)}
                  </p>
                </div>
              </div>
            </DetailRow>
            {viewTask.claimedBotName && (
              <DetailRow label="认领">
                <div className="flex items-center gap-2.5">
                  <TaskAvatar size="md" />
                  <div className="min-w-0">
                    <p className="m-0 font-medium text-foreground">{viewTask.claimedBotName}</p>
                    {viewTask.claimedAt && (
                      <p className="m-0 mt-0.5 text-xs text-muted-foreground">
                        认领于 {formatTaskTime(viewTask.claimedAt, timeDisplayMode, now)}
                      </p>
                    )}
                  </div>
                </div>
              </DetailRow>
            )}
            {viewTask.completedAt && (
              <DetailRow label={getTaskEndTimeLabel(viewTask.status)}>
                <p className="m-0 text-foreground">{formatTaskTime(viewTask.completedAt, timeDisplayMode, now)}</p>
              </DetailRow>
            )}

            <DetailRow label="时间线">
              <div className="space-y-2">
                <ol className="relative m-0 list-none space-y-3 border-l border-divider p-0 pl-3">
                  {visibleTimeline.map((event) => (
                    <TimelineNode key={event.id} event={event} timeDisplayMode={timeDisplayMode} now={now} />
                  ))}
                </ol>
                {hasStageNodes && (
                  <Button
                    size="sm"
                    variant="link"
                    onClick={() => setTimelineExpanded((value) => !value)}
                    leftIcon={
                      timelineExpanded ? (
                        <ChevronUp aria-hidden className="h-3.5 w-3.5" />
                      ) : (
                        <ChevronDown aria-hidden className="h-3.5 w-3.5" />
                      )
                    }
                  >
                    {timelineExpanded ? '收起阶段节点' : `展开全部 ${timeline.length} 个节点`}
                  </Button>
                )}
                {timeline.length === 0 && <p className="m-0 text-xs text-muted-foreground">暂无时间线数据。</p>}
              </div>
            </DetailRow>

            <DetailRow label="当前状态">
              <div className="flex items-center gap-2">
                {viewTask.status === 'completed' ? (
                  <CheckCircle2 aria-hidden className="h-4 w-4 text-success" />
                ) : (
                  <CircleDot aria-hidden className="h-4 w-4 text-primary" />
                )}
                <p className="m-0 text-foreground">{statusLabel}</p>
              </div>
            </DetailRow>
            {viewTask.output && (
              <DetailRow label="输出内容">
                <p className="m-0 break-words whitespace-pre-wrap leading-6 text-foreground">{viewTask.output}</p>
              </DetailRow>
            )}
          </div>
        ) : (
          <p className="m-0 text-sm text-muted-foreground">任务详情暂不可用。</p>
        )}
      </ModalContent>
    </Modal>
  );
}
