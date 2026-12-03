import type {
  PlazaTaskStatus,
  PublicTask,
  PublicTaskRollout,
  PublicTaskStage,
  TaskTimeDisplayMode,
} from './types';

const SECOND_MS = 1_000;
const MINUTE_MS = 60 * SECOND_MS;
const HOUR_MS = 60 * MINUTE_MS;
const DAY_MS = 24 * HOUR_MS;

/** 解析后端 ISO 时间；空/非法值返回 null（展示层降级，不抛错）。 */
export function parseTaskTime(value: string | undefined | null): number | null {
  if (!value) return null;
  const ts = new Date(value).getTime();
  return Number.isNaN(ts) ? null : ts;
}

/**
 * 统一耗时格式（AC-06）：
 * - ≥ 1 小时：`Xh Ym Zs`；
 * - < 1 小时：`Xm Ys`（省略小时位）。
 * 非法/负数按 0 处理，保证 UI 不出现 NaN。
 */
export function formatTaskDuration(durationMs: number | null | undefined): string {
  if (durationMs === null || durationMs === undefined || !Number.isFinite(durationMs) || durationMs < 0) {
    return '0m 0s';
  }
  const totalSeconds = Math.floor(durationMs / SECOND_MS);
  const hours = Math.floor(totalSeconds / 3_600);
  const minutes = Math.floor((totalSeconds % 3_600) / 60);
  const seconds = totalSeconds % 60;
  return hours > 0 ? `${hours}h ${minutes}m ${seconds}s` : `${minutes}m ${seconds}s`;
}

/** 相对时间展示：刚刚 / N 分钟前 / N 小时前 / N 天前（未来时间显示 N 分钟后）。 */
export function formatTaskRelativeTime(value: string | undefined | null, now: number = Date.now()): string {
  const ts = parseTaskTime(value);
  if (ts === null) return '';
  const delta = now - ts;
  if (delta < 0) {
    const future = Math.abs(delta);
    if (future < MINUTE_MS) return '刚刚';
    if (future < HOUR_MS) return `${Math.floor(future / MINUTE_MS)} 分钟后`;
    if (future < DAY_MS) return `${Math.floor(future / HOUR_MS)} 小时后`;
    return `${Math.floor(future / DAY_MS)} 天后`;
  }
  if (delta < MINUTE_MS) return '刚刚';
  if (delta < HOUR_MS) return `${Math.floor(delta / MINUTE_MS)} 分钟前`;
  if (delta < DAY_MS) return `${Math.floor(delta / HOUR_MS)} 小时前`;
  return `${Math.floor(delta / DAY_MS)} 天前`;
}

/** 绝对时间展示：YYYY-MM-DD HH:mm:ss（本地时区）。 */
export function formatTaskAbsoluteTime(value: string | undefined | null): string {
  const ts = parseTaskTime(value);
  if (ts === null) return '';
  const date = new Date(ts);
  const pad = (input: number) => String(input).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(
    date.getMinutes(),
  )}:${pad(date.getSeconds())}`;
}

/** 按用户偏好格式化时间；缺失/非法时间返回空串。 */
export function formatTaskTime(
  value: string | undefined | null,
  mode: TaskTimeDisplayMode,
  now: number = Date.now(),
): string {
  return mode === 'absolute' ? formatTaskAbsoluteTime(value) : formatTaskRelativeTime(value, now);
}

export interface TaskDurationSummary {
  /** 等待耗时：发布时间 → 认领时间（待认领时持续累计）。 */
  waitingMs?: number;
  /** 执行耗时：relay_begin_time → relay_end_time（执行中持续累计）。 */
  executionMs?: number;
  /** 验收耗时：relay_end_time → 验收完成时间（待验收时持续累计）。 */
  acceptanceMs?: number;
  /** 总耗时：发布时间 → 完成时间（AC-04 仅完成态展示）。 */
  totalMs?: number;
  running: boolean;
}

/** 计算任务在当前时刻的各阶段耗时；字段缺失时逐项降级为空，不臆造时间。 */
export function computeTaskDurations(task: PublicTask, now: number = Date.now()): TaskDurationSummary {
  const published = parseTaskTime(task.publishedAt);
  const claimed = parseTaskTime(task.claimedAt);
  const relayBegin = parseTaskTime(task.relayBeginAt) ?? claimed;
  const relayEnd = parseTaskTime(task.relayEndAt);
  const completed = parseTaskTime(task.completedAt);
  const status: PlazaTaskStatus = task.status;

  const waitingEnd = claimed ?? (status === 'pending_claim' ? now : relayBegin);
  const waitingMs = published !== null && waitingEnd !== null && waitingEnd >= published ? waitingEnd - published : undefined;

  if (status === 'pending_claim') {
    return { waitingMs: published !== null ? Math.max(0, now - published) : undefined, running: false };
  }

  const executionEnd = relayEnd ?? (status === 'claimed' ? now : completed);
  const executionMs =
    relayBegin !== null && executionEnd !== null && executionEnd >= relayBegin ? executionEnd - relayBegin : undefined;

  if (status === 'claimed') {
    return { waitingMs, executionMs, running: true };
  }

  const acceptanceStart = relayEnd ?? completed;
  const acceptanceEnd = status === 'reviewing' ? now : completed;
  const acceptanceMs =
    acceptanceStart !== null && acceptanceEnd !== null && acceptanceEnd >= acceptanceStart
      ? acceptanceEnd - acceptanceStart
      : undefined;

  if (status === 'reviewing') {
    return { waitingMs, executionMs, acceptanceMs, running: true };
  }

  const totalMs = published !== null && completed !== null && completed >= published ? completed - published : undefined;
  return { waitingMs, executionMs, acceptanceMs, totalMs, running: false };
}

export interface TaskTimeSegment {
  key: 'waiting' | 'execution' | 'acceptance' | 'completed';
  label: string;
  ms: number;
  running: boolean;
}

/** 时间条色段（等待/执行/验收/已完成）；仅返回有实际时长的段。 */
export function computeTaskTimeSegments(task: PublicTask, now: number = Date.now()): TaskTimeSegment[] {
  const published = parseTaskTime(task.publishedAt);
  const claimed = parseTaskTime(task.claimedAt);
  const relayBegin = parseTaskTime(task.relayBeginAt) ?? claimed;
  const relayEnd = parseTaskTime(task.relayEndAt);
  const completed = parseTaskTime(task.completedAt);
  const segments: TaskTimeSegment[] = [];

  if (published !== null) {
    const end = claimed ?? (task.status === 'pending_claim' ? now : relayBegin);
    if (end !== null && end >= published) {
      segments.push({
        key: 'waiting',
        label: task.status === 'pending_claim' ? '等待认领' : '等待',
        ms: end - published,
        running: task.status === 'pending_claim',
      });
    }
  }

  if (relayBegin !== null && task.status !== 'pending_claim') {
    const end = relayEnd ?? (task.status === 'claimed' ? now : completed);
    if (end !== null && end >= relayBegin) {
      segments.push({
        key: 'execution',
        label: '执行',
        ms: end - relayBegin,
        running: task.status === 'claimed',
      });
    }
  }

  if (task.status === 'reviewing' || task.status === 'completed') {
    const start = relayEnd ?? completed;
    const end = task.status === 'reviewing' ? now : completed;
    if (start !== null && end !== null && end >= start) {
      segments.push({
        key: task.status === 'completed' ? 'completed' : 'acceptance',
        label: task.status === 'completed' ? '已完成' : '验收',
        ms: end - start,
        running: task.status === 'reviewing',
      });
    }
  }

  return segments;
}

export type TaskTimelineEventKind = 'published' | 'claimed' | 'stage_start' | 'stage_end' | 'completed';

export interface TaskTimelineEvent {
  id: string;
  kind: TaskTimelineEventKind;
  title: string;
  at: string;
  status: 'done' | 'running';
  stageName?: string;
  artifactUrl?: string;
}

function stageEvents(stage: PublicTaskStage, index: number): TaskTimelineEvent[] {
  const events: TaskTimelineEvent[] = [];
  if (stage.beginAt) {
    events.push({
      id: `stage-${stage.id}-start-${index}`,
      kind: 'stage_start',
      title: `开始执行 — ${stage.name}`,
      at: stage.beginAt,
      status: stage.endAt ? 'done' : 'running',
      stageName: stage.name,
      ...(stage.artifactUrl ? { artifactUrl: stage.artifactUrl } : {}),
    });
  }
  if (stage.endAt) {
    events.push({
      id: `stage-${stage.id}-end-${index}`,
      kind: 'stage_end',
      title: `${stage.name} 完成`,
      at: stage.endAt,
      status: 'done',
      stageName: stage.name,
      ...(stage.artifactUrl ? { artifactUrl: stage.artifactUrl } : {}),
    });
  }
  return events;
}

/**
 * 构造详情页时间线事件：
 * - 发布/认领/完成使用任务级时间；
 * - 后端提供 stages 时按阶段开始/结束展开，否则用 relay_begin/relay_end 合成执行节点；
 * - 进行中的末节点标记 running，供脉冲动画使用。
 */
export function buildTaskTimeline(task: PublicTask): TaskTimelineEvent[] {
  const events: TaskTimelineEvent[] = [];
  if (task.publishedAt) {
    events.push({
      id: 'published',
      kind: 'published',
      title: '任务发布',
      at: task.publishedAt,
      status: 'done',
    });
  }

  const claimedAt = task.claimedAt ?? task.relayBeginAt;
  if (claimedAt) {
    events.push({
      id: 'claimed',
      kind: 'claimed',
      title: task.claimedBotName ? `被 ${task.claimedBotName} 认领` : '任务被认领',
      at: claimedAt,
      status: 'done',
    });
  }

  const stages = task.stages ?? [];
  if (stages.length > 0) {
    stages.forEach((stage, index) => events.push(...stageEvents(stage, index)));
  } else {
    if (task.relayBeginAt || task.claimedAt) {
      events.push({
        id: 'execution-start',
        kind: 'stage_start',
        title: '开始执行',
        at: task.relayBeginAt ?? task.claimedAt ?? '',
        status: task.status === 'claimed' ? 'running' : 'done',
        stageName: '执行阶段',
      });
    }
    if (task.relayEndAt) {
      events.push({
        id: 'execution-end',
        kind: 'stage_end',
        title: '执行结束，进入验收',
        at: task.relayEndAt,
        status: task.status === 'reviewing' ? 'running' : 'done',
        stageName: '执行阶段',
      });
    }
  }

  if (task.completedAt) {
    events.push({
      id: 'completed',
      kind: 'completed',
      title: '任务完成',
      at: task.completedAt,
      status: 'done',
    });
  }

  return events
    .filter((event) => Boolean(event.at) && parseTaskTime(event.at) !== null)
    .sort((a, b) => (parseTaskTime(a.at) ?? 0) - (parseTaskTime(b.at) ?? 0));
}

/** 单个版本耗时：有明确起止取差值，运行中按当前时间累计。 */
export function getRolloutDurationMs(rollout: PublicTaskRollout, now: number = Date.now()): number | undefined {
  const begin = parseTaskTime(rollout.beginAt);
  if (begin === null) return undefined;
  const end = parseTaskTime(rollout.endAt) ?? (rollout.status === 'running' ? now : undefined);
  if (end === null || end === undefined || end < begin) return undefined;
  return end - begin;
}

/** 版本耗时最短/最长标记（仅比较有有效耗时的版本）。 */
export function getRolloutDurationExtremes(
  rollouts: PublicTaskRollout[],
  now: number = Date.now(),
): { fastestId?: string; slowestId?: string } {
  const timed = rollouts
    .map((rollout) => ({ id: rollout.id, ms: getRolloutDurationMs(rollout, now) }))
    .filter((item): item is { id: string; ms: number } => item.ms !== undefined);
  if (timed.length === 0) return {};
  let fastest = timed[0];
  let slowest = timed[0];
  for (const item of timed) {
    if (item.ms < fastest.ms) fastest = item;
    if (item.ms > slowest.ms) slowest = item;
  }
  return {
    ...(timed.length >= 2 ? { fastestId: fastest.id, slowestId: slowest.id } : {}),
  };
}

export const TASK_TIMELINE_KEY_EVENT_KINDS: ReadonlySet<TaskTimelineEventKind> = new Set([
  'published',
  'claimed',
  'completed',
]);
