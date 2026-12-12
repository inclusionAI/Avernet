import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { downloadLocalBlob } from '../../../utils/download-local-blob'
import ApprovalWorkbench from '../ApprovalWorkbench'
import type { ApprovalItem } from '../ApprovalWorkbenchFields'
import { createApprovalWorkbook } from '../approval-workbook'

vi.mock('../../../utils/download-local-blob', () => ({ downloadLocalBlob: vi.fn(() => true) }))
vi.mock('../approval-workbook', async importOriginal => ({
  ...await importOriginal<typeof import('../approval-workbook')>(), createApprovalWorkbook: vi.fn(),
}))

const item: ApprovalItem = {
  cardId: 1, flowId: 'flow-1', nodeId: 'review', workflowId: 'expense', workflowTitle: '费用审批',
  message: '已核对发票', approverIds: ['00123'], approverNames: ['张三'],
  notificationIds: ['00456'], notificationNames: ['李四'], paramsJson: null, inputJson: null,
  status: 'approved', personalStatus: null, taskStatus: 'approved', canAct: false,
  createdAt: '2026-11-02T00:00:00.000Z', approvalUrl: '/approval/1',
}
const second = { ...item, cardId: 2, workflowTitle: '差旅审批', message: '已核对行程' }
const workbook = new Blob(['mock workbook'])

function page(params: URLSearchParams, items = [item], nextCursor: string | null = null) {
  return Response.json({ items, nextCursor, scope: params.get('scope'), role: params.get('role') })
}
function mockSearch(handler: (params: URLSearchParams, init: RequestInit) => unknown) {
  const requests: Array<{params: URLSearchParams; signal: AbortSignal | null | undefined}> = []
  const fetcher = vi.fn(async (url: string, init: RequestInit) => {
    const {searchParams} = new URL(url, window.location.origin)
    requests.push({params: searchParams, signal: init.signal})
    return handler(searchParams, init)
  })
  vi.stubGlobal('fetch', fetcher)
  return { fetcher, exports: () => requests.filter(({params}) => params.get('limit') === '100') }
}
async function exportButton() {
  const button = screen.getByRole('button', {name: '导出 Excel'})
  await waitFor(() => expect(button).toBeEnabled())
  return button
}
afterEach(() => {
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

it('only offers export in 已办 and follows all cursors with the applied filters, not the current page or drafts', async () => {
  vi.mocked(createApprovalWorkbook).mockResolvedValue(workbook)
  const { fetcher, exports } = mockSearch(params => {
    const limit = params.get('limit')
    if (limit === '100') return params.has('cursor') ? page(params, [second]) : page(params, [item], '+/export')
    return params.has('cursor') ? page(params, [second]) : page(params, [item], 'list-page')
  })
  render(<ApprovalWorkbench isAdmin userId="00001" />)
  await screen.findByText('费用审批')
  expect(screen.queryByRole('button', {name: '导出 Excel'})).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', {name: '已办'}))
  fireEvent.click(screen.getByRole('button', {name: '通知人是我'}))
  fireEvent.click(screen.getByRole('button', {name: '启用管理员'}))
  fireEvent.change(screen.getByLabelText('通知人工号'), {target: {value: '00456'}})
  fireEvent.change(screen.getByLabelText('工作流 ID'), {target: {value: ' expense '}})
  fireEvent.change(screen.getByLabelText('工作流输入'), {target: {value: ' 研发 & 差旅 '}})
  fireEvent.change(screen.getByLabelText('创建日期从'), {target: {value: '2026-11-01'}})
  fireEvent.change(screen.getByLabelText('创建日期至'), {target: {value: '2026-11-30'}})
  fireEvent.change(screen.getByLabelText('任务结果'), {target: {value: 'approved'}})
  fireEvent.click(screen.getByRole('button', {name: '查询'}))
  await waitFor(() => expect(screen.getByRole('button', {name: '下一页'})).toBeEnabled())
  fireEvent.click(screen.getByRole('button', {name: '下一页'}))
  await screen.findByText('差旅审批')
  fireEvent.change(screen.getByLabelText('工作流输入'), {target: {value: '未提交'}})
  fireEvent.click(await exportButton())
  await waitFor(() => expect(downloadLocalBlob).toHaveBeenCalledWith(workbook, '已办审批.xlsx'))

  const expected = {
    role: 'notifier', personalStatus: 'approved', limit: '100', empId: '00456', workflowId: 'expense',
    inputKeyword: '研发 & 差旅', createdFrom: String(new Date('2026-11-01T00:00:00').getTime() / 1000),
    createdTo: String(new Date('2026-12-01T00:00:00').getTime() / 1000),
  }
  expect(exports().map(({params}) => Object.fromEntries(params))).toEqual([expected, {...expected, cursor: '+/export'}])
  expect(createApprovalWorkbook).toHaveBeenCalledWith([
    ['费用审批', 'expense', '已核对发票', null, null, '张三 (00123)', '李四 (00456)', expect.any(String), '任务已通过'],
    ['差旅审批', 'expense', '已核对行程', null, null, '张三 (00123)', '李四 (00456)', expect.any(String), '任务已通过'],
  ], 'notifier')
  expect(fetcher.mock.calls.every(([url]) => url.startsWith('/api/approval/search?'))).toBe(true)
})

it('disables export when 已办 has no matching data', async () => {
  mockSearch(params => page(params, []))
  render(<ApprovalWorkbench isAdmin={false} />)
  fireEvent.click(screen.getByRole('button', {name: '已办'}))
  await screen.findByText('当前没有符合条件的审批')
  expect(screen.getByRole('button', {name: '导出 Excel'})).toBeDisabled()
})

it('reports an authorization error on a later page and never downloads partial results', async () => {
  const {exports} = mockSearch(params => {
    if (params.get('limit') !== '100') return page(params)
    if (!params.has('cursor')) return page(params, [item], 'next')
    return Response.json({message: '无权查询'}, {status: 403})
  })
  render(<ApprovalWorkbench isAdmin />)
  fireEvent.click(screen.getByRole('button', {name: '已办'}))
  fireEvent.click(screen.getByRole('button', {name: '启用管理员'}))
  fireEvent.click(await exportButton())
  expect(await screen.findByRole('alert')).toHaveTextContent('导出失败：无权查询')
  expect(exports().map(({params}) => params.get('scope'))).toEqual(['all', 'all'])
  expect(createApprovalWorkbook).not.toHaveBeenCalled()
  expect(downloadLocalBlob).not.toHaveBeenCalled()
  expect(await exportButton()).toBeEnabled()
})

it('cancels an in-flight export when changing roles, even if fetch resolves after cancellation', async () => {
  let finish!: (res: ReturnType<typeof page>) => void
  const delayed = new Promise<ReturnType<typeof page>>(resolve => { finish = resolve })
  const {exports} = mockSearch(params => params.get('limit') === '100' ? delayed : page(params))
  render(<ApprovalWorkbench isAdmin={false} />)
  fireEvent.click(screen.getByRole('button', {name: '已办'}))
  fireEvent.click(await exportButton())
  expect(screen.getByRole('button', {name: '正在导出…'})).toBeDisabled()
  fireEvent.click(screen.getByRole('button', {name: '通知人是我'}))
  expect(exports()[0].signal?.aborted).toBe(true)
  await act(async () => finish(page(exports()[0].params)))
  await exportButton()
  expect(createApprovalWorkbook).not.toHaveBeenCalled()
  expect(downloadLocalBlob).not.toHaveBeenCalled()
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})

it('asks for narrower filters if the export would have more than 1,000 records', async () => {
  const hundred = Array.from({length: 100}, (_, index) => ({...item, cardId: index + 1}))
  const {exports} = mockSearch(params => params.get('limit') === '100'
    ? page(params, hundred, String(Number(params.get('cursor')) + 1))
    : page(params))
  render(<ApprovalWorkbench isAdmin={false} />)
  fireEvent.click(screen.getByRole('button', {name: '已办'}))
  fireEvent.click(await exportButton())
  expect(await screen.findByRole('alert')).toHaveTextContent('结果超过 1000 条，请缩小筛选范围后重试')
  expect(exports()).toHaveLength(10)
  expect(downloadLocalBlob).not.toHaveBeenCalled()
})

it('rejects an oversized workbook before writing it instead of downloading a partial file', async () => {
  const snapshot = JSON.stringify({description: 'x'.repeat(40_000)})
  const rows = Array.from({length: 100}, (_, index) => ({...item, cardId: index + 1, paramsJson: snapshot, inputJson: snapshot}))
  mockSearch(params => params.get('limit') === '100' ? page(params, rows) : page(params))
  render(<ApprovalWorkbench isAdmin={false} />)
  fireEvent.click(screen.getByRole('button', {name: '已办'}))
  fireEvent.click(await exportButton())
  expect(await screen.findByRole('alert')).toHaveTextContent('结果内容过大，请缩小筛选范围后重试')
  expect(createApprovalWorkbook).not.toHaveBeenCalled()
  expect(downloadLocalBlob).not.toHaveBeenCalled()
})

it('rejects a repeated cursor instead of exporting duplicate rows or retrying indefinitely', async () => {
  const {exports} = mockSearch(params => params.get('limit') === '100' ? page(params, [item], 'repeated') : page(params))
  render(<ApprovalWorkbench isAdmin={false} />)
  fireEvent.click(screen.getByRole('button', {name: '已办'}))
  fireEvent.click(await exportButton())
  expect(await screen.findByRole('alert')).toHaveTextContent('分页结果异常，请重试')
  expect(exports()).toHaveLength(2)
  expect(downloadLocalBlob).not.toHaveBeenCalled()
})

it('cancels an oversized response stream before attempting to parse it as JSON', async () => {
  const cancel = vi.fn()
  const body = new ReadableStream<Uint8Array>({
    start(controller) { controller.enqueue(new Uint8Array(16 * 1024 * 1024 + 1)) },
    cancel,
  })
  mockSearch(params => params.get('limit') === '100' ? new Response(body) : page(params))
  render(<ApprovalWorkbench isAdmin={false} />)
  fireEvent.click(screen.getByRole('button', {name: '已办'}))
  fireEvent.click(await exportButton())
  expect(await screen.findByRole('alert')).toHaveTextContent('结果内容过大，请缩小筛选范围后重试')
  expect(cancel).toHaveBeenCalledOnce()
  expect(createApprovalWorkbook).not.toHaveBeenCalled()
  expect(downloadLocalBlob).not.toHaveBeenCalled()
})

it('does not download a workbook that finishes writing after admin scope changes', async () => {
  let finish!: (result: Blob) => void
  vi.mocked(createApprovalWorkbook).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  mockSearch(params => page(params))
  render(<ApprovalWorkbench isAdmin />)
  fireEvent.click(screen.getByRole('button', {name: '已办'}))
  fireEvent.click(screen.getByRole('button', {name: '启用管理员'}))
  fireEvent.click(await exportButton())
  await waitFor(() => expect(createApprovalWorkbook).toHaveBeenCalledOnce())
  fireEvent.click(screen.getByRole('button', {name: '关闭管理员'}))
  await act(async () => finish(workbook))
  await exportButton()
  expect(downloadLocalBlob).not.toHaveBeenCalled()
})
