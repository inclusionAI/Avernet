import { Bot, Code2, Inbox, LoaderCircle } from 'lucide-react';
import React from 'react';
import type { Score, Task } from './api';
export const labels: Record<string, string> = {
  queued: '排队中',
  running: '运行中',
  completed: '已完成',
  failed: '失败',
  expired: '已超时',
  cancelled: '已取消',
  cancelling: '取消中',
  pending: '待处理',
  approve: '已批准',
  reject: '已拒绝',
  draft: '已交付草稿',
  pr_created: 'PR 已创建',
  held: '未交付',
  blocked: '已阻止',
  no_change: '无变化',
  not_started: '未交付',
  ready: '已就绪',
  approved: '已批准',
  active: '已启用',
  disabled: '已停用',
  strategy_running: '策略运行中',
  evaluation_running: '评测中',
  await_human_approval: '待审核',
  await_human_pr_approval: '待审核',
  eval_queued: '评测中',
  submitted: '已提交交付',
  applying: '正在写入草稿',
  upgrading: '正在准备草稿',
  conflict: '交付冲突',
  candidate: '已生成候选',
  improved: '改善',
  regressed: '退化',
  unchanged: '持平',
  unknown: '不可比',
  snapshot_pending: '准备快照',
};
export function Status({ value }: { value: string }) {
  return (
    <span className="rs-status" data-state={value}>
      {labels[value] || value}
    </span>
  );
}
export function Mark({ bot }: { bot: boolean }) {
  return <span className={'rs-mark ' + (bot ? '' : 'repo')}>{bot ? <Bot /> : <Code2 />}</span>;
}
export function Hint({ error, loading, children }: { error?: string; loading?: boolean; children?: React.ReactNode }) {
  if (error)
    return (
      <div role="alert" className="rs-error">
        {error}
      </div>
    );
  return (
    <div className="rs-empty">
      {loading ? <LoaderCircle className="rs-spin" /> : <Inbox />}
      {loading ? '加载中…' : children}
    </div>
  );
}
export function Json({ value }: { value: unknown }) {
  return <pre>{typeof value === 'string' ? value : JSON.stringify(value, null, 2)}</pre>;
}
export const title = (t: Task) => t.name || t.bot_id || t.strategy_ref;
export const when = (s: string) =>
  new Date(s).toLocaleString('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  });
export const points = (s?: Score | null) => (s ? s.passed + ' / ' + s.total : '—');
export const live = (s: string) => ['queued', 'running', 'cancelling'].includes(s);
export const pending = (t: Task) =>
  (!t.delivery_status || t.delivery_status === 'not_started') &&
  !t.auto_draft &&
  t.review_status === 'pending' &&
  !!t.selection_final &&
  !!t.best_candidate &&
  t.delivery_decision?.eligible !== false;
export function state(t: Task) {
  if (live(t.status) || t.status !== 'completed') return t.status;
  if (t.delivery_status !== 'not_started' && t.delivery_status) return t.delivery_status;
  if (t.review_status === 'reject') return 'reject';
  if (t.auto_draft?.status) return t.auto_draft.status;
  if (pending(t)) return t.kind === 'bot' ? 'await_human_approval' : 'await_human_pr_approval';
  return t.review_status === 'approve' ? 'approve' : 'completed';
}
