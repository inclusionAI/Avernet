import type { RecoverySummary } from '../../../types/monitoring';

const status = { running: '执行中', waiting_owner: '等待方案确认', waiting_effect: '等待效果', completed: '已结束', failed: '执行失败', canceled: '已停止' };
const reason = { no_recovery_needed: '无需自愈', owner_handoff: '需 Owner 处理', mcp_permission_required: '需 Owner 处理', user_continued: '原会话已继续', target_unavailable: '目标不可用' };
const effects = { recovered: '已恢复', not_recovered: '未恢复', not_intervened: '未实际干预' };
const phase = { assess: '评估', observe: '观察', plan: '制定方案', apply: '执行方案', verify: '验证效果' };
export function RecoveryCells({ summary }: { summary?: RecoverySummary }) {
  if (summary?.kind !== 'task') {
    const text = summary?.kind === 'unavailable' ? '暂不可用' : '—';
    return <><span className="diagnosis-progress">{text}</span><span className="diagnosis-effect">{text}</span></>;
  }
  const terminal = ['completed', 'failed', 'canceled'].includes(summary.status);
  return <><span className="diagnosis-progress">{summary.completionReason ? reason[summary.completionReason] : status[summary.status]}<small>{phase[summary.phase]}</small></span>
    <span className="diagnosis-effect" title={summary.effectSource === 'reported' ? '最近回传结果，可能晚于任务详情' : undefined}>{summary.effect === 'unknown'
      ? terminal ? '效果未确认' : '待验证' : effects[summary.effect]}</span></>;
}
