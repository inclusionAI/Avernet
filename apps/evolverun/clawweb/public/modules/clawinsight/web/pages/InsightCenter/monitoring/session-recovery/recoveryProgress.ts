import type { SessionRecoveryTask } from '../../../../types/session-recovery';

type Tone = 'neutral' | 'attention' | 'active' | 'bad' | 'good';
type Progress = { label: string; tone: Tone };
const statuses: Record<SessionRecoveryTask['status'], Progress> = {
  running: { label: '执行中', tone: 'active' },
  waiting_owner: { label: '等待方案确认', tone: 'attention' },
  waiting_effect: { label: '等待效果', tone: 'active' },
  completed: { label: '已完成', tone: 'neutral' },
  failed: { label: '执行失败', tone: 'bad' },
  canceled: { label: '已停止', tone: 'neutral' },
};

/** The same task state must read the same way in the list and its detail. */
export function recoveryProgress(status: SessionRecoveryTask['status'], effect: string,
  reason?: SessionRecoveryTask['completionReason'] | null): Progress {
  switch (reason) {
    case 'insufficient_evidence': return { label: '证据不足，已结束', tone: 'neutral' };
    case 'owner_timeout': return { label: '自愈已过期', tone: 'neutral' };
    case 'owner_handoff':
    case 'mcp_permission_required':
      return { label: effect === 'recovered' ? '已恢复，有后续建议' : '需 Owner 自行处理', tone: 'attention' };
    case 'no_recovery_needed': return { label: '无需自愈', tone: 'neutral' };
    case 'user_continued': return { label: '已让路', tone: 'neutral' };
    case 'target_unavailable': return { label: '目标不可用', tone: 'attention' };
  }
  if (status === 'completed' && effect === 'unknown') return { label: '已结束，效果未确认', tone: 'neutral' };
  const progress = statuses[status];
  return progress.tone === 'neutral' && effect === 'recovered' ? { ...progress, tone: 'good' } : progress;
}
