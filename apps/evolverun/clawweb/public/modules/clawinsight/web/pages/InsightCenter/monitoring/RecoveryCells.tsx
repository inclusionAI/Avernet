import type { RecoverySummary } from '../../../types/monitoring';

type Task = Extract<RecoverySummary, { kind: 'task' }>;
type Badge = { label: string; tone: 'neutral' | 'active' | 'attention' | 'good' | 'bad'; hint?: string };
const byStatus = {
  running: { label: '自愈中', tone: 'active' },
  waiting_owner: { label: '待人工确认', tone: 'attention' },
  waiting_effect: { label: '等待验证', tone: 'active' },
  completed: { label: '自愈结束', tone: 'neutral' },
  failed: { label: '执行失败', tone: 'bad' },
  canceled: { label: '已停止', tone: 'neutral' },
} satisfies Record<Task['status'], Badge>;
const handoff = { label: '需 Owner 处理', tone: 'attention' } as const;
const byReason = {
  user_continued: { label: '已让路', tone: 'neutral', hint: '用户已继续原会话，自愈任务让路。' },
  no_recovery_needed: { label: '无需自愈', tone: 'neutral' },
  owner_handoff: handoff,
  mcp_permission_required: handoff,
  target_unavailable: { label: '目标不可用', tone: 'attention' },
} satisfies Record<NonNullable<Task['completionReason']>, Badge>;

function taskBadge(task: Task): Badge {
  if (task.completionReason) return byReason[task.completionReason];
  if (task.status === 'completed' && task.effect === 'recovered') return { label: '自愈完成', tone: 'good' };
  // A negative verification is a finished assessment, not an execution error.
  if (task.status === 'failed' && task.phase === 'verify' && task.effect === 'not_recovered') return byStatus.completed;
  return byStatus[task.status];
}

function outcomeBadge(task: Task): Badge {
  switch (task.effect) {
    case 'recovered': return { label: '已修复', tone: 'good', hint: '已确认原任务恢复。' };
    case 'not_recovered': return { label: '未修复', tone: 'bad', hint: '已确认原任务未恢复。' };
    case 'not_intervened': return { label: '不适用', tone: 'neutral', hint: '未实际干预。' };
    case 'unknown':
      if (task.completionReason === 'no_recovery_needed') return { label: '不适用', tone: 'neutral', hint: '无需自愈，没有修复结果。' };
      if (!task.completionReason && ['running', 'waiting_owner', 'waiting_effect'].includes(task.status)) return { label: '待验证', tone: 'neutral' };
      return { label: '未判定', tone: 'neutral', hint: '没有明确的原任务恢复结论。' };
  }
}

function Cell({ field, badge, reported }: { field: 'progress' | 'effect'; badge: Badge; reported?: boolean }) {
  const label = field === 'progress' ? '自愈信息' : '是否修复';
  const hint = [badge.hint, reported && '取自最近一次结果回传，可能滞后于任务详情。'].filter(Boolean).join('');
  return <span className={`diagnosis-${field}`}><span className="diagnosis-badge-label">{label}：</span>
    {badge.label === '—' ? '—' : <span className={`diagnosis-badge ${badge.tone}`} title={hint || undefined}>{badge.label}</span>}</span>;
}

export function RecoveryCells({ summary }: { summary?: RecoverySummary }) {
  if (summary?.kind !== 'task') {
    const badge: Badge = { label: summary?.kind === 'unavailable' ? '暂不可用' : '—', tone: 'neutral' };
    return <><Cell field="progress" badge={badge} /><Cell field="effect" badge={badge} /></>;
  }
  return <><Cell field="progress" badge={taskBadge(summary)} />
    <Cell field="effect" badge={outcomeBadge(summary)} reported={summary.effectSource === 'reported'} /></>;
}
