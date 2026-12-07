import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import type { RecoverySummary } from '../../../../types/monitoring';
import { RecoveryCells } from '../RecoveryCells';

type Task = Extract<RecoverySummary, { kind: 'task' }>;
const task: Task = { kind: 'task', taskId: 'example', status: 'completed', phase: 'assess',
  completionReason: 'user_continued', effect: 'unknown', effectSource: 'task' };
afterEach(cleanup);

it.each<[Partial<Task>, string, string]>([
  [{}, '已让路', '未判定'],
  [{ effect: 'recovered' }, '已让路', '已修复'],
  [{ effect: 'not_recovered' }, '已让路', '未修复'],
  [{ completionReason: 'no_recovery_needed' }, '无需自愈', '不适用'],
  [{ completionReason: 'owner_handoff' }, '需 Owner 处理', '未判定'],
  [{ completionReason: 'mcp_permission_required', effect: 'not_recovered' }, '需 Owner 处理', '未修复'],
  [{ completionReason: 'target_unavailable' }, '目标不可用', '未判定'],
  [{ completionReason: null, status: 'running' }, '自愈中', '待验证'],
  [{ completionReason: null, status: 'waiting_effect' }, '等待验证', '待验证'],
  [{ completionReason: null, status: 'waiting_owner' }, '待人工确认', '待验证'],
  [{ completionReason: null, effect: 'not_intervened' }, '自愈结束', '不适用'],
  [{ completionReason: null, effect: 'recovered' }, '自愈完成', '已修复'],
  [{ completionReason: null, status: 'failed', phase: 'verify', effect: 'not_recovered' }, '自愈结束', '未修复'],
  [{ completionReason: null, status: 'canceled' }, '已停止', '未判定'],
])('separates task state %j from the verified outcome', (fields, progress, effect) => {
  render(<RecoveryCells summary={{ ...task, ...fields }} />);
  expect(screen.getByText('自愈信息：').parentElement).toHaveTextContent(progress);
  expect(screen.getByText('是否修复：').parentElement).toHaveTextContent(effect);
});

it.each<[RecoverySummary | undefined, string]>([
  [undefined, '—'], [{ kind: 'none' }, '—'], [{ kind: 'unavailable' }, '暂不可用'],
])('does not invent a judgment without a readable task: %j', (summary, text) => {
  render(<RecoveryCells summary={summary} />);
  expect(screen.getByText('自愈信息：').parentElement).toHaveTextContent(text);
  expect(screen.getByText('是否修复：').parentElement).toHaveTextContent(text);
});
