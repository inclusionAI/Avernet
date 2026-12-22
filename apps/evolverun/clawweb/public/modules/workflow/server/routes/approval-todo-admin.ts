import { Router, type Request } from 'express'
import { TODO_BATCH_LIMIT, TodoIndexUnavailable, normalizeTodoId, type TodoId, type TodoMode, type TodoPollPolicy, type TodoSearch, type TodoStore } from '../../shared/approval-todo-admin.js'
import type { ApprovalPrincipal } from '../services/approval-workbench.js'
import { approvalOrigins, type ApprovalOriginOptions } from './approval-read-origin.js'
import { invalidateResolvedCache } from './internal/approval-cards.js'

type Audit = { actorId: string; mode: TodoMode; applied: TodoId[]; skipped: TodoId[] }
type Options = ApprovalOriginOptions & {
  /** Only a host that mounts the app-config editor can advertise it. */
  hasAppConfigPage?: boolean
  allowTrustedCrossOrigin?: (request: Request) => boolean
  audit?: (event: Audit) => void
}
class Invalid extends Error {}
type Body = Record<string, unknown>
function fields(input: unknown, allowed: string[]): Body {
  if (!input || typeof input !== 'object' || Array.isArray(input) || Object.keys(input).some(k => !allowed.includes(k))) {
    throw new Invalid('请求字段不正确')
  }
  return input as Body
}
function modeOf(body: Body): TodoMode {
  if (body.mode !== 'orphan' && body.mode !== 'compensate') throw new Invalid('请选择缺流程清理或待办补偿')
  return body.mode
}
function searchOf(input: unknown): TodoSearch {
  const b = fields(input, ['mode', 'beforeId', 'q', 'status', 'from', 'to'])
  const result: TodoSearch = { mode: modeOf(b) }
  if (b.beforeId !== undefined) {
    const id = normalizeTodoId(b.beforeId)
    if (id === null) throw new Invalid('无效的翻页位置')
    result.beforeId = id
  }
  if (b.q !== undefined) {
    if (typeof b.q !== 'string' || b.q.length > 256) throw new Invalid('搜索关键字不能超过 256 个字符')
    result.q = b.q.trim()
  }
  if (b.status !== undefined) {
    if (b.status !== 'approved' && b.status !== 'rejected' && b.status !== 'pending') throw new Invalid('审批状态不正确')
    result.status = b.status
  }
  for (const key of ['from', 'to'] as const) {
    const value = b[key]
    if (value === undefined) continue
    if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < 0) throw new Invalid('请使用有效的 Unix 秒数')
    result[key] = value
  }
  if (result.from !== undefined && result.to !== undefined && result.from >= result.to) throw new Invalid('结束时间必须晚于开始时间')
  return result
}
function idsOf(body: Body): TodoId[] {
  const ids = body.cardIds
  if (!Array.isArray(ids) || ids.length < 1 || ids.length > TODO_BATCH_LIMIT) throw new Invalid(`每次请选择 1 到 ${TODO_BATCH_LIMIT} 张卡`)
  const unique = new Set<TodoId>()
  for (const raw of ids) {
    const id = normalizeTodoId(raw)
    if (id === null || unique.has(id)) throw new Invalid('卡号无效或重复；大卡号请用十进制字符串')
    unique.add(id)
  }
  return [...unique]
}

/** Only mounted on the browser session surface, never on the engine/signed API. */
export function createApprovalTodoAdminRouter(store: TodoStore, resolvePrincipal: (req: Request) => Promise<ApprovalPrincipal | null>, options: Options = {}): Router {
  const origins = approvalOrigins(options, 'approval todo admin')
  // An embedded request's Origin can belong to a different application.
  const [editorOrigin] = options.hasAppConfigPage ? approvalOrigins({ publicBaseUrl: options.publicBaseUrl }) : []
  const configUrl = editorOrigin ? new URL('/app-config', editorOrigin).href : null
  const router = Router()
  function trusted(req: Request) {
    const origin = req.get('origin'), site = req.get('sec-fetch-site')
    if (!origin || !origins.has(origin)) return false
    if (site === undefined || site === 'same-origin') return true
    if (site !== 'same-site' && site !== 'cross-site') return false
    try {
      const allowed = options.allowTrustedCrossOrigin?.(req)
      if (allowed === true) return true
      void Promise.resolve(allowed).catch(() => {})
    } catch { /* a host verification failure is never authorization */ }
    return false
  }
  for (const action of ['search', 'preview', 'apply', 'poll-policy'] as const) {
    router.post(`/${action}`, async (req, res) => {
      res.set('Cache-Control', 'private, no-store')
      if (!trusted(req)) { res.status(403).json({ code: 'FORBIDDEN', message: '请求来源不可信' }); return }
      try {
        const principal = await resolvePrincipal(req)
        if (!principal?.userId.trim()) { res.status(401).json({ code: 'UNAUTHENTICATED', message: '请先登录' }); return }
        if (principal.isAdmin !== true) { res.status(403).json({ code: 'FORBIDDEN', message: '只有管理员可以管理待办' }); return }
        if (!req.is('application/json')) { res.status(415).json({ code: 'INVALID_CONTENT_TYPE', message: '请使用 JSON 提交' }); return }
        if (action === 'poll-policy') {
          fields(req.body, [])
          res.json({ enabled: await store.readPollEnabled(), configUrl } satisfies TodoPollPolicy)
          return
        }
        if (action === 'search') { res.json(await store.search(searchOf(req.body))); return }
        const body = fields(req.body, action === 'apply' ? ['mode', 'cardIds', 'confirmation'] : ['mode', 'cardIds'])
        const mode = modeOf(body), ids = idsOf(body)
        if (action === 'preview') { res.json({ items: await store.preview(mode, ids) }); return }
        if (body.confirmation !== (mode === 'orphan' ? '删除' : '补入')) throw new Invalid('确认文字与当前操作不符')
        const results = await store.apply(mode, ids)
        const applied = results.filter(r => r.outcome === 'applied').map(r => r.cardId)
        const skipped = results.filter(r => r.outcome === 'skipped').map(r => r.cardId)
        if (applied.length) invalidateResolvedCache()
        const event: Audit = { actorId: principal.userId, mode, applied, skipped }
        if (options.audit) {
          try { await options.audit(event) }
          catch { console.warn('[approval-todo-admin] audit sink unavailable', JSON.stringify(event)) }
        } else { console.info('[approval-todo-admin] apply', JSON.stringify(event)) }
        res.json({ results })
      } catch (error) {
        if (error instanceof Invalid) { res.status(400).json({ code: 'INVALID_ARGUMENT', message: error.message }); return }
        if (error instanceof TodoIndexUnavailable) {
          res.status(503).json({ code: 'READY_INDEX_UNAVAILABLE', message: '待办索引表未就绪，不能补偿；不会自动建表。缺流程清理仍可使用。' }); return
        }
        console.error('[approval-todo-admin] request failed', action)
        res.status(503).json({ code: 'UNAVAILABLE', message: action === 'apply' ? '处理结果未确认，请重新查询后核对' : '暂时无法核对数据，请稍后重试' })
      }
    })
  }
  return router
}
