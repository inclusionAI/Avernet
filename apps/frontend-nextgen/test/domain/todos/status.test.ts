import type { TodoStatus } from '@/domain/todos/models';
import {
  TODO_PENDING_ACTION_KIND_LABEL,
  TODO_STATUS_CLASS,
  TODO_STATUS_LABEL,
  TODO_STATUS_OPTIONS,
  TODO_STATUS_VALUES,
  canInteractWithProductTodo,
  canInteractWithTodo,
  resolveTodoStateReason,
  resolveTodoStatusLabel,
} from '@/domain/todos/status';

const statuses: TodoStatus[] = [
  'not_started',
  'in_progress',
  'interrupted',
  'pending_action',
  'completed',
  'cancelled',
];

describe('Todo status presentation contract', () => {
  it('exposes every backend status once with the agreed label', () => {
    expect(TODO_STATUS_OPTIONS).toEqual([
      { value: 'all', label: '全部' },
      { value: 'not_started', label: '待自动处理' },
      { value: 'in_progress', label: '进行中' },
      { value: 'interrupted', label: '已中断' },
      { value: 'pending_action', label: '待人工介入' },
      { value: 'completed', label: '已完成' },
      { value: 'cancelled', label: '已取消' },
    ]);
    expect(TODO_STATUS_LABEL).toEqual({
      not_started: '待自动处理',
      in_progress: '进行中',
      interrupted: '已中断',
      pending_action: '待人工介入',
      completed: '已完成',
      cancelled: '已取消',
    });
    expect(Object.keys(TODO_STATUS_LABEL)).toEqual(statuses);
    expect(Object.keys(TODO_STATUS_CLASS)).toEqual(statuses);
    expect(statuses.every((status) => TODO_STATUS_CLASS[status].length > 0)).toBe(true);
  });

  it('keeps legacy Context interaction limited to pending human action', () => {
    expect(statuses.filter(canInteractWithTodo)).toEqual(['pending_action']);
  });

  it('allows Product interaction while the Collet is running, pending, or interrupted', () => {
    expect(statuses.filter(canInteractWithProductTodo)).toEqual([
      'in_progress',
      'interrupted',
      'pending_action',
    ]);
  });

  it('maps pending_action_kind to product copy without adding a TodoStatus enum value', () => {
    expect(TODO_PENDING_ACTION_KIND_LABEL).toEqual({
      planned_human_stage: '等待人工处理',
      blocked: '待解除阻塞',
      requirement_confirmation: '需求确认中',
    });
    expect(TODO_STATUS_VALUES).toEqual(statuses);

    expect(resolveTodoStatusLabel('pending_action', 'planned_human_stage')).toBe('等待人工处理');
    expect(resolveTodoStatusLabel('pending_action', 'blocked', '等待外部依赖')).toBe('待解除阻塞');
    expect(resolveTodoStatusLabel('pending_action', 'requirement_confirmation')).toBe('需求确认中');
    expect(resolveTodoStatusLabel('pending_action', 'custom_kind', '等待自定义确认')).toBe(
      '等待自定义确认',
    );
    expect(resolveTodoStatusLabel('pending_action', 'custom_kind')).toBe('待人工介入');
    expect(resolveTodoStatusLabel('pending_action')).toBe('待人工介入');
    expect(resolveTodoStatusLabel('in_progress', 'planned_human_stage', '不应显示')).toBe('进行中');
  });

  it('prefers state_reason for the secondary reason and falls back to kind copy', () => {
    expect(resolveTodoStateReason('planned_human_stage', '等待发起人确认')).toBe('等待发起人确认');
    expect(resolveTodoStateReason('planned_human_stage', '   ')).toBe('等待人工处理');
    expect(resolveTodoStateReason('requirement_confirmation')).toBe('需求确认中');
    expect(resolveTodoStateReason('unknown_kind', '  ')).toBe('');
    expect(resolveTodoStateReason(undefined, undefined)).toBe('');
  });
});
