import type { TodoRecord, TodoStatus } from './models';

export const TODO_STATUS_VALUES: TodoStatus[] = [
  'not_started',
  'in_progress',
  'interrupted',
  'pending_action',
  'completed',
  'cancelled',
];

export const TODO_STATUS_LABEL: Record<TodoStatus, string> = {
  not_started: '待自动处理',
  in_progress: '进行中',
  interrupted: '已中断',
  pending_action: '待人工介入',
  completed: '已完成',
  cancelled: '已取消',
};

export const TODO_STATUS_OPTIONS: Array<{ value: 'all' | TodoStatus; label: string }> = [
  { value: 'all', label: '全部' },
  ...TODO_STATUS_VALUES.map((value) => ({ value, label: TODO_STATUS_LABEL[value] })),
];

export const TODO_STATUS_CLASS: Record<TodoStatus, string> = {
  not_started: 'border-border bg-muted text-muted-foreground',
  in_progress: 'border-primary/30 bg-primary/10 text-primary',
  interrupted: 'border-destructive/20 bg-destructive/10 text-destructive',
  pending_action: 'border-warning/20 bg-warning/10 text-warning',
  completed: 'border-success/30 bg-success/10 text-success',
  cancelled: 'border-border bg-muted text-muted-foreground',
};

export function todoStatusLabel(todo: Pick<TodoRecord, 'status' | 'pendingActionKind'>): string {
  if (
    todo.status === 'pending_action' &&
    todo.pendingActionKind === 'requirement_confirmation'
  ) {
    return '需求确认中';
  }
  return TODO_STATUS_LABEL[todo.status];
}

const PRODUCT_TODO_INTERACTION_STATUSES = new Set<TodoStatus>([
  'in_progress',
  'pending_action',
  'interrupted',
]);

const TERMINAL_TODO_STATUSES = new Set<TodoStatus>(['completed', 'cancelled']);

/** 终态待办不再接受取消等状态变更。 */
export function isTerminalTodoStatus(status: TodoStatus): boolean {
  return TERMINAL_TODO_STATUSES.has(status);
}

/** 历史 Context 互动仅在 Bot 明确等待人工介入时开启。 */
export function canInteractWithTodo(status: TodoStatus): boolean {
  return status === 'pending_action';
}

/** Product 互动在已绑定 Product Collet 的进行、待人工介入、中断状态均可发起。 */
export function canInteractWithProductTodo(status: TodoStatus): boolean {
  return PRODUCT_TODO_INTERACTION_STATUSES.has(status);
}
