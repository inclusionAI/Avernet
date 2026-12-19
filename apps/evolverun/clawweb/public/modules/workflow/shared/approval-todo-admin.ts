/** Browser/admin contract. All timestamps are Unix seconds; `to` is exclusive. */
export type TodoMode = 'orphan' | 'compensate'
/** JSON has no bigint type. IDs above the safe integer range travel as decimal strings. */
export type TodoId = number | string
export function normalizeTodoId(value: unknown): TodoId | null {
  if (typeof value === 'number') return Number.isSafeInteger(value) && value > 0 ? value : null
  if (typeof value !== 'string' || !/^[1-9]\d{0,18}$/.test(value) ||
    (value.length === 19 && value > '9223372036854775807')) return null
  const n = Number(value)
  return Number.isSafeInteger(n) ? n : value
}
export type TodoSearch = {
  mode: TodoMode
  beforeId?: TodoId
  q?: string
  status?: 'approved' | 'rejected' | 'pending'
  from?: number
  to?: number
}
export type TodoItem = {
  cardId: TodoId
  flowId: string
  workflowId: string
  workflowTitle: string
  status: string
  resolvedAt: number | null
  originBotId: string | null
}
export type TodoPage = { items: TodoItem[]; nextBeforeId: TodoId | null }
/** Saved global setting, not a report of which instances have refreshed. */
export type TodoPollPolicy = { enabled: boolean; configUrl: string | null }
export type TodoChange = { cardId: TodoId; outcome: 'applied' | 'skipped'; reason: string }
export interface TodoStore {
  readPollEnabled(): Promise<boolean>
  search(input: TodoSearch): Promise<TodoPage>
  preview(mode: TodoMode, ids: TodoId[]): Promise<TodoItem[]>
  apply(mode: TodoMode, ids: TodoId[]): Promise<TodoChange[]>
}
export const TODO_BATCH_LIMIT = 50
export class TodoIndexUnavailable extends Error {
  constructor(message = '待办索引表不存在') { super(message); this.name = 'TodoIndexUnavailable' }
}
