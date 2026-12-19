import { fetchJson } from '@avernet/clawweb-shared/web/api/client'
import type { TodoChange, TodoId, TodoItem, TodoMode, TodoPage, TodoPollPolicy, TodoSearch } from '../../shared/approval-todo-admin.js'

const base = '/api/approval/todo-admin'
function post<T>(path: string, body: unknown, signal?: AbortSignal) {
  return fetchJson<T>(`${base}/${path}`, { method: 'POST', body: JSON.stringify(body), signal })
}

export const todoAdmin = {
  async pollPolicy(signal: AbortSignal): Promise<TodoPollPolicy> {
    const policy = await post<TodoPollPolicy>('poll-policy', {}, signal)
    if (typeof policy?.enabled !== 'boolean') throw new Error('审批结果查询方式响应缺少布尔状态')
    return policy
  },
  search: (query: TodoSearch, signal: AbortSignal) => post<TodoPage>('search', query, signal),
  preview: (mode: TodoMode, cardIds: TodoId[], signal: AbortSignal) => post<{ items: TodoItem[] }>('preview', { mode, cardIds }, signal),
  apply: (mode: TodoMode, cardIds: TodoId[], confirmation: '删除' | '补入') => post<{ results: TodoChange[] }>('apply', { mode, cardIds, confirmation }),
}

export function todoError(error: unknown, fallback: string) {
  const failure = error as { status?: number; body?: string } | null
  if (failure?.status === 503) {
    try {
      if (JSON.parse(failure.body ?? '{}').code === 'READY_INDEX_UNAVAILABLE') {
        return '待办索引表未就绪（尚未创建或缺少必要列），暂不能补入待办。此页面不会创建该表；缺流程清理不受影响。'
      }
    } catch { /* The response may not be JSON. */ }
  }
  if (failure?.status === 403) return '没有待办管理权限，请使用管理员账号。'
  if (failure?.status === 401) return '未验证管理员身份。请通过已配置身份验证的宿主登录后重试。'
  return fallback
}
