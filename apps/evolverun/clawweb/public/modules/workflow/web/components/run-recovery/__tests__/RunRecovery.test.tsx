import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { RecoveryBatch, RecoveryItem, RecoveryPreview } from '../../../types/run-recovery'
import { RunRecoveryEntry } from '../RunRecoveryEntry'

vi.mock('../../../hooks/callback-compensation/useCallbackCompensationIdentity', () => ({
  useCallbackCompensationIdentity: () => ({ actorId: 'operator', scopeKey: 'test', generation: 1 }),
}))

const prefix = '/api/workflows/wf%2Fa/run-recoveries'
const entryName = '批量重跑 / 重试'
const previewId = 'b5cd1add-d845-4180-a0af-ed54ce09a933'
const otherBatchId = '23a51292-f427-4e8e-9b2d-2b68d9b6a7cf'
const exactPath = `/batches/${previewId}`
const notFound = () => Response.json({ code: 'RECOVERY_BATCH_NOT_FOUND' }, { status: 404 })
const ready: RecoveryItem = {
  flowId: 'run-1', completedAt: Date.parse('2026-12-02T07:54:00Z') / 1000,
  nodeId: 'node-a', status: 'ready', detail: null, round: 0, newFlowId: null,
}
const skipped: RecoveryItem = { ...ready, flowId: 'run-2', status: 'skipped', nodeId: null, detail: '有多个失败节点，需单独选择' }
const scope = { mode: 'retry' as const, from: '2026-12-02T06:00:00.000Z', to: '2026-12-02T08:00:00.000Z', maxRounds: 3, intervalSeconds: 300 }
const active: RecoveryBatch = {
  ...scope, batchId: previewId, status: 'running', stopRequested: false, currentRound: 1, nextRoundAt: null,
  items: [{ ...ready, status: 'awaiting', round: 1 }, skipped],
}
let latest: RecoveryBatch | null
let allowed: boolean
let preview: RecoveryPreview
let previewError: number | null
let createResponse: (() => Response | Promise<Response>) | null
let exactResponse: (() => Response) | null
let latestError: number | null
let network: ReturnType<typeof vi.fn>

function setup() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const user = userEvent.setup()
  render(<QueryClientProvider client={client}><MemoryRouter><RunRecoveryEntry workflowId="wf/a" title="测试工作流" /></MemoryRouter></QueryClientProvider>)
  return user
}

async function open(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('button', { name: entryName }))
  return within(await screen.findByRole('dialog', { name: entryName }))
}

const matching = (suffix: string) => network.mock.calls.filter(([url]) => url === prefix + suffix)
async function confirm(user: ReturnType<typeof userEvent.setup>, dialog: ReturnType<typeof within>) {
  await user.click(await dialog.findByRole('button', { name: '预览失败运行' }))
  await dialog.findByText('有多个失败节点，需单独选择')
  await user.click(dialog.getByRole('button', { name: '下一步：确认发送' }))
  await user.click(dialog.getByRole('checkbox'))
  await user.click(dialog.getByRole('button', { name: '确认并启动' }))
}

function setDateRange(dialog: ReturnType<typeof within>) {
  fireEvent.change(dialog.getByLabelText('开始时间'), { target: { value: '2026-12-02T14:00' } })
  fireEvent.change(dialog.getByLabelText('结束时间'), { target: { value: '2026-12-02T16:00' } })
}

beforeEach(() => {
  sessionStorage.clear()
  latest = null
  allowed = true
  preview = { previewId, expiresAt: Date.now() + 60_000, items: [ready, skipped] }
  previewError = latestError = null
  createResponse = exactResponse = null
  network = vi.fn(async (url: string, init: RequestInit) => {
    if (url === prefix + '/capabilities') return Response.json({ allowed })
    if (url === prefix + '/batches/latest') {
      return latestError ? new Response('<html>private transport detail</html>', { status: latestError }) : Response.json(latest)
    }
    if (url === prefix + '/preview' && init.method === 'POST') {
      return previewError ? new Response('private transport detail', { status: previewError }) : Response.json(preview)
    }
    if (url === prefix + '/batches' && init.method === 'POST') {
      if (createResponse) return createResponse()
      latest = active
      return Response.json(latest)
    }
    if (latest && url === `${prefix}/batches/${latest.batchId}/stop` && init.method === 'POST') {
      latest = { ...latest, stopRequested: true }
      return Response.json(latest)
    }
    if (url === prefix + exactPath && exactResponse) return exactResponse()
    if (latest && url === `${prefix}/batches/${latest.batchId}`) return Response.json(latest)
    if (url === prefix + exactPath) return notFound()
    throw new Error(`Unexpected fetch: ${url}`)
  })
  vi.stubGlobal('fetch', network)
})
afterEach(() => vi.unstubAllGlobals())

describe('workflow batch recovery with local HTTP fixtures', () => {
  it('does not render an entry or read batches if the server denies capabilities', async () => {
    allowed = false
    await act(async () => { setup() })
    expect(screen.queryByRole('button', { name: entryName })).not.toBeInTheDocument()
    expect(network.mock.calls.map(([url]) => url)).toEqual([prefix + '/capabilities'])
  })

  it('converts Beijing failure times, previews skips, confirms once and stops future rounds without cancelling the active one', async () => {
    const user = setup()
    const dialog = await open(user)
    const previewButton = await dialog.findByRole('button', { name: '预览失败运行' })
    setDateRange(dialog)
    expect(dialog.getByText('北京时间 UTC+8')).toBeInTheDocument()
    await user.click(previewButton)
    const previewTable = within(await dialog.findByRole('region', { name: '预览运行清单' }))
    expect(previewTable.getByText('有多个失败节点，需单独选择')).toBeInTheDocument()
    expect(previewTable.getByRole('link', { name: 'run-2' })).toHaveAttribute('href', '/runs/run-2?from=workspace')
    expect(previewTable.getAllByText(/15:54:00/)).toHaveLength(2)
    expect(previewTable.getByText('待发送')).toBeInTheDocument()
    const [, previewRequest] = matching('/preview')[0]
    expect(JSON.parse(previewRequest.body)).toEqual(scope)
    expect(previewRequest.headers).toMatchObject({ 'Content-Type': 'application/json', 'x-run-recovery-csrf': '1' })
    expect(matching('/batches')).toHaveLength(0)
    await user.click(dialog.getByRole('button', { name: '下一步：确认发送' }))
    const start = dialog.getByRole('button', { name: '确认并启动' })
    expect(start).toBeDisabled()
    await user.click(dialog.getByRole('checkbox'))
    await user.click(start)
    await dialog.findByText('批次运行中')
    expect(matching('/batches')).toHaveLength(1)
    expect(JSON.parse(matching('/batches')[0][1].body)).toEqual({ previewId })
    expect(dialog.getByText('待确认')).toBeInTheDocument()
    expect(dialog.queryByText('已恢复', { selector: 'td span' })).not.toBeInTheDocument()
    await user.click(dialog.getByRole('button', { name: '停止后续轮次' }))
    expect(await dialog.findByRole('button', { name: '等待已发送请求结束' })).toBeDisabled()
    expect(dialog.getByText('已请求停止后续轮次')).toBeInTheDocument()
    expect(matching(`${exactPath}/stop`)[0][1]).toMatchObject({ method: 'POST', body: '{}', headers: { 'x-run-recovery-csrf': '1' } })
    expect(dialog.getByText('待确认')).toBeInTheDocument()
    await user.click(dialog.getByRole('button', { name: '关闭', exact: true }))
    latest = { ...active, status: 'stopped', stopRequested: true, items: [{ ...ready, status: 'unknown', round: 1 }, skipped] }
    const reopened = await open(user)
    expect(await reopened.findByText('批次已停止')).toBeInTheDocument()
    expect(reopened.getByRole('listitem', { current: 'step' })).toHaveTextContent('最终结果')
    expect(within(reopened.getByRole('region', { name: '批次运行明细' })).getByText('待人工确认')).toBeInTheDocument()
    expect(matching('/batches/latest')).toHaveLength(2)
    expect(reopened.queryByRole('button', { name: '停止后续轮次' })).not.toBeInTheDocument()
    await user.click(reopened.getByRole('button', { name: '配置新批次' }))
    expect(await reopened.findByRole('button', { name: '预览失败运行' })).toBeEnabled()
  })

  it('clears prior preview when inputs change, blocks skipped-only lists and explains over-limit previews', async () => {
    const user = setup()
    const dialog = await open(user)
    const scan = await dialog.findByRole('button', { name: '预览失败运行' })
    setDateRange(dialog)
    await user.click(scan)
    await dialog.findByText('有多个失败节点，需单独选择')
    await user.click(dialog.getByRole('radio', { name: /从头重跑/ }))
    await user.selectOptions(dialog.getByRole('combobox', { name: '最多轮次' }), '2')
    await user.selectOptions(dialog.getByRole('combobox', { name: '轮次间隔' }), '600')
    const next = dialog.getByRole('button', { name: '下一步：确认发送' })
    expect(next).toBeDisabled()
    expect(dialog.queryByRole('region', { name: '预览运行清单' })).not.toBeInTheDocument()
    preview = { ...preview, items: [skipped] }
    await user.click(scan)
    await dialog.findByText('有多个失败节点，需单独选择')
    expect(next).toBeDisabled()
    expect(JSON.parse(matching('/preview')[1][1].body)).toEqual({ ...scope, mode: 'rerun', maxRounds: 2, intervalSeconds: 600 })
    previewError = 413
    await user.click(scan)
    expect(await dialog.findByRole('alert')).toHaveTextContent('超过 200 条，请缩小失败完成时间范围')
    expect(dialog.queryByText(/private transport detail/)).not.toBeInTheDocument()
    expect(matching('/batches')).toHaveLength(0)
  })

  it('recovers a committed batch by exact ID, ignoring another operator’s latest batch', async () => {
    let committed = active
    exactResponse = () => Response.json(committed)
    createResponse = () => {
      latest = { ...active, batchId: otherBatchId }
      return new Response('private transport detail', { status: 502 })
    }
    const user = setup()
    const dialog = await open(user)
    await confirm(user, dialog)
    await dialog.findByText('批次运行中')
    expect(dialog.getByText(previewId)).toBeInTheDocument()
    expect(dialog.queryByText(otherBatchId)).not.toBeInTheDocument()
    expect(dialog.queryByText('private transport detail')).not.toBeInTheDocument()
    expect(matching(exactPath)).toHaveLength(1)
    expect(matching('/batches/latest')).toHaveLength(1) // Initial discovery only.
    committed = { ...active, status: 'completed', items: [{ ...ready, status: 'succeeded', round: 1 }, skipped] }
    expect(await dialog.findByText('批次已结束', {}, { timeout: 4500 })).toBeInTheDocument()
    expect(within(dialog.getByRole('region', { name: '批次运行明细' })).getByText('已恢复')).toBeInTheDocument()
    expect(matching('/batches')).toHaveLength(1)
  })

  it('keeps an exact 404 unresolved on reopen, and resubmits only the original ID on explicit retry', async () => {
    createResponse = () => { throw new DOMException('fixture timeout', 'TimeoutError') }
    const user = setup()
    let dialog = await open(user)
    await confirm(user, dialog)
    expect(await dialog.findByRole('alert')).toHaveTextContent('暂未找到原批次')
    expect(dialog.queryByRole('button', { name: '预览失败运行' })).not.toBeInTheDocument()
    expect(dialog.queryByRole('button', { name: '返回配置' })).not.toBeInTheDocument()
    expect(matching('/batches')).toHaveLength(1)
    await user.click(dialog.getByRole('button', { name: '关闭', exact: true }))
    latest = { ...active, batchId: otherBatchId }
    dialog = await open(user)
    expect(await dialog.findByRole('alert')).toHaveTextContent('暂未找到原批次')
    expect(dialog.getByText(previewId)).toBeInTheDocument()
    expect(matching(exactPath)).toHaveLength(2)
    expect(matching('/batches/latest')).toHaveLength(1)
    expect(matching('/batches')).toHaveLength(1)

    createResponse = () => {
      exactResponse = () => Response.json(active)
      return Response.json(active)
    }
    await user.click(dialog.getByRole('button', { name: '重试同一预览的确认' }))
    await dialog.findByText('批次运行中')
    expect(matching('/preview')).toHaveLength(1)
    expect(matching('/batches').map(([, init]) => JSON.parse(init.body))).toEqual([{ previewId }, { previewId }])
  })

  it('finds a late commit after an exact 404 without sending another confirmation', async () => {
    createResponse = () => new Response('', { status: 502 })
    const user = setup()
    const dialog = await open(user)
    await confirm(user, dialog)
    expect(await dialog.findByRole('alert')).toHaveTextContent('暂未找到原批次')
    exactResponse = () => Response.json(active)
    await user.click(dialog.getByRole('button', { name: '查询原批次' }))
    await dialog.findByText('批次运行中')
    expect(matching(exactPath)).toHaveLength(2)
    expect(matching('/batches')).toHaveLength(1)
    expect(matching('/batches/latest')).toHaveLength(1)
  })

  it('keeps confirmation locked on an unreadable or mismatched exact response; a later exact read can recover it', async () => {
    createResponse = () => new Response('', { status: 503 })
    exactResponse = () => new Response('private diagnostic', { status: 503 })
    const user = setup()
    const dialog = await open(user)
    await confirm(user, dialog)
    expect(await dialog.findByRole('alert')).toHaveTextContent('无法读取原批次状态')
    expect(dialog.getByRole('button', { name: '重试同一预览的确认' })).toBeDisabled()
    exactResponse = () => Response.json({ ...active, batchId: otherBatchId })
    await user.click(dialog.getByRole('button', { name: '查询原批次' }))
    expect(await dialog.findByRole('alert')).toHaveTextContent('无法读取原批次状态')
    expect(dialog.queryByText(otherBatchId)).not.toBeInTheDocument()
    exactResponse = () => Response.json(active)
    await user.click(dialog.getByRole('button', { name: '查询原批次' }))
    await dialog.findByText('批次运行中')
    expect(matching('/batches')).toHaveLength(1)
    expect(matching('/batches/latest')).toHaveLength(1)
  })

  it('does not abandon an ambiguous submission on expiry, but can reconfigure after the preview is gone', async () => {
    createResponse = () => new Response('', { status: 502 })
    const user = setup()
    const dialog = await open(user)
    await confirm(user, dialog)
    await dialog.findByRole('alert')
    createResponse = () => Response.json({ code: 'RECOVERY_PREVIEW_EXPIRED' }, { status: 410 })
    await user.click(dialog.getByRole('button', { name: '重试同一预览的确认' }))
    expect(await dialog.findByRole('alert')).toHaveTextContent('原预览已过期；仍未确认')
    expect(dialog.queryByRole('button', { name: '返回配置' })).not.toBeInTheDocument()
    createResponse = notFound
    await user.click(dialog.getByRole('button', { name: '重试同一预览的确认' }))
    await user.click(await dialog.findByRole('button', { name: '返回配置' }))
    expect(await dialog.findByRole('button', { name: '预览失败运行' })).toBeEnabled()
    expect(matching('/batches').map(([, init]) => JSON.parse(init.body))).toEqual([{ previewId }, { previewId }, { previewId }])
  })

  it('blocks expired previews without creating a batch', async () => {
    preview = { ...preview, expiresAt: Date.now() - 1 }
    const user = setup()
    const dialog = await open(user)
    await user.click(await dialog.findByRole('button', { name: '预览失败运行' }))
    expect(await dialog.findByRole('alert')).toHaveTextContent('预览已过期')
    expect(dialog.getByRole('button', { name: '下一步：确认发送' })).toBeDisabled()
    expect(matching('/batches')).toHaveLength(0)
  })

  it('restores a waiting rerun with only the actual new Run ID from the server', async () => {
    latest = { ...active, mode: 'rerun', nextRoundAt: Date.parse('2026-12-02T08:07:00Z'),
      items: [{ ...ready, status: 'failed', round: 1, newFlowId: 'actual-new-run' }, skipped] }
    const dialog = await open(setup())
    expect(await dialog.findByText('等待下一轮')).toBeInTheDocument()
    expect(dialog.getByText(/下轮预计：.*16:07:00/)).toBeInTheDocument()
    const table = within(dialog.getByRole('region', { name: '批次运行明细' }))
    expect(table.getByRole('columnheader', { name: '新 Run ID' })).toBeInTheDocument()
    expect(table.getByText('actual-new-run')).toBeInTheDocument()
    expect(table.getByText('仍失败')).toBeInTheDocument()
  })

  it('keeps writes locked when latest cannot be restored and removes the modal on permission loss', async () => {
    latestError = 503
    const user = setup()
    const dialog = await open(user)
    expect(await dialog.findByRole('alert')).toHaveTextContent('无法读取最新批次')
    expect(dialog.queryByRole('button', { name: '预览失败运行' })).not.toBeInTheDocument()
    latestError = 403
    await user.click(dialog.getByRole('button', { name: '重新读取最新批次' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(screen.queryByRole('button', { name: entryName })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '重新检查批量恢复权限' })).toBeInTheDocument()
    expect(matching('/batches')).toHaveLength(0)
  })
})
