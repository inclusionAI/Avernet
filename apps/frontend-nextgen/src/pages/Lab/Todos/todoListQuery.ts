import type { TodoStatus } from '@/domain/todos/models';
import { TODO_STATUS_VALUES } from '@/domain/todos/status';

export const DEFAULT_TODO_PAGE = 1;
export const DEFAULT_TODO_PAGE_SIZE = 10;
export const TODO_PAGE_SIZE_OPTIONS = [10, 20, 50] as const;

const TODO_STATUSES = new Set<TodoStatus>(TODO_STATUS_VALUES);
const TODO_PAGE_SIZES = new Set<number>(TODO_PAGE_SIZE_OPTIONS);

export interface TodoListRouteState {
  page: number;
  pageSize: number;
  keyword: string;
  status?: TodoStatus;
  executorFilter?: string;
  relatedUserId?: string;
}

function positiveInteger(value: string | null, fallback: number): number {
  if (!value || !/^\d+$/.test(value)) return fallback;
  const parsed = Number(value);
  return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : fallback;
}

function optionalValue(value: string | null): string | undefined {
  const trimmed = value?.trim();
  return trimmed || undefined;
}

/** 每页条数只接受支持列表内的档位；其余值（含非数字、越界值）回退到默认值。 */
function todoPageSize(value: string | null, fallback: number): number {
  const parsed = positiveInteger(value, fallback);
  return TODO_PAGE_SIZES.has(parsed) ? parsed : fallback;
}

export function isTodoExecutorFilter(value: string | undefined): value is string {
  if (!value) return false;
  const separator = value.indexOf(':');
  if (separator <= 0 || separator === value.length - 1) return false;
  const type = value.slice(0, separator);
  return type === 'bot' || type === 'bot_team';
}

export function readTodoListRouteState(search: string | undefined): TodoListRouteState {
  const params = new URLSearchParams(search ?? '');
  const statusValue = optionalValue(params.get('status'));
  const executorValue = optionalValue(params.get('executor'));

  return {
    page: positiveInteger(params.get('page'), DEFAULT_TODO_PAGE),
    pageSize: todoPageSize(params.get('page_size'), DEFAULT_TODO_PAGE_SIZE),
    keyword: params.get('keyword') ?? '',
    status: statusValue && TODO_STATUSES.has(statusValue as TodoStatus)
      ? (statusValue as TodoStatus)
      : undefined,
    executorFilter: isTodoExecutorFilter(executorValue) ? executorValue : undefined,
    relatedUserId: optionalValue(params.get('related_user_id')),
  };
}

export function todoListRouteSearch(state: TodoListRouteState): string {
  const params = new URLSearchParams();
  const keyword = state.keyword.trim();
  if (keyword) params.set('keyword', keyword);
  if (state.status) params.set('status', state.status);
  if (isTodoExecutorFilter(state.executorFilter)) params.set('executor', state.executorFilter);
  if (state.relatedUserId) params.set('related_user_id', state.relatedUserId);
  if (state.page !== DEFAULT_TODO_PAGE) params.set('page', String(state.page));
  if (state.pageSize !== DEFAULT_TODO_PAGE_SIZE) params.set('page_size', String(state.pageSize));
  const query = params.toString();
  return query ? `?${query}` : '';
}
