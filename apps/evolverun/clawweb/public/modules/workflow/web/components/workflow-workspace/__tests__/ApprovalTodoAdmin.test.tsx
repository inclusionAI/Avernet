import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import type { TodoId, TodoItem, TodoSearch } from '../../../../shared/approval-todo-admin.js'
import { deferred } from '../../../test/deferred'
import ApprovalTodoAdmin from '../ApprovalTodoAdmin'

const item = (cardId: TodoId): TodoItem => ({ cardId, workflowId: 'expenses', workflowTitle: `费用审批 ${cardId}`, flowId: `flow-${cardId}`, status: 'approved', resolvedAt: 1785542400, originBotId: null })
const json = (value: unknown, status = 200) => Response.json(value, { status })
const page = (ids: TodoId[], nextBeforeId: TodoId | null = null) => json({ items: ids.map(item), nextBeforeId })
const prefix = '/api/approval/todo-admin/'
type Body = TodoSearch & { cardIds: TodoId[]; confirmation: string }
function setup(route: (op: string, body: Body) => Response | Promise<Response>) {
  const calls: Array<{ path: string; body: Body }> = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    expect(url.startsWith(prefix)).toBe(true)
    expect(init.method).toBe('POST')
    expect(new Headers(init.headers).get('content-type')).toBe('application/json')
    const body = JSON.parse(String(init.body)) as Body
    calls.push({ path: url, body })
    return route(url.slice(prefix.length), body)
  }))
  render(<ApprovalTodoAdmin />)
  return (op: string) => calls.filter(call => call.path === prefix + op).map(call => call.body)
}
const click = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }))
const rowAction = (id: TodoId, name: string) => fireEvent.click(within(screen.getByRole('button', { name: `#${id}` }).closest('tr')!).getByRole('button', { name }))
afterEach(() => vi.unstubAllGlobals())

it('previews the checked batch but applies only reviewed eligible rows once, with explicit deletion text', async () => {
  const applied = deferred<Response>()
  const bodies = setup(op => op === 'apply' ? applied.promise : op === 'preview'
    ? json({ items: [item(7), item(9), item(999)] }) : page([9, 8, 7]))
  fireEvent.click(await screen.findByRole('checkbox', { name: /选择本页/ }))
  click('预览删除（3）')
  const dialog = await screen.findByRole('dialog', { name: '预览删除原审批卡' })
  expect(bodies('preview')).toEqual([{ mode: 'orphan', cardIds: [9, 8, 7] }])
  expect(dialog).toHaveTextContent('仍符合条件 2 张')
  expect(dialog).toHaveTextContent('#7'); expect(dialog).toHaveTextContent('#9')
  expect(dialog).not.toHaveTextContent('#8'); expect(dialog).not.toHaveTextContent('#999')
  const submit = within(dialog).getByRole('button', { name: '确认删除' })
  fireEvent.change(within(dialog).getByRole('textbox'), { target: { value: '删' } })
  expect(submit).toBeDisabled(); expect(bodies('apply')).toEqual([])
  fireEvent.change(within(dialog).getByRole('textbox'), { target: { value: '删除' } })
  fireEvent.click(submit); fireEvent.click(submit)
  expect(submit).toBeDisabled()
  expect(bodies('apply')).toEqual([{ mode: 'orphan', cardIds: [7, 9], confirmation: '删除' }])
  await act(async () => applied.resolve(json({ results: [{ cardId: 7, outcome: 'applied', reason: 'orphan_deleted' }, { cardId: 9, outcome: 'skipped', reason: 'not_eligible' }] })))
  const result = await screen.findByRole('dialog', { name: '操作结果' })
  expect(result).toHaveTextContent('删除 1 张，跳过 1 张')
  expect(result).toHaveTextContent('已删除原审批卡'); expect(result).toHaveTextContent('已不符合处理条件')
  click('返回列表'); click(/本次会话操作记录/)
  expect(screen.getByRole('dialog')).toHaveTextContent('删除 1 张，跳过 1 张')
  expect(bodies('search')).toHaveLength(2)
})

it('sends exact card-id and Beijing day filters; a single-row compensation never includes other checked cards', async () => {
  const calls = setup((op, body) => op === 'search' ? page([4, 3]) : op === 'preview' ? json({ items: body.cardIds.map(item) })
    : json({ results: [{ cardId: 3, outcome: 'applied', reason: 'index_inserted' }] }))
  click('待办补偿')
  expect(screen.getByText('仅补入索引；是否推进取决于消费端，不会在这里重跑。')).toBeVisible()
  fireEvent.change(screen.getByLabelText('决议日期（北京时间）'), { target: { value: '2026-12-15' } })
  fireEvent.change(screen.getByLabelText('审批状态'), { target: { value: 'approved' } })
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: ' #3 ' } })
  const from = Date.parse('2026-12-15T00:00:00+08:00') / 1000
  await waitFor(() => expect(calls('search').at(-1)).toEqual({ mode: 'compensate', q: '3', status: 'approved', from, to: from + 86400 }))
  click('清空条件')
  fireEvent.click(await screen.findByRole('checkbox', { name: '选择卡 4' }))
  rowAction(3, '预览补入'); await screen.findByRole('dialog', { name: '预览补入待办清单' })
  expect(calls('preview')).toEqual([{ mode: 'compensate', cardIds: [3] }])
  click('确认补入'); expect(await screen.findByRole('dialog', { name: '操作结果' })).toHaveTextContent('已补入待办索引')
  expect(calls('apply')).toEqual([{ mode: 'compensate', cardIds: [3], confirmation: '补入' }])
})

it.each(['filter', 'tab', 'selection'] as const)('discards pending previews when the %s changes', async change => {
  const pending = deferred<Response>()
  const calls = setup((op, body) => op === 'search' ? page(body.q || body.mode === 'compensate' ? [4] : [8, 4]) : pending.promise)
  await screen.findByLabelText('选择卡 8'); rowAction(8, '预览删除')
  if (change === 'filter') fireEvent.change(screen.getByRole('searchbox'), { target: { value: '4' } })
  if (change === 'tab') click('待办补偿')
  if (change === 'selection') fireEvent.click(screen.getByLabelText('选择卡 4'))
  await act(async () => pending.resolve(change === 'tab' ? json({}, 500) : json({ items: [item(8)] })))
  await screen.findByLabelText('选择卡 4')
  expect(screen.queryByRole('dialog')).toBeNull(); expect(screen.queryByRole('alert')).toBeNull()
  expect(calls('apply')).toEqual([])
})

it('limits a selection to 50, never submits an empty preview and clears selection on cursor changes', async () => {
  const ids = Array.from({ length: 51 }, (_, i) => 100 - i)
  const calls = setup((op, body) => op === 'preview' ? json({ items: [] }) : body.beforeId === 50 ? page([], 10) : body.beforeId === 10 ? page([1]) : page(ids, 50))
  fireEvent.click(await screen.findByRole('checkbox', { name: /选择本页/ }))
  expect(screen.getByRole('checkbox', { name: '选择卡 50' })).toBeDisabled()
  click('预览删除（50）'); const dialog = await screen.findByRole('dialog')
  expect(calls('preview')[0].cardIds).toEqual(ids.slice(0, 50)); expect(within(dialog).getByRole('button', { name: '确认删除' })).toBeDisabled()
  click('取消'); click('下一页'); expect(await screen.findByText('本次核对没有匹配，可继续下一页')).toBeVisible()
  click('下一页'); await screen.findByLabelText('选择卡 1')
  expect(calls('search').at(-1)).toEqual({ mode: 'orphan', beforeId: 10 })
  expect(screen.getByLabelText('选择卡 1')).not.toBeChecked()
  click('上一页'); await screen.findByText('本次核对没有匹配，可继续下一页')
  expect(calls('search').at(-1)).toEqual({ mode: 'orphan', beforeId: 50 }); expect(calls('apply')).toEqual([])
})

it('keeps adjacent large card IDs and the server cursor distinct end to end', async () => {
  const first = '9007199254740996', second = '9007199254740997', cursor = '9007199254740993'
  const calls = setup((op, body) => op === 'search' ? (body.beforeId ? page([2]) : page([first, second], cursor))
    : op === 'preview' ? json({ items: body.cardIds.map(item) }) : json({ results: [{ cardId: second, outcome: 'applied', reason: 'index_inserted' }] }))
  click('待办补偿')
  fireEvent.click(await screen.findByLabelText(`选择卡 ${second}`))
  expect(screen.getByLabelText(`选择卡 ${first}`)).not.toBeChecked()
  click('预览补入（1）')
  const dialog = await screen.findByRole('dialog')
  expect(dialog).toHaveTextContent(`#${second}`); expect(dialog).not.toHaveTextContent(first)
  expect(calls('preview')).toEqual([{ mode: 'compensate', cardIds: [second] }])
  click('确认补入'); await screen.findByRole('dialog', { name: '操作结果' })
  expect(calls('apply')).toEqual([{ mode: 'compensate', cardIds: [second], confirmation: '补入' }])
  click('返回列表'); await screen.findByLabelText(`选择卡 ${first}`); click('下一页'); await screen.findByLabelText('选择卡 2')
  expect(calls('search').at(-1)).toEqual({ mode: 'compensate', beforeId: cursor })
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: `#${second}` } })
  await waitFor(() => expect(calls('search').at(-1)).toEqual({ mode: 'compensate', q: second }))
})

it('exposes no candidates or write actions when the host has no verified session', async () => {
  const calls = setup(() => json({ code: 'UNAUTHENTICATED' }, 401))
  expect(await screen.findByRole('alert')).toHaveTextContent('未验证管理员身份')
  expect(screen.queryByRole('checkbox')).toBeNull(); expect(screen.queryByRole('button', { name: '预览删除' })).toBeNull()
  expect(calls('apply')).toEqual([])
})

it('ignores a late search error and distinguishes an unavailable compensation target from an empty page', async () => {
  const stale = deferred<Response>()
  const calls = setup((_, body) => body.q ? stale.promise : body.mode === 'compensate' ? json({ code: 'READY_INDEX_UNAVAILABLE' }, 503) : page([3]))
  await screen.findByLabelText('选择卡 3')
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'lost' } })
  await waitFor(() => expect(calls('search').at(-1)?.q).toBe('lost'))
  click('待办补偿'); expect(await screen.findByRole('alert')).toHaveTextContent('此页面不会创建该表；缺流程清理不受影响')
  click('缺流程清理'); await screen.findByLabelText('选择卡 3')
  await act(async () => stale.resolve(json({}, 500)))
  expect(screen.queryByRole('alert')).toBeNull(); expect(screen.getByLabelText('选择卡 3')).toBeEnabled()
})

it('consumes a failed apply attempt, re-reads the page and does not record unconfirmed changes', async () => {
  const calls = setup(op => op === 'search' ? page([3]) : op === 'preview' ? json({ items: [item(3)] }) : json({}, 503))
  click('待办补偿'); await screen.findByLabelText('选择卡 3'); rowAction(3, '预览补入')
  await screen.findByRole('dialog'); click('确认补入')
  expect(await screen.findByRole('alert')).toHaveTextContent('无法确认提交结果')
  expect(screen.queryByRole('dialog')).toBeNull()
  await screen.findByLabelText('选择卡 3'); expect(calls('apply')).toHaveLength(1)
  click(/本次会话操作记录/); expect(screen.getByRole('dialog')).toHaveTextContent('还没有操作记录')
})

const policyTab = '审批结果查询方式'
function openPolicy() {
  click(policyTab)
  return screen.getByRole('region', { name: policyTab })
}

// Inspect every fetch, including attempts outside todo-admin that the route mock rejects.
function expectOnlyPolicyReads(since: number, count: number) {
  const requests = vi.mocked(fetch).mock.calls.slice(since)
  expect(requests).toHaveLength(count)
  for (const [url, init] of requests) {
    expect(url).toBe(prefix + 'poll-policy')
    expect(init).toMatchObject({ method: 'POST', body: '{}', cache: 'no-store' })
    expect(new Headers(init?.headers).get('content-type')).toBe('application/json')
  }
}

it.each([
  { enabled: true, state: '开启', method: '待办清单', configUrl: 'https://workflow.example/app-config' },
  { enabled: false, state: '关闭', method: '原查询', configUrl: 'http://workflow.example:8080/app-config' },
])('reads the saved $state policy only on its tab and links to the service rather than the embedding origin', async ({ enabled, state, method, configUrl }) => {
  vi.stubGlobal('parent', { get location() { throw new DOMException('Cross-origin frame', 'SecurityError') } })
  const calls = setup((op, body) => op === 'poll-policy' ? json({ enabled, configUrl }) : page(body.mode === 'orphan' ? [7] : [8]))
  await screen.findByLabelText('选择卡 7')
  click('待办补偿'); await screen.findByLabelText('选择卡 8')
  expect(calls('search')).toEqual([{ mode: 'orphan' }, { mode: 'compensate' }])
  expect(fetch).toHaveBeenCalledTimes(2)
  expect(screen.queryByRole('region', { name: policyTab })).not.toBeInTheDocument()

  const region = openPolicy()
  await waitFor(() => expect(region).toHaveTextContent(`全局已保存：${state}`))
  expect(region).toBeVisible()
  expect(region).not.toHaveTextContent(`全局已保存：${enabled ? '关闭' : '开启'}`)
  expect(region).toHaveTextContent(method)
  expect(region).toHaveTextContent('不代表所有实例都已生效')
  const controls = within(region)
  for (const role of ['switch', 'checkbox', 'radio', 'combobox', 'textbox', 'spinbutton']) {
    expect(controls.queryByRole(role)).not.toBeInTheDocument()
  }
  expect(controls.queryByRole('button', { name: /保存|编辑|切换|启用|停用|开启|关闭|修改|提交/ })).not.toBeInTheDocument()
  const link = controls.getByRole('link') as HTMLAnchorElement
  expect(new URL(configUrl).origin).not.toBe(window.location.origin)
  expect(link).toBeVisible()
  expect(link).toHaveAttribute('href', configUrl)
  expect(link).toHaveAttribute('target', '_blank')
  expect(link.relList.contains('noopener')).toBe(true)
  expect(link.relList.contains('noreferrer')).toBe(true)
  expectOnlyPolicyReads(2, 1)
})

it.each([
  { reason: 'relative path', fields: { configUrl: '/app-config' } },
  { reason: 'malformed absolute URL', fields: { configUrl: 'https:///workflow.example/app-config' } },
  { reason: 'scheme-relative URL', fields: { configUrl: '//workflow.example/app-config' } },
  { reason: 'legacy relative configPath', fields: { configPath: '/app-config' } },
  { reason: 'canonical URL in legacy configPath', fields: { configPath: 'https://workflow.example/app-config' } },
  { reason: 'credentials', fields: { configUrl: 'https://user:pass@workflow.example/app-config' } },
  { reason: 'query', fields: { configUrl: 'https://workflow.example/app-config?edit=true' } },
  { reason: 'fragment', fields: { configUrl: 'https://workflow.example/app-config#edit' } },
  { reason: 'another path', fields: { configUrl: 'https://workflow.example/admin/app-config' } },
  { reason: 'trailing slash', fields: { configUrl: 'https://workflow.example/app-config/' } },
  { reason: 'non-HTTP scheme', fields: { configUrl: 'ftp://workflow.example/app-config' } },
  { reason: 'no editor', fields: { configUrl: null } },
])('shows the saved policy without a configuration link for $reason', async ({ fields }) => {
  setup(op => op === 'search' ? page([7]) : json({ enabled: true, ...fields }))
  await screen.findByLabelText('选择卡 7')
  const region = openPolicy()
  await waitFor(() => expect(region).toHaveTextContent('全局已保存：开启'))
  expect(within(region).queryByRole('link')).not.toBeInTheDocument()
  expectOnlyPolicyReads(1, 1)
})

it.each([
  { reason: 'HTTP failure', failure: () => json({ code: 'UNAVAILABLE' }, 503) },
  { reason: 'missing enabled', failure: () => json({ configUrl: null }) },
  { reason: 'string enabled', failure: () => json({ enabled: 'false', configUrl: null }) },
  { reason: 'null enabled', failure: () => json({ enabled: null, configUrl: null }) },
])('reports unknown, not off, on $reason; retry only rereads the policy', async ({ failure }) => {
  let attempts = 0
  setup(op => op === 'search' ? page([7]) : ++attempts === 1 ? failure() : json({ enabled: false, configUrl: null }))
  await screen.findByLabelText('选择卡 7')
  const region = openPolicy()
  const retry = await within(region).findByRole('button', { name: '重试' })
  expect(region).toHaveTextContent('状态未知')
  expect(region).not.toHaveTextContent(/全局已保存：[开关]/)
  expectOnlyPolicyReads(1, 1)
  fireEvent.click(retry)
  await waitFor(() => expect(region).toHaveTextContent('全局已保存：关闭'))
  expect(region).not.toHaveTextContent('状态未知')
  expectOnlyPolicyReads(1, 2)
})

it('keeps a policy failure out of both candidate queues', async () => {
  const calls = setup((op, body) => op === 'poll-policy' ? json({}, 503) : page(body.mode === 'orphan' ? [7] : [8]))
  await screen.findByLabelText('选择卡 7')
  const region = openPolicy()
  await waitFor(() => expect(region).toHaveTextContent('状态未知'))
  for (const [tab, id, action] of [['待办补偿', 8, '预览补入'], ['缺流程清理', 7, '预览删除']] as const) {
    click(tab)
    const row = (await screen.findByRole('button', { name: `#${id}` })).closest('tr')!
    expect(within(row).getByRole('button', { name: action })).toBeEnabled()
    expect(screen.queryByText(/状态未知/)).not.toBeInTheDocument()
  }
  expect(calls('search')).toEqual([{ mode: 'orphan' }, { mode: 'compensate' }, { mode: 'orphan' }])
  expect(calls('poll-policy')).toEqual([{}])
  expect(fetch).toHaveBeenCalledTimes(4)
})

it('refreshes a saved off policy on demand and replaces it with the newly saved on policy', async () => {
  const refreshed = deferred<Response>()
  let reads = 0
  setup(op => op === 'search' ? page([7]) : ++reads === 1
    ? json({ enabled: false, configUrl: 'https://workflow.example/app-config' }) : refreshed.promise)
  await screen.findByLabelText('选择卡 7')
  vi.useFakeTimers()
  try {
    const panel = within(openPolicy())
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(panel.getByText('全局已保存：关闭')).toBeVisible()
    await act(async () => { await vi.advanceTimersByTimeAsync(10 * 60_000) })
    expectOnlyPolicyReads(1, 1)

    const refresh = panel.getByRole('button', { name: '刷新状态' })
    fireEvent.click(refresh)
    expect(refresh).toBeDisabled()
    expect(panel.queryByText('全局已保存：关闭')).not.toBeInTheDocument()
    await act(async () => refreshed.resolve(json({ enabled: true, configUrl: null })))
    expect(panel.getByText('全局已保存：开启')).toBeVisible()
    expect(panel.queryByRole('link')).not.toBeInTheDocument()
    expect(refresh).toBeEnabled()
    expectOnlyPolicyReads(1, 2)
  } finally { vi.useRealTimers() }
})
