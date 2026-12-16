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
