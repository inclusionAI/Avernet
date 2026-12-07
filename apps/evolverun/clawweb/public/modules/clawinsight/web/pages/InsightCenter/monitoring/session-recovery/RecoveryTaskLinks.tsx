import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { sessionRecoveryApi } from '../../../../api/session-recovery';
import type { SessionRecoverySummary } from '../../../../types/session-recovery';
const statusLabels: Record<SessionRecoverySummary['status'], string> = {
  running: '执行中', waiting_owner: '等待方案确认', waiting_effect: '等待效果', completed: '已完成', failed: '执行失败', canceled: '已停止',
};
const statusClasses: Record<SessionRecoverySummary['status'], string> = {
  running: 'running', waiting_owner: 'unknown', waiting_effect: 'unknown', completed: '', failed: 'error', canceled: 'unknown',
};
export function RecoveryTaskLinks({ eventId, summary }: { eventId: string; summary?: import('../../../../types/monitoring').RecoverySummary }) {
  // New pages select the exact authorized real task. Only old servers need event discovery.
  const taskId = summary?.kind === 'task' ? summary.taskId : undefined;
  const skip = summary?.kind === 'none' || summary?.kind === 'unavailable';
  const key = JSON.stringify([eventId, taskId, skip]);
  const [revision, setRevision] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [loaded, setLoaded] = useState<{ eventId: string; items: SessionRecoverySummary[] } | null>(null);
  useEffect(() => {
    setError(null);
    if (skip) return;
    const controller = new AbortController();
    const request = taskId ? sessionRecoveryApi.detail(taskId, controller.signal).then(task => ({ items:
      task.simulation || task.taskId !== taskId || task.request.event_id !== eventId ? [] : [{ task_id: task.taskId,
        status: task.status, phase: task.phase, effect: task.judgment?.effect ?? 'unknown', completion_reason: task.completionReason }] }))
      : sessionRecoveryApi.list(eventId, controller.signal);
    void request.then(value => {
      if (!controller.signal.aborted) setLoaded({ eventId: key, items: value.items });
    }).catch(() => { if (!controller.signal.aborted) setError(key); });
    return () => controller.abort();
  }, [eventId, key, taskId, skip, revision]);
  if (summary?.kind === 'unavailable') return <div className="recovery-task-links" role="status">自愈任务暂时无法读取，请刷新诊断记录。</div>;
  if (error === key) return <div className="recovery-task-links" role="status">自愈任务暂时无法读取。<button type="button" className="copy-btn" onClick={() => setRevision(value => value + 1)}>重试</button></div>;
  const task = loaded?.eventId === key ? loaded.items[0] : null;
  if (!task) return null;
  const ownerHandoff = task.completion_reason === 'owner_handoff' || task.completion_reason === 'mcp_permission_required';
  const handoffLabel = task.effect === 'recovered' ? '已恢复，有后续建议' : '需 Owner 自行处理';
  const taskLabel = ownerHandoff ? handoffLabel : task.completion_reason === 'no_recovery_needed' ? '无需自愈'
    : task.completion_reason === 'target_unavailable' ? '目标不可用' : task.completion_reason === 'user_continued' ? '已让路'
    : task.status === 'completed' && task.effect === 'unknown' ? '已结束，效果未确认' : statusLabels[task.status];
  return <section className="recovery-task-links" aria-label="对应的自愈任务">
    <span className="recovery-task-label">自愈任务</span>
    <div className="recovery-task-item">
      <span className={`health ${statusClasses[task.status]}`}><span className="dot" />{taskLabel}</span>
      <Link className="recovery-task-link" title={task.task_id} aria-label={`查看自愈任务 ${taskLabel} ${task.task_id}`} to={`/insight?module=monitoring&recoveryTaskId=${encodeURIComponent(task.task_id)}`}>
        查看任务<span aria-hidden="true">↗</span>
      </Link>
    </div>
  </section>;
}
