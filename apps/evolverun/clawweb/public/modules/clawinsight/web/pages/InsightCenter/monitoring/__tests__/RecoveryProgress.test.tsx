import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import type { RecoverySummary } from '../../../../types/monitoring';
import { RecoveryProgress } from '../RecoveryProgress';

afterEach(cleanup);
type Task = Extract<RecoverySummary, { kind: 'task' }>;
const task: Task = { kind: 'task', taskId: 'example', phase: 'verify', status: 'completed', effect: 'unknown', effectSource: 'none', completionReason: null };
it.each<[Partial<Task>, string, string]>([
  [{ status: 'canceled', completionReason: 'owner_timeout' }, '自愈已过期', 'neutral'],
  [{ status: 'canceled', completionReason: 'owner_timeout', effect: 'recovered' }, '自愈已过期', 'neutral'],
  [{ completionReason: 'user_continued' }, '已让路', 'neutral'],
  [{ completionReason: 'no_recovery_needed' }, '无需自愈', 'neutral'],
  [{ completionReason: 'insufficient_evidence' }, '证据不足，已结束', 'neutral'],
  [{ completionReason: 'target_unavailable' }, '目标不可用', 'attention'],
  [{ completionReason: 'mcp_permission_required' }, '需 Owner 自行处理', 'attention'],
  [{ completionReason: 'owner_handoff', effect: 'recovered' }, '已恢复，有后续建议', 'attention'],
  [{ status: 'running' }, '执行中', 'active'], [{ status: 'waiting_effect' }, '等待效果', 'active'],
  [{ status: 'waiting_owner' }, '等待方案确认', 'attention'], [{ status: 'failed' }, '执行失败', 'bad'],
  [{}, '已结束，效果未确认', 'neutral'], [{ effect: 'recovered' }, '已完成', 'good'],
  [{ status: 'canceled' }, '已停止', 'neutral'],
])('shows the task progress for %j', (fields, label, tone) => {
  render(<RecoveryProgress recoveryEnabled={false} summary={{ ...task, ...fields }} />);
  expect(screen.getByText(label)).toHaveClass('diagnosis-badge', tone);
});
it.each<[RecoverySummary | undefined, string]>([[undefined, '—'], [{ kind: 'none' }, '—'], [{ kind: 'unavailable' }, '暂不可用']])('does not infer a task for %j', (summary, label) => {
  render(<RecoveryProgress summary={summary} />);
  expect(screen.getByText(label)).toBeInTheDocument();
});

it.each<[RecoverySummary | undefined, string]>([[undefined, '—'], [{ kind: 'unavailable' }, '暂不可用']])('does not hide an unknown summary behind the Bot setting (%j)', (summary, label) => {
  render(<RecoveryProgress recoveryEnabled={false} summary={summary} />);
  expect(screen.getByText(label)).toBeInTheDocument();
  expect(screen.queryByText('未开启自愈')).toBeNull();
});
