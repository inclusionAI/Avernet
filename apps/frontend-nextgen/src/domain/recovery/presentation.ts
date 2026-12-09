import type { RecoveryRecord } from './records';
import type { RecoveryEffect, RecoveryListItem, RecoveryStatus, RecoveryTask } from './types';

const diagnosisSubtypeLabels: Record<string, string> = {
  llm_misunderstood: '理解偏差',
  llm_wrong_judgment: '判断错误',
  cron_timeout_killed: '定时任务超时',
  model_api_timeout: '模型调用超时',
  no_output_snapshot: '未获取到输出',
  unterminated_unknown: '中断原因未明',
  script_exec_error: '脚本执行异常',
  tool_parse_error: '工具调用解析异常',
  workflow_incomplete: '工作流程不完整',
};

export function recoveryConclusion(value?: string | null) {
  const conclusion = value?.trim() || '未提供诊断';
  const label =
    conclusion
      .split(/\s*[/／]\s*/)
      .map((part) => diagnosisSubtypeLabels[part] || part)
      .filter(Boolean)
      .join(' · ') || '未分类';
  const tone =
    label === '正常' ? 'success' : ['未提供诊断', '未判定', '未分类'].includes(label) ? 'neutral' : 'warning';
  return { label, tone } as const;
}

export const recoveryStatusLabels: Record<RecoveryStatus, string> = {
  running: '执行中',
  waiting_owner: '等待用户处理',
  waiting_effect: '等待效果核验',
  completed: '已结束',
  failed: '失败',
  canceled: '已停止',
};

export const recoveryStatusTones = {
  running: 'primary',
  waiting_owner: 'warning',
  waiting_effect: 'purple',
  completed: 'neutral',
  failed: 'error',
  canceled: 'neutral',
} as const;

export const recoveryEffectLabels: Record<RecoveryEffect, string> = {
  recovered: '已恢复',
  not_recovered: '未恢复',
  unknown: '尚未确认',
  not_intervened: '未干预',
};

export const recoveryEffectTones = {
  recovered: 'success',
  not_recovered: 'error',
  unknown: 'warning',
  not_intervened: 'neutral',
} as const;

export function recoveryListEffect(
  task: Pick<RecoveryListItem | RecoveryRecord, 'taskId' | 'effect' | 'completionReason'>,
) {
  if (!task.taskId) return { label: '不适用', tone: 'neutral' as const };
  if (task.effect === 'unknown' && task.completionReason === 'no_recovery_needed') {
    return { label: '无需自愈', tone: 'neutral' as const };
  }
  return {
    label: recoveryEffectLabels[task.effect || 'unknown'] ?? '尚未确认',
    tone: recoveryEffectTones[task.effect || 'unknown'] ?? ('warning' as const),
  };
}

export function isOwnerHandoff(task: { completionReason?: string | null }) {
  return task.completionReason === 'owner_handoff' || task.completionReason === 'mcp_permission_required';
}

export function recoveryListStatus(
  task: Pick<RecoveryListItem | RecoveryRecord, 'status' | 'completionReason'> &
    Partial<Pick<RecoveryListItem | RecoveryRecord, 'phase' | 'effect'>>,
) {
  if (task.status === 'not_needed') return { label: '无需自愈', tone: 'success' as const };
  if (task.status === 'not_created') return { label: '未创建自愈', tone: 'neutral' as const };
  if (task.completionReason === 'user_continued') return { label: '已让路', tone: 'purple' as const };
  if (isOwnerHandoff(task)) return { label: '已转交 Owner', tone: 'warning' as const };
  if (task.completionReason === 'no_recovery_needed') return { label: '无需自愈', tone: 'neutral' as const };
  if (task.completionReason === 'target_unavailable') return { label: '目标不可用', tone: 'neutral' as const };
  if (task.status === 'failed' && task.phase === 'verify' && task.effect === 'not_recovered') {
    return { label: '处理结束', tone: 'warning' as const };
  }
  return { label: recoveryStatusLabels[task.status], tone: recoveryStatusTones[task.status] };
}

export function recoveryStatus(task: RecoveryTask) {
  if (task.simulation) return { label: '离线分析', tone: 'neutral' as const };
  return recoveryListStatus({ ...task, effect: task.judgment?.effect });
}

const beijingTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  hourCycle: 'h23',
});

export function recoveryTime(value?: string | number | null) {
  if (value === undefined || value === null || value === '') return '—';
  const time = new Date(value);
  return Number.isNaN(time.getTime()) ? '—' : beijingTime.format(time);
}
