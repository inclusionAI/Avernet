import { focusManager, QueryClient, QueryClientProvider } from '@tanstack/react-query'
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
const readOnlyDialogName = /^批量重跑 \/ 重试\s*（只读预览）$/
const steps = ['选择范围', '数据预览', '批次进度', '最终结果'] as const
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
let previewOnly: boolean
let previewOnlyReason: string | undefined
let singleRoundOnly: boolean
let entireRange: boolean
let deliveryMode: 'openclaw-message' | undefined
let preview: RecoveryPreview
let previewError: number | null
let readOnlyResponse: () => Response | Promise<Response>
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

async function open(user: ReturnType<typeof userEvent.setup>, readOnly = false) {
  await user.click(await screen.findByRole('button', { name: entryName }))
  return within(await screen.findByRole('dialog', { name: readOnly ? readOnlyDialogName : entryName }))
}

function expectStep(dialog: ReturnType<typeof within>, step: typeof steps[number], readOnly = false) {
  const list = within(dialog.getByRole('list', { name: '批量操作步骤' }))
  const items = list.getAllByRole('listitem')
  expect(items).toHaveLength(steps.length)
  items.forEach((item, index) => {
    expect(within(item).getByText(steps[index])).toBeVisible()
    if (readOnly && index >= 2) expect(within(item).getByText('暂不可用')).toBeVisible()
    else expect(within(item).queryByText('暂不可用')).not.toBeInTheDocument()
  })
  expect(list.getByRole('listitem', { current: 'step' })).toBe(items[steps.indexOf(step)])
}

function refreshCapabilities() {
  act(() => { focusManager.setFocused(false); focusManager.setFocused(true) })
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
  previewOnly = singleRoundOnly = entireRange = false
  deliveryMode = undefined
  previewOnlyReason = undefined
  preview = { previewId, expiresAt: Date.now() + 60_000, items: [ready, skipped] }
  readOnlyResponse = () => Response.json({ previewOnly: true, items: [{ ...ready, status: 'skipped' }, skipped] })
  previewError = latestError = null
  createResponse = exactResponse = null
  network = vi.fn(async (url: string, init: RequestInit) => {
    if (url === prefix + '/capabilities') return Response.json({
      allowed, previewOnly: previewOnly || undefined, previewOnlyReason,
      singleRoundOnly: singleRoundOnly || undefined, entireRange: entireRange || undefined, deliveryMode,
    })
    if (url === prefix + '/batches/latest') {
      return latestError ? new Response('<html>private transport detail</html>', { status: latestError }) : Response.json(latest)
    }
    if (url === prefix + '/preview' && init.method === 'POST') {
      return previewError ? new Response('private transport detail', { status: previewError }) : Response.json(preview)
    }
    if (url.startsWith(prefix + '/preview?') && (!init.method || init.method === 'GET')) return readOnlyResponse()
    if (url === prefix + '/batches' && init.method === 'POST') {
      if (createResponse) return createResponse()
      latest = singleRoundOnly
        ? { ...active, ...JSON.parse(matching('/preview').at(-1)![1].body) } : active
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
afterEach(() => { focusManager.setFocused(undefined); vi.useRealTimers(); vi.unstubAllGlobals() })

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
    expectStep(dialog, '选择范围')
    setDateRange(dialog)
    expect(dialog.getByText('北京时间 UTC+8')).toBeInTheDocument()
    await user.click(previewButton)
    const previewTable = within(await dialog.findByRole('region', { name: '预览运行清单' }))
    expectStep(dialog, '数据预览')
    expect(previewTable.getByText('有多个失败节点，需单独选择')).toBeInTheDocument()
    expect(previewTable.getByRole('link', { name: 'run-2' })).toHaveAttribute('href', '/runs/run-2?from=workspace')
    expect(previewTable.getAllByText(/15:54:00/)).toHaveLength(2)
    expect(previewTable.getByText('待发送')).toBeInTheDocument()
    const [, previewRequest] = matching('/preview')[0]
    expect(JSON.parse(previewRequest.body)).toEqual(scope)
    expect(previewRequest.headers).toMatchObject({ 'Content-Type': 'application/json', 'x-run-recovery-csrf': '1' })
    expect(matching('/batches')).toHaveLength(0)
    await user.click(dialog.getByRole('button', { name: '下一步：确认发送' }))
    expectStep(dialog, '数据预览')
    const start = dialog.getByRole('button', { name: '确认并启动' })
    expect(start).toBeDisabled()
    await user.click(dialog.getByRole('checkbox'))
    await user.click(start)
    await dialog.findByText('批次运行中')
    expectStep(dialog, '批次进度')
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
    expectStep(reopened, '最终结果')
    expect(within(reopened.getByRole('region', { name: '批次运行明细' })).getByText('待人工确认')).toBeInTheDocument()
    expect(matching('/batches/latest')).toHaveLength(2)
    expect(reopened.queryByRole('button', { name: '停止后续轮次' })).not.toBeInTheDocument()
    await user.click(reopened.getByRole('button', { name: '配置新批次' }))
    expect(await reopened.findByRole('button', { name: '预览失败运行' })).toBeEnabled()
    expectStep(reopened, '选择范围')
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
    expectStep(dialog, '数据预览')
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

describe('single-round workflow batch recovery', () => {
  it.each(['retry', 'rerun'] as const)('previews and manually confirms one round of %s', async mode => {
    singleRoundOnly = true
    const user = setup()
    const dialog = await open(user)
    const scan = await dialog.findByRole('button', { name: '预览失败运行' })
    expect(dialog.queryByRole('combobox')).not.toBeInTheDocument()
    expect(dialog.getByText(/先预览，再手工确认发送/)).toBeInTheDocument()
    const next = dialog.getByRole('button', { name: '下一步：确认发送' })
    expect(next).toBeDisabled()
    setDateRange(dialog)
    if (mode === 'rerun') await user.click(dialog.getByRole('radio', { name: /从头重跑/ }))
    await user.click(scan)
    const table = within(await dialog.findByRole('region', { name: '预览运行清单' }))
    expect(table.getByText('待发送')).toBeInTheDocument()
    expect(table.getByText('跳过')).toBeInTheDocument()
    expect(JSON.parse(matching('/preview')[0][1].body)).toEqual({ ...scope, mode, maxRounds: 1, intervalSeconds: 60 })
    expect(matching('/batches')).toHaveLength(0)

    await user.click(next)
    expect(dialog.getByText(/每个可发送项最多发起一次，不会自动重发/)).toBeInTheDocument()
    const start = dialog.getByRole('button', { name: '确认并启动' })
    expect(start).toBeDisabled()
    await user.click(dialog.getByRole('checkbox', { name: /我确认只处理预览中的可发送项/ }))
    expect(matching('/batches')).toHaveLength(0)
    await user.click(start)
    await dialog.findByText('批次运行中')
    expect(matching('/batches').map(([, init]) => JSON.parse(init.body))).toEqual([{ previewId }])
    expect(dialog.getByText('当前轮次 1 / 1')).toBeInTheDocument()
    expect(dialog.queryByText(/间隔|下轮预计/)).not.toBeInTheDocument()
    await user.click(dialog.getByRole('button', { name: '停止未发送请求' }))
    expect(await dialog.findByText('已请求停止未发送请求')).toBeInTheDocument()
    expect(matching('/batches')).toHaveLength(1)
  })

  it('discards the old multi-round preview if the capability changes while confirming', async () => {
    const user = setup()
    const dialog = await open(user)
    await user.click(await dialog.findByRole('button', { name: '预览失败运行' }))
    await dialog.findByRole('region', { name: '预览运行清单' })
    await user.click(dialog.getByRole('button', { name: '下一步：确认发送' }))
    await user.click(dialog.getByRole('checkbox'))
    expect(dialog.getByRole('button', { name: '确认并启动' })).toBeEnabled()

    singleRoundOnly = true
    refreshCapabilities()
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    const reopened = await open(user)
    await reopened.findByRole('button', { name: '预览失败运行' })
    expect(reopened.queryByRole('combobox')).not.toBeInTheDocument()
    expect(reopened.getByRole('button', { name: '下一步：确认发送' })).toBeDisabled()
    expect(matching('/batches')).toHaveLength(0)
  })
})

describe('OpenClaw message-only batch recovery', () => {
  beforeEach(() => { singleRoundOnly = true; deliveryMode = 'openclaw-message' })

  it.each([
    { mode: 'retry', target: '原会话', selection: /重试失败节点/ },
    { mode: 'rerun', target: '原 Bot 的新会话中，按原工作流和启动参数', selection: /从头重跑/ },
  ] as const)('confirms $mode to the $target and counts sent separately from failure, unknown and skipped', async ({ mode, target, selection }) => {
    createResponse = () => {
      latest = {
        ...active, mode, status: 'completed', maxRounds: 1,
        items: [
          { ...ready, status: 'sent', newFlowId: 'not-a-run-id', detail: '不应展示额外结果', round: 1 },
          { ...ready, flowId: 'run-failed', status: 'failed', detail: '原 Bot 拒绝命令', round: 1 },
          { ...ready, flowId: 'run-unknown', status: 'unknown', round: 1 },
          skipped,
        ],
      }
      return Response.json(latest)
    }
    const user = setup()
    const dialog = await open(user)
    const radio = await dialog.findByRole('radio', { name: selection })
    expect(radio).toHaveAccessibleName(new RegExp(target))
    await user.click(radio)
    await user.click(dialog.getByRole('button', { name: '预览失败运行' }))
    await dialog.findByRole('region', { name: '预览运行清单' })
    expect(JSON.parse(matching('/preview')[0][1].body)).toMatchObject({ mode, maxRounds: 1 })
    await user.click(dialog.getByRole('button', { name: '下一步：确认发送' }))
    expect(dialog.getByText(/「已发送」仅表示命令已提交投递/)).toHaveTextContent(target)
    expect(dialog.getByText(/每个可发送项最多发起一次/)).toHaveTextContent('不会自动重发')
    await user.click(dialog.getByRole('checkbox'))
    await user.click(dialog.getByRole('button', { name: '确认并启动' }))

    expect(await dialog.findByText('批次发送已结束')).toBeInTheDocument()
    expectStep(dialog, '最终结果')
    const summary = within(dialog.getByRole('status'))
    for (const label of ['已发送', '失败', '待人工确认', '跳过']) {
      expect(summary.getByText(label)).toHaveTextContent(`${label}1`)
    }
    expect(summary.getByText('处理中 / 待发送')).toHaveTextContent('处理中 / 待发送0')
    expect(dialog.queryByText('已恢复')).not.toBeInTheDocument()
    const items = within(dialog.getByRole('region', { name: '批次运行明细' }))
    expect(within(items.getByRole('row', { name: /run-1/ })).getByText('已发送')).toBeInTheDocument()
    expect(items.queryByText(/not-a-run-id|不应展示额外结果/)).not.toBeInTheDocument()
    expect(items.getByText('原 Bot 拒绝命令')).toBeInTheDocument()
    expect(matching('/batches')).toHaveLength(1)
    expect(dialog.queryByRole('button', { name: /停止|重试同一预览/ })).not.toBeInTheDocument()
  })

  it.each([undefined, 2])('includes earlier sent counts when available (previous.sent=%s) without relabeling historical successes', async sent => {
    entireRange = true
    latest = {
      ...active, maxRounds: 1, status: 'completed',
      items: [{ ...ready, status: 'sent', round: 1 }],
      range: { page: 2, hasMore: false, previous: { scanned: (sent ?? 0) + 1, sent, succeeded: 1, failed: 0, skipped: 0, unknown: 0 } },
    }
    const dialog = await open(setup())
    expect(await dialog.findByText('范围发送已结束')).toBeInTheDocument()
    const summary = within(dialog.getByRole('region', { name: '整个范围的累计进度' }))
    expect(summary.getByText('已发送')).toHaveTextContent(`已发送${(sent ?? 0) + 1}`)
    expect(summary.getByText('已恢复')).toHaveTextContent('已恢复1')
    expect(summary.getByText('当前批次处理中 / 待发送')).toHaveTextContent('当前批次处理中 / 待发送0')
  })

  it('polls a running range batch but stops reading batch progress once all sends settle', async () => {
    vi.useFakeTimers()
    entireRange = true
    latest = {
      ...active, maxRounds: 1, items: [{ ...ready, status: 'queued', round: 1 }],
      range: { page: 1, hasMore: false, previous: { scanned: 0, succeeded: 0, failed: 0, skipped: 0, unknown: 0 } },
    }
    setup()
    await act(() => vi.advanceTimersByTimeAsync(10))
    fireEvent.click(screen.getByRole('button', { name: entryName }))
    await act(() => vi.advanceTimersByTimeAsync(10))
    expect(screen.getByText('范围发送中')).toBeInTheDocument()
    expect(matching(exactPath)).toHaveLength(1)
    latest = { ...latest!, status: 'completed', items: [{ ...ready, status: 'sent', round: 1 }] }
    await act(() => vi.advanceTimersByTimeAsync(3_100))
    expect(screen.getByText('范围发送已结束')).toBeInTheDocument()
    expect(matching(exactPath)).toHaveLength(2)
    await act(() => vi.advanceTimersByTimeAsync(12_000))
    expect(matching(exactPath)).toHaveLength(2)
    expect(network.mock.calls.filter(([, init]) => init.method === 'POST')).toHaveLength(0)
  })

  it('preserves awaiting semantics for an older batch after the capability changes', async () => {
    latest = { ...active, maxRounds: 1 }
    const dialog = await open(setup())
    expect(await dialog.findByText('待确认')).toBeInTheDocument()
    expect(dialog.getByText('核对结果中')).toBeInTheDocument()
    expect(dialog.getByText(/历史批次中待确认的请求仍会核对运行结果/)).toBeInTheDocument()
    expect(dialog.getByText('处理中 / 待发送')).toHaveTextContent('处理中 / 待发送1')
  })

  it('discards confirmation when delivery mode changes without changing the round or range capabilities', async () => {
    const user = setup()
    const dialog = await open(user)
    await user.click(await dialog.findByRole('button', { name: '预览失败运行' }))
    await dialog.findByRole('region', { name: '预览运行清单' })
    await user.click(dialog.getByRole('button', { name: '下一步：确认发送' }))
    await user.click(dialog.getByRole('checkbox'))
    expect(dialog.getByRole('button', { name: '确认并启动' })).toBeEnabled()

    deliveryMode = undefined
    refreshCapabilities()
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    const reopened = await open(user)
    await reopened.findByRole('button', { name: '预览失败运行' })
    expect(reopened.getByRole('radio', { name: /在原 Run 继续/ })).toBeChecked()
    expect(reopened.getByRole('button', { name: '下一步：确认发送' })).toBeDisabled()
    expect(matching('/batches')).toHaveLength(0)
  })
})

describe('whole-range workflow batch recovery', () => {
  const singleScope = { ...scope, maxRounds: 1, intervalSeconds: 60 }
  const firstPage: RecoveryBatch = {
    ...active, ...singleScope, items: [skipped],
    range: { page: 1, hasMore: true, previous: { scanned: 0, succeeded: 0, failed: 0, skipped: 0, unknown: 0 } },
  }

  beforeEach(() => { entireRange = singleRoundOnly = true })

  it('opts in explicitly and confirms once with zero ready, polls later pages, and restores progress on reopen', async () => {
    preview = { ...preview, items: [skipped], range: { hasMore: true } }
    createResponse = () => { latest = firstPage; return Response.json(latest) }
    const user = setup()
    const dialog = await open(user)
    const scan = await dialog.findByRole('button', { name: '预览失败运行' })
    const next = dialog.getByRole('button', { name: '下一步：确认发送' })
    expect(next).toBeDisabled()
    expect(dialog.queryByRole('combobox')).not.toBeInTheDocument()
    setDateRange(dialog)
    await user.click(scan)
    expect(await dialog.findByText(/这里只展示首批样本/)).toHaveTextContent('即使首批没有可发送项，确认后也会继续扫描')
    expectStep(dialog, '数据预览')
    expect(dialog.getByRole('heading', { name: '首批预览样本' })).toBeInTheDocument()
    expect(dialog.getByText('首批可发送')).toHaveTextContent('首批可发送0')
    expect(JSON.parse(matching('/preview')[0][1].body)).toEqual({ ...singleScope, executionScope: 'range' })
    expect(matching('/batches')).toHaveLength(0)

    await user.click(next)
    expect(dialog.getByRole('heading', { name: /确认执行整个范围/ })).toBeInTheDocument()
    expect(dialog.getByText('整个所选范围（自动分批）')).toBeInTheDocument()
    expect(dialog.getByText(/范围总数须在扫描结束后才能确定/)).toBeInTheDocument()
    const start = dialog.getByRole('button', { name: '确认并启动' })
    expect(start).toBeDisabled()
    await user.click(dialog.getByRole('checkbox', { name: /我确认处理整个所选范围/ }))
    expect(matching('/batches')).toHaveLength(0)
    await user.click(start)

    expect(await dialog.findByText(/当前第 1 批/)).toHaveTextContent('累计已扫描 1 条')
    expectStep(dialog, '批次进度')
    expect(dialog.getByText(/范围总数未知/)).toBeInTheDocument()
    expect(dialog.queryByRole('progressbar')).not.toBeInTheDocument()
    const secondPage: RecoveryBatch = {
      ...firstPage,
      items: [{ ...ready, status: 'awaiting', round: 1 }],
      range: { page: 2, hasMore: true, previous: { scanned: 1, succeeded: 0, failed: 0, skipped: 1, unknown: 0 } },
    }
    // Allow the first exact read to settle; the next page must arrive via polling, not via another POST.
    await waitFor(() => expect(matching(exactPath)).toHaveLength(1))
    latest = secondPage
    expect(await dialog.findByText(/当前第 2 批/, {}, { timeout: 5000 })).toHaveTextContent('累计已扫描 2 条')
    expectStep(dialog, '批次进度')
    const pageDetails = within(dialog.getByRole('region', { name: '当前批次运行明细' }))
    expect(pageDetails.getByRole('link', { name: 'run-1' })).toBeInTheDocument()
    expect(pageDetails.queryByRole('link', { name: 'run-2' })).not.toBeInTheDocument()
    expect(pageDetails.queryByRole('columnheader', { name: '最近轮次' })).not.toBeInTheDocument()
    expect(dialog.queryByRole('button', { name: /确认|下一批/ })).not.toBeInTheDocument()
    expect(dialog.getByText(/任务由服务端执行，关闭窗口不会停止/)).toBeInTheDocument()

    await user.click(dialog.getByRole('button', { name: '关闭', exact: true }))
    latest = {
      ...secondPage, status: 'completed',
      items: [{ ...ready, flowId: 'run-3', status: 'failed', round: 1 }, { ...ready, flowId: 'run-4', status: 'unknown', round: 1 }],
      range: { page: 3, hasMore: false, previous: { scanned: 2, succeeded: 1, failed: 0, skipped: 1, unknown: 0 } },
    }
    const reopened = await open(user)
    expect(await reopened.findByText('范围执行已结束')).toBeInTheDocument()
    expectStep(reopened, '最终结果')
    expect(reopened.getByText(/当前第 3 批/)).toHaveTextContent('累计已扫描 4 条')
    expect(reopened.getByText('范围扫描已结束，共扫描 4 条运行。')).toBeInTheDocument()
    const summary = within(reopened.getByRole('region', { name: '整个范围的累计进度' }))
    for (const label of ['已恢复', '仍失败', '待人工确认', '跳过']) {
      expect(summary.getByText(label)).toHaveTextContent(`${label}1`)
    }
    expect(matching('/batches/latest')).toHaveLength(2)
    const posts = network.mock.calls.filter(([, init]) => init.method === 'POST')
    expect(posts.map(([url]) => url)).toEqual([prefix + '/preview', prefix + '/batches'])
    expect(JSON.parse(posts[1][1].body)).toEqual({ previewId })
  })

  it('stops later sends on the same batch and reports a partial scan instead of a full-range total', async () => {
    latest = { ...firstPage, items: [{ ...ready, status: 'awaiting', round: 1 }] }
    const user = setup()
    const dialog = await open(user)
    expect(await dialog.findByText(/停止会阻止当前批次尚未发送的请求及后续批次的发送/)).toHaveTextContent('已发送的请求不会取消')
    await user.click(dialog.getByRole('button', { name: '停止后续发送' }))
    expect(await dialog.findByText('已请求停止后续发送')).toBeInTheDocument()
    expect(dialog.getByRole('button', { name: '等待已发送请求结束' })).toBeDisabled()
    expect(matching(`${exactPath}/stop`)[0][1]).toMatchObject({ method: 'POST', body: '{}' })
    expect(within(dialog.getByRole('region', { name: '当前批次运行明细' })).getByText('待确认')).toBeInTheDocument()
    await user.click(dialog.getByRole('button', { name: '关闭', exact: true }))

    latest = { ...latest!, status: 'stopped', items: [{ ...ready, status: 'unknown', round: 1 }] }
    const reopened = await open(user)
    expect(await reopened.findByText('范围执行已停止')).toBeInTheDocument()
    expect(reopened.getByText(/范围未扫描完，范围总数未知/)).toBeInTheDocument()
    expect(reopened.queryByText(/范围扫描已结束/)).not.toBeInTheDocument()
    expect(reopened.queryByRole('button', { name: '停止后续发送' })).not.toBeInTheDocument()
    expect(network.mock.calls.filter(([, init]) => init.method === 'POST').map(([url]) => url)).toEqual([prefix + exactPath + '/stop'])
  })

  it.each([false, undefined])('blocks confirmation with zero ready and hasMore=%s', async hasMore => {
    preview = { ...preview, items: [], range: hasMore === undefined ? undefined : { hasMore } }
    const user = setup()
    const dialog = await open(user)
    await user.click(await dialog.findByRole('button', { name: '预览失败运行' }))
    expect(await dialog.findByText('首批样本没有失败运行。')).toBeInTheDocument()
    expect(dialog.getByRole('button', { name: '下一步：确认发送' })).toBeDisabled()
    expect(matching('/batches')).toHaveLength(0)
  })

  it('discards a range preview on capability downgrade and sends no opt-in on the old host', async () => {
    preview = { ...preview, items: [skipped], range: { hasMore: true } }
    const user = setup()
    const dialog = await open(user)
    await user.click(await dialog.findByRole('button', { name: '预览失败运行' }))
    await dialog.findByText(/这里只展示首批样本/)
    await user.click(dialog.getByRole('button', { name: '下一步：确认发送' }))
    await user.click(dialog.getByRole('checkbox'))

    entireRange = false
    refreshCapabilities()
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    const reopened = await open(user)
    const scan = await reopened.findByRole('button', { name: '预览失败运行' })
    setDateRange(reopened)
    await user.click(scan)
    await reopened.findByText('有多个失败节点，需单独选择')
    expect(reopened.queryByText(/首批样本/)).not.toBeInTheDocument()
    expect(reopened.getByRole('button', { name: '下一步：确认发送' })).toBeDisabled()
    expect(JSON.parse(matching('/preview')[1][1].body)).toEqual(singleScope)
    expect(matching('/batches')).toHaveLength(0)
  })
})

describe('read-only workflow batch recovery', () => {
  it('previews via GET with no history or execution controls, even with a stored executable preview', async () => {
    previewOnly = true
    latest = active
    sessionStorage.setItem('run-recovery:pending:wf/a', previewId)
    const user = setup()
    const dialog = await open(user, true)
    expect(dialog.getByText(/不会创建批次或向 Bot 发送请求/)).toBeInTheDocument()
    expect(dialog.getByText('暂不可执行：当前仅支持只读预览。')).toBeVisible()
    expect(dialog.queryByRole('combobox')).not.toBeInTheDocument()
    expectStep(dialog, '选择范围', true)
    const announcement = dialog.getByRole('status')
    expect(announcement).toBeEmptyDOMElement()
    expect(network.mock.calls.map(([url]) => url)).toEqual([prefix + '/capabilities'])

    setDateRange(dialog)
    const scan = dialog.getByRole('button', { name: '预览失败运行' })
    await user.click(scan)
    const table = within(await dialog.findByRole('region', { name: '预览运行清单' }))
    expect(table.getByText('有多个失败节点，需单独选择')).toBeInTheDocument()
    expectStep(dialog, '数据预览', true)
    expect(announcement).toHaveTextContent('数据预览完成，匹配 2 条失败运行。')
    expect(table.getByRole('columnheader', { name: '诊断说明' })).toBeInTheDocument()
    expect(dialog.getByText('匹配失败运行')).toHaveTextContent('匹配失败运行2')
    expect(dialog.queryByText(/候选|跳过|可发送|待发送/)).not.toBeInTheDocument()
    expect(dialog.queryByText(previewId)).not.toBeInTheDocument()
    expect(dialog.queryByRole('button', { name: /确认|停止|刷新状态/ })).not.toBeInTheDocument()
    expect(network.mock.calls).toHaveLength(2)
    const [url, request] = network.mock.calls[1]
    const parsed = new URL(url, 'https://example.test')
    expect(parsed.pathname).toBe(prefix + '/preview')
    expect(Object.fromEntries(parsed.searchParams)).toEqual({ ...scope, maxRounds: '1', intervalSeconds: '60' })
    expect(request.method ?? 'GET').toBe('GET')
    expect(request.body).toBeUndefined()
    expect(request.headers).not.toHaveProperty('x-run-recovery-csrf')

    await user.click(dialog.getByRole('radio', { name: /从头重跑/ }))
    expectStep(dialog, '选择范围', true)
    expect(dialog.queryByRole('region', { name: '预览运行清单' })).not.toBeInTheDocument()
    await user.click(scan)
    await dialog.findByRole('region', { name: '预览运行清单' })
    expect(new URL(network.mock.calls[2][0], 'https://example.test').searchParams.get('mode')).toBe('rerun')
    expect(network.mock.calls.some(([target]) => target.includes('/batches'))).toBe(false)
    expect(sessionStorage.getItem('run-recovery:pending:wf/a')).toBe(previewId)
  })

  it('displays the server readiness reason and stays read-only even with singleRoundOnly', async () => {
    previewOnly = singleRoundOnly = true
    previewOnlyReason = '现有批次队列表尚未就绪。'
    const dialog = await open(setup(), true)
    expect(dialog.getByText(`暂不可执行：${previewOnlyReason}`)).toBeInTheDocument()
    previewOnlyReason = '当前站点未配置允许写入的来源。'
    refreshCapabilities()
    expect(await dialog.findByText(`暂不可执行：${previewOnlyReason}`)).toBeInTheDocument()
    expect(dialog.queryByRole('button', { name: /确认|停止/ })).not.toBeInTheDocument()
    expect(network.mock.calls.map(([url]) => url)).toEqual([prefix + '/capabilities', prefix + '/capabilities'])
  })

  it('shows only the first range sample with no confirmation or extra GET parameters', async () => {
    previewOnly = singleRoundOnly = entireRange = true
    readOnlyResponse = () => Response.json({ previewOnly: true, items: [], range: { hasMore: true } })
    const user = setup()
    const dialog = await open(user, true)
    setDateRange(dialog)
    await user.click(dialog.getByRole('button', { name: '预览失败运行' }))
    expect(await dialog.findByText('首批样本没有失败运行。')).toBeInTheDocument()
    expectStep(dialog, '数据预览', true)
    expect(dialog.getByText(/所选范围还有后续记录，本窗口仅展示首批/)).toHaveTextContent('当前无法提供范围总数')
    expect(dialog.queryByRole('button', { name: /确认|停止|下一批/ })).not.toBeInTheDocument()
    expect(network.mock.calls).toHaveLength(2)
    const [url, request] = network.mock.calls[1]
    const parsed = new URL(url, 'https://example.test')
    expect(parsed.pathname).toBe(prefix + '/preview')
    expect(Object.fromEntries(parsed.searchParams)).toEqual({ ...scope, maxRounds: '1', intervalSeconds: '60' })
    expect(request.method ?? 'GET').toBe('GET')
    expect(request.body).toBeUndefined()
  })

  it('shows safe read-only preview failures and closes if preview access is revoked', async () => {
    previewOnly = true
    const user = setup()
    const dialog = await open(user, true)
    const scan = dialog.getByRole('button', { name: '预览失败运行' })
    readOnlyResponse = () => Response.json({ code: 'RECOVERY_SCOPE_TOO_LARGE', message: '请缩短时间范围。' }, { status: 413 })
    await user.click(scan)
    expect(await dialog.findByRole('alert')).toHaveTextContent('请缩短时间范围。')
    readOnlyResponse = () => new Response('private diagnostic detail', { status: 503 })
    await user.click(scan)
    expect(await dialog.findByRole('alert')).toHaveTextContent('无法预览失败运行')
    expect(dialog.queryByText(/private diagnostic/)).not.toBeInTheDocument()

    readOnlyResponse = () => Response.json({ code: 'RECOVERY_ADMIN_REQUIRED' }, { status: 403 })
    await user.click(scan)
    expect(await screen.findByRole('button', { name: '重新检查批量恢复权限' })).toBeInTheDocument()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: entryName })).not.toBeInTheDocument()
    expect(network.mock.calls.some(([target]) => target.includes('/batches'))).toBe(false)
  })

  it('revokes the entry if a pending preview is denied after the user closes the dialog', async () => {
    previewOnly = true
    let respond!: (response: Response) => void
    const pending = new Promise<Response>(resolve => { respond = resolve })
    readOnlyResponse = () => pending
    const user = setup()
    const dialog = await open(user, true)
    await user.click(dialog.getByRole('button', { name: '预览失败运行' }))
    await waitFor(() => expect(network.mock.calls.some(([url]) => url.startsWith(prefix + '/preview?'))).toBe(true))
    await user.click(dialog.getByRole('button', { name: '关闭', exact: true }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: entryName })).toBeInTheDocument()

    respond(Response.json({ code: 'RECOVERY_ADMIN_REQUIRED' }, { status: 403 }))
    expect(await screen.findByRole('button', { name: '重新检查批量恢复权限' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: entryName })).not.toBeInTheDocument()
    expect(matching('/capabilities')).toHaveLength(1)
  })

  it('keeps the same entry on execution downgrade and discards the unsubmitted confirmation', async () => {
    const user = setup()
    const dialog = await open(user)
    await user.click(await dialog.findByRole('button', { name: '预览失败运行' }))
    await dialog.findByRole('region', { name: '预览运行清单' })
    await user.click(dialog.getByRole('button', { name: '下一步：确认发送' }))
    await user.click(dialog.getByRole('checkbox'))
    expect(dialog.getByRole('button', { name: '确认并启动' })).toBeEnabled()

    previewOnly = true
    previewOnlyReason = '执行条件未就绪。'
    refreshCapabilities()
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    const readOnly = await open(user, true)
    expectStep(readOnly, '选择范围', true)
    expect(readOnly.getByText(`暂不可执行：${previewOnlyReason}`)).toBeVisible()
    expect(readOnly.queryByRole('button', { name: /确认|停止|下一批/ })).not.toBeInTheDocument()
    expect(readOnly.queryByRole('checkbox')).not.toBeInTheDocument()
    await user.click(readOnly.getByRole('button', { name: '预览失败运行' }))
    await readOnly.findByRole('region', { name: '预览运行清单' })
    expectStep(readOnly, '数据预览', true)
    expect(matching('/batches/latest')).toHaveLength(1) // Executable dialog only.
    expect(network.mock.calls.filter(([, init]) => init.method === 'POST').map(([url]) => url)).toEqual([prefix + '/preview'])

    previewOnly = false
    refreshCapabilities()
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    const executable = await open(user)
    await executable.findByRole('button', { name: '预览失败运行' })
    expectStep(executable, '选择范围')
    expect(executable.getByRole('button', { name: '下一步：确认发送' })).toBeDisabled()
    expect(matching('/batches')).toHaveLength(0)
  })

  it('closes an open preview when the capability is revoked during refresh', async () => {
    previewOnly = true
    await open(setup(), true)
    allowed = false
    refreshCapabilities()
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(screen.queryByRole('button', { name: entryName })).not.toBeInTheDocument()
    expect(network.mock.calls.map(([url]) => url)).toEqual([prefix + '/capabilities', prefix + '/capabilities'])
  })
})
