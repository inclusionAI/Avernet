import type { TodoStatus } from './models';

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

/**
 * 待办等待人工动作的细分原因文案。
 *
 * 后端当前枚举为 planned_human_stage / blocked;需求补充了
 * requirement_confirmation,这里按开放字符串做可回退映射,不新增 TodoStatus。
 */
export const TODO_PENDING_ACTION_KIND_LABEL: Record<string, string> = {
  planned_human_stage: '等待人工处理',
  blocked: '待解除阻塞',
  requirement_confirmation: '需求确认中',
};

/**
 * 解析待办状态展示文案:仅 pending_action 且命中细分原因时改用细分文案,
 * 未知 kind 回退 state_reason,再回退既有状态文案。
 */
export function resolveTodoStatusLabel(
  status: TodoStatus,
  pendingActionKind?: string,
  stateReason?: string,
): string {
  if (status === 'pending_action') {
    const kindLabel = pendingActionKind
      ? TODO_PENDING_ACTION_KIND_LABEL[pendingActionKind]
      : undefined;
    if (kindLabel) return kindLabel;
    const reason = stateReason?.trim();
    if (reason) return reason;
  }
  return TODO_STATUS_LABEL[status];
}

/**
 * 解析待办「细分原因」次要信息:state_reason 直显优先,否则 kind 映射,皆空返回空串。
 */
export function resolveTodoStateReason(
  pendingActionKind?: string,
  stateReason?: string,
): string {
  const reason = stateReason?.trim();
  if (reason) return reason;
  if (pendingActionKind) return TODO_PENDING_ACTION_KIND_LABEL[pendingActionKind] ?? '';
  return '';
}

const PRODUCT_TODO_INTERACTION_STATUSES = new Set<TodoStatus>([
  'in_progress',
  'pending_action',
  'interrupted',
]);

/** 历史 Context 互动仅在 Bot 明确等待人工介入时开启。 */
export function canInteractWithTodo(status: TodoStatus): boolean {
  return status === 'pending_action';
}

/** Product 互动在已绑定 Product Collet 的进行、待人工介入、中断状态均可发起。 */
export function canInteractWithProductTodo(status: TodoStatus): boolean {
  return PRODUCT_TODO_INTERACTION_STATUSES.has(status);
}
