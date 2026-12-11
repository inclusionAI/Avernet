import { Badge } from '@/components/ui/Badge';
import type { TaskStatus } from '@/domain/tasks/models';
import { normalizeTaskStatus } from '@/domain/tasks/status';

export const userTaskStatusOptions = [
  { label: '全部状态', value: 'all' },
  { label: '待定义', value: 'DRAFTING' },
  { label: '已定义', value: 'DEFINED' },
  { label: '执行中', value: 'EXECUTING' },
  { label: '待验收', value: 'REVIEWING' },
  { label: '已完成', value: 'DONE' },
  { label: '失败', value: 'FAILED' },
  { label: '已取消', value: 'CANCELLED' },
] as const satisfies readonly { label: string; value: TaskStatus | 'all' }[];

export type UserTaskStatusFilter = (typeof userTaskStatusOptions)[number]['value'];

// 兼容旧的本地分组筛选工具/测试；用户任务页面筛选下拉使用 userTaskStatusOptions。
export const userTabOptions = [
  { label: '全部', value: 'all' },
  { label: '进行中', value: 'progress' },
  { label: '已完成', value: 'done' },
  { label: '失败', value: 'failed' },
  { label: '已取消', value: 'cancelled' },
] as const;

export type UserTabFilter = (typeof userTabOptions)[number]['value'];

const statusLabelMap: Record<string, string> = {
  DRAFTING: '待定义',
  DEFINED: '已定义',
  EXECUTING: '执行中',
  REVIEWING: '待验收',
  DONE: '已完成',
  FAILED: '失败',
  CANCELLED: '已取消',
  PENDING: '待执行',
  PLANNING: '规划中',
  RUNNING: '运行中',
  HUNG: '挂起',
  SKIPPED: '已跳过',
};

const statusToneMap: Record<string, 'neutral' | 'primary' | 'success' | 'warning' | 'error'> = {
  DRAFTING: 'neutral',
  DEFINED: 'neutral',
  EXECUTING: 'primary',
  REVIEWING: 'warning',
  DONE: 'success',
  FAILED: 'error',
  CANCELLED: 'neutral',
  PENDING: 'warning',
  PLANNING: 'primary',
  RUNNING: 'primary',
  HUNG: 'warning',
  SKIPPED: 'neutral',
};

const taskTypeLabelMap: Record<string, string> = {
  yaml: 'YAML 任务',
  workflow: '工作流任务',
  dynamic: '动态任务',
};

const sourceTypeLabelMap: Record<string, string> = {
  bot: '单 Bot 对话',
  coop_group: '协作群',
  api: 'API 发起',
};

/** runtime_stage 标签颜色：draft 草稿 / verify 验证 / online 线上。 */
export function getRoutineStageTone(stage?: string): 'neutral' | 'warning' | 'success' | 'outline' {
  switch (stage) {
    case 'draft':
      return 'neutral';
    case 'verify':
      return 'warning';
    case 'online':
      return 'success';
    default:
      return 'outline';
  }
}

export function getBotDisplayName(
  botNameMap: Record<string, string>,
  botId?: string | null,
  fallbackName?: string,
): string {
  const normalizedBotId = botId?.trim();
  if (!normalizedBotId) return fallbackName || '—';
  return botNameMap[normalizedBotId.toLowerCase()] || fallbackName || normalizedBotId;
}

export function formatDateTime(value?: string | null): string {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, '0');
  const day = String(date.getDate()).padStart(2, '0');
  const hours = String(date.getHours()).padStart(2, '0');
  const minutes = String(date.getMinutes()).padStart(2, '0');
  const seconds = String(date.getSeconds()).padStart(2, '0');
  return `${year}-${month}-${day} ${hours}:${minutes}:${seconds}`;
}

export function formatDuration(startTime?: string | null, finishTime?: string | null): string {
  if (!startTime) return '—';
  const start = new Date(startTime).getTime();
  const end = finishTime ? new Date(finishTime).getTime() : Date.now();
  if (Number.isNaN(start) || Number.isNaN(end) || end < start) return '—';
  const minutes = Math.max(1, Math.round((end - start) / 60_000));
  if (minutes < 60) return `${minutes} 分钟`;
  return `${Math.floor(minutes / 60)} 小时 ${minutes % 60} 分钟`;
}

export function matchUserTaskScope(status: string, scope: UserTabFilter): boolean {
  const normalizedStatus = normalizeTaskStatus(status);
  if (scope === 'all') return true;
  if (scope === 'progress') return ['DRAFTING', 'DEFINED', 'EXECUTING', 'REVIEWING'].includes(normalizedStatus);
  if (scope === 'done') return normalizedStatus === 'DONE';
  if (scope === 'failed') return normalizedStatus === 'FAILED';
  if (scope === 'cancelled') return normalizedStatus === 'CANCELLED';
  return true;
}

export function taskStatusBadge(status: string, showDot = false) {
  const normalizedStatus = normalizeTaskStatus(status);
  const tone = statusToneMap[normalizedStatus] ?? 'neutral';
  const label = statusLabelMap[normalizedStatus] ?? normalizedStatus;
  if (!showDot) return <Badge tone={tone}>{label}</Badge>;
  // Lab rows use the same tone mapping and capsule geometry as Evolution's task list.
  const labTone = ['DONE'].includes(normalizedStatus)
    ? 'success'
    : ['FAILED', 'CANCELLED'].includes(normalizedStatus)
    ? 'error'
    : ['REVIEWING', 'PENDING', 'HUNG'].includes(normalizedStatus)
    ? 'warning'
    : 'primary';
  const color =
    labTone === 'success'
      ? 'border-success/20 bg-success/10 text-success'
      : labTone === 'error'
      ? 'border-destructive/20 bg-destructive/10 text-destructive'
      : labTone === 'warning'
      ? 'border-warning/20 bg-warning/10 text-warning'
      : labTone === 'primary'
      ? 'border-primary/20 bg-primary/10 text-primary'
      : 'border-border bg-muted text-muted-foreground';
  return (
    <span className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-full border px-2 py-1 text-xs ${color}`}>
      <span aria-hidden="true" className="size-1.5 rounded-full bg-current" />
      {label}
    </span>
  );
}

export function taskTypeBadge(type: string) {
  return <Badge tone="primary">{taskTypeLabelMap[type] ?? type}</Badge>;
}

export function getUserTaskTypeLabel(taskType?: string | null): string {
  if (!taskType) return '—';
  return taskTypeLabelMap[taskType] ?? taskType;
}

export function getUserTaskSourceLabel(sourceType?: string | null): string {
  if (!sourceType) return '—';
  return sourceTypeLabelMap[sourceType] ?? sourceType;
}

export function sourceTypeBadge(sourceType: string) {
  return <Badge tone="neutral">{getUserTaskSourceLabel(sourceType)}</Badge>;
}

export function getUserTaskTitle(record: any): string {
  return record.task_spec?.context?.title || record.task_spec?.metadata?.title || record.task_id;
}

export function getUserTaskGoal(record: any): string {
  return record.task_spec?.goal?.objective || '—';
}

export function getUserTaskAcceptanceText(record: any): string {
  const acceptances = record.task_spec?.goal?.acceptances;
  if (!Array.isArray(acceptances) || acceptances.length === 0) return '—';
  return acceptances
    .map((item: { description?: string; acceptance?: string } | string) =>
      typeof item === 'string' ? item : item.description || item.acceptance || '',
    )
    .filter(Boolean)
    .join('；');
}

export interface UserTaskSessionSource {
  sessionId: string;
  sessionName: string;
  /** 协作群 ID：execution_config.source_group_id 优先，缺失时从 bcs_grp_<uuid>:<round> 会话 ID 截取。 */
  groupId: string;
  isGroup: boolean;
  /** 任务行展示标识：main_session_name 优先，其次 source_group_id，最后兜底占位。 */
  label: string;
}

function readTeamclawContext(record: any): Record<string, any> {
  const context = record?.task_spec?.context?.extend_props?.teamclaw_context;
  return context && typeof context === 'object' ? context : {};
}

/**
 * 解析任务发起会话/群标识。新记录读扁平 execution_config，历史记录回退 task_spec 内联
 * teamclaw_context（后端列表接口也会只读归一，两处口径保持一致）。
 */
export function getUserTaskSessionSource(record: any): UserTaskSessionSource {
  const executionConfig = record?.execution_config ?? {};
  const teamclawContext = readTeamclawContext(record);
  const sessionId = String(executionConfig.main_session_id ?? teamclawContext.main_session_id ?? '').trim();
  const sessionName = String(executionConfig.main_session_name ?? teamclawContext.main_session_name ?? '').trim();
  const configuredGroupId = String(executionConfig.source_group_id ?? teamclawContext.source_group_id ?? '').trim();
  const groupIdFromSession = sessionId.startsWith('bcs_grp_')
    ? sessionId.lastIndexOf(':') > 0
      ? sessionId.slice(0, sessionId.lastIndexOf(':'))
      : sessionId
    : '';
  const groupId = configuredGroupId || groupIdFromSession;
  // 群判定必须覆盖仅残留 source_group_id 的历史行：这类记录没有 bcs_grp 会话，
  // 若不把 configuredGroupId 纳入判定，标识会展示「发起群」但跳转走单 Bot 分支。
  const isGroup = record?.source_type === 'coop_group' || Boolean(groupId);
  return {
    sessionId,
    sessionName,
    groupId,
    isGroup,
    label: sessionName || groupId || '无会话记录',
  };
}
