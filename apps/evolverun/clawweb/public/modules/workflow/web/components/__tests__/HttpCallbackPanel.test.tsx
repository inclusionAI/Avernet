import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { HttpCallbackConfig, HttpCallbackConfigCreateInput, HttpCallbackConfigUpdateInput, NotifyEvent } from '@avernet/clawweb-shared/web/types'
import HttpCallbackPanel, { PLATFORM_WORKFLOW_ID } from '../HttpCallbackPanel'

const CANCELLED_LABEL = '工作流中止／取消'
const DEFAULT_EVENTS: NotifyEvent[] = ['workflow_started', 'workflow_succeeded', 'workflow_failed']
const LEGACY_EVENTS: NotifyEvent[] = [
  'workflow_started', 'node_started', 'node_succeeded', 'node_failed',
  'node_skipped', 'workflow_succeeded', 'workflow_failed',
]
const LEGACY_LABELS = ['工作流启动', '节点开始', '节点成功', '节点失败', '节点跳过', '工作流成功', '工作流失败']
const WORKFLOW_ID = 'callback-ui-workflow'

type SavedInput = HttpCallbackConfigCreateInput | HttpCallbackConfigUpdateInput
let rows: HttpCallbackConfig[]
let writes: Array<{ method: string; path: string; input: SavedInput }>
let reads: string[]

function config(notifyOn: NotifyEvent[]): HttpCallbackConfig {
  return {
    id: 1, configId: 'callback-existing', workflowId: WORKFLOW_ID,
    name: '已有回调', url: 'https://example.com/callback', secret: '', enabled: true,
    notifyOn: [...notifyOn], timeoutMs: 5000, maxRetries: 2, retryDelayMs: 1000,
    includeNodeOutput: false, gmtCreate: 1, gmtModified: 1,
  }
}

beforeEach(() => {
  rows = []
  writes = []
  reads = []
  // Keep the real API client and JSON serialization. Only the HTTP boundary is
  // isolated; subsequent GETs read the configuration accepted by POST/PUT.
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const path = String(input)
    const method = init?.method ?? 'GET'
    const collectionPath = /\/workflows\/[^/]+\/callback-configs$/
    const itemPath = /\/workflows\/[^/]+\/callback-configs\/[^/]+$/
    if (method === 'GET' && collectionPath.test(path)) {
      reads.push(path)
      return new Response(JSON.stringify(rows), { status: 200 })
    }
    if (method === 'POST' && collectionPath.test(path)) {
      const data: HttpCallbackConfigCreateInput = JSON.parse(String(init?.body))
      writes.push({ method, path, input: data })
      const created = { ...config([]), ...data }
      rows.push(created)
      return new Response(JSON.stringify(created), { status: 200 })
    }
    if (method === 'PUT' && itemPath.test(path)) {
      const data: HttpCallbackConfigUpdateInput = JSON.parse(String(init?.body))
      writes.push({ method, path, input: data })
      const existing = rows.find(row => path.endsWith(`/${encodeURIComponent(row.configId)}`))
      if (!existing) throw new Error(`Unknown callback configuration: ${path}`)
      Object.assign(existing, data)
      return new Response(JSON.stringify(existing), { status: 200 })
    }
    throw new Error(`Unexpected callback request: ${method} ${path}`)
  })
})

afterEach(() => vi.restoreAllMocks())

describe('HttpCallbackPanel cancellation subscriptions', () => {
  it.each([
    { workflowId: WORKFLOW_ID, isPlatform: false },
    { workflowId: PLATFORM_WORKFLOW_ID, isPlatform: true },
  ])('creates a cancellation-only callback and reloads it for $workflowId', async ({ workflowId, isPlatform }) => {
    const user = userEvent.setup()
    const view = render(<HttpCallbackPanel workflowId={workflowId} isPlatform={isPlatform} />)
    await user.click(await screen.findByRole('button', { name: '+ 新增回调' }))

    const cancelled = screen.getByRole('button', { name: CANCELLED_LABEL, pressed: false })
    for (const label of ['工作流启动', '工作流成功', '工作流失败']) {
      await user.click(screen.getByRole('button', { name: label, pressed: true }))
    }
    await user.click(cancelled)
    expect(cancelled).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: '工作流失败' })).toHaveAttribute('aria-pressed', 'false')
    await user.type(screen.getByPlaceholderText('如：审批系统回调'), '取消事件回调')
    await user.type(screen.getByPlaceholderText('https://example.com/webhook'), 'https://example.com/cancelled')
    await user.click(screen.getByRole('button', { name: '创建回调' }))

    expect(await screen.findByText('取消事件回调')).toBeInTheDocument()
    expect(screen.getByText(CANCELLED_LABEL)).toBeInTheDocument()
    expect(writes).toHaveLength(1)
    expect(writes[0]).toMatchObject({
      method: 'POST', path: expect.stringContaining(`/workflows/${workflowId}/callback-configs`),
      input: { workflowId, notifyOn: ['workflow_cancelled'] },
    })
    expect(reads).toHaveLength(2)

    view.unmount()
    render(<HttpCallbackPanel workflowId={workflowId} isPlatform={isPlatform} />)
    expect(await screen.findByText(CANCELLED_LABEL)).toBeInTheDocument()
    expect(reads).toHaveLength(3)
    await user.click(screen.getByRole('button', { name: '编辑' }))
    expect(screen.getByRole('button', { name: CANCELLED_LABEL, pressed: true })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '工作流失败', pressed: false })).toBeInTheDocument()
  })

  it('leaves the original defaults untouched when cancellation is toggled on and off', async () => {
    const user = userEvent.setup()
    render(<HttpCallbackPanel workflowId={WORKFLOW_ID} />)
    await user.click(await screen.findByRole('button', { name: '+ 新增回调' }))
    const cancelled = screen.getByRole('button', { name: CANCELLED_LABEL, pressed: false })
    expect(screen.getAllByRole('button', { pressed: true })).toHaveLength(3)
    await user.click(cancelled)
    expect(cancelled).toHaveAttribute('aria-pressed', 'true')
    await user.click(cancelled)
    expect(cancelled).toHaveAttribute('aria-pressed', 'false')
    expect(screen.getAllByRole('button', { pressed: true })).toHaveLength(3)
    await user.type(screen.getByPlaceholderText('如：审批系统回调'), '默认回调')
    await user.type(screen.getByPlaceholderText('https://example.com/webhook'), 'https://example.com/default')
    await user.click(screen.getByRole('button', { name: '创建回调' }))
    expect(await screen.findByText('默认回调')).toBeInTheDocument()
    expect(writes[0].input.notifyOn).toEqual(DEFAULT_EVENTS)
    expect(screen.queryByText(CANCELLED_LABEL)).not.toBeInTheDocument()
  })

  it('round-trips an old seven-event configuration without automatically subscribing to cancellation', async () => {
    const user = userEvent.setup()
    rows = [config(LEGACY_EVENTS)]
    render(<HttpCallbackPanel workflowId={WORKFLOW_ID} />)
    await user.click(await screen.findByRole('button', { name: '编辑' }))
    for (const label of LEGACY_LABELS) {
      expect(screen.getByRole('button', { name: label, pressed: true })).toBeInTheDocument()
    }
    expect(screen.getByRole('button', { name: CANCELLED_LABEL, pressed: false })).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '更新回调' }))
    expect(await screen.findByText('已有回调')).toBeInTheDocument()
    expect(writes[0].input.notifyOn).toEqual(LEGACY_EVENTS)
    expect(rows[0].notifyOn).toEqual(LEGACY_EVENTS)
    expect(reads).toHaveLength(2)
    expect(screen.queryByText(CANCELLED_LABEL)).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '编辑' }))
    expect(screen.getAllByRole('button', { pressed: true })).toHaveLength(7)
    expect(screen.getByRole('button', { name: CANCELLED_LABEL, pressed: false })).toBeInTheDocument()
  })

  it('can add and remove cancellation on an existing callback without changing its other events', async () => {
    const user = userEvent.setup()
    rows = [config(LEGACY_EVENTS)]
    render(<HttpCallbackPanel workflowId={WORKFLOW_ID} />)
    await user.click(await screen.findByRole('button', { name: '编辑' }))
    await user.click(screen.getByRole('button', { name: CANCELLED_LABEL, pressed: false }))
    await user.click(screen.getByRole('button', { name: '更新回调' }))
    expect(await screen.findByText(CANCELLED_LABEL)).toBeInTheDocument()
    expect(writes[0]).toMatchObject({ method: 'PUT', input: { notifyOn: [...LEGACY_EVENTS, 'workflow_cancelled'] } })

    await user.click(screen.getByRole('button', { name: '编辑' }))
    await user.click(screen.getByRole('button', { name: CANCELLED_LABEL, pressed: true }))
    await user.click(screen.getByRole('button', { name: '更新回调' }))
    expect(await screen.findByText('已有回调')).toBeInTheDocument()
    expect(writes).toHaveLength(2)
    expect(writes[1].input.notifyOn).toEqual(LEGACY_EVENTS)
    expect(screen.queryByText(CANCELLED_LABEL)).not.toBeInTheDocument()
    expect(reads).toHaveLength(3)
  })

  it('displays and preserves an existing cancellation subscription across save and remount', async () => {
    const user = userEvent.setup()
    rows = [config(['workflow_cancelled', 'node_failed'])]
    const view = render(<HttpCallbackPanel workflowId={WORKFLOW_ID} />)
    expect(await screen.findByText(CANCELLED_LABEL)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '编辑' }))
    expect(screen.getByRole('button', { name: CANCELLED_LABEL, pressed: true })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '工作流失败', pressed: false })).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '更新回调' }))
    expect(await screen.findByText(CANCELLED_LABEL)).toBeInTheDocument()
    expect(writes[0]).toMatchObject({ method: 'PUT', input: { notifyOn: ['workflow_cancelled', 'node_failed'] } })

    view.unmount()
    render(<HttpCallbackPanel workflowId={WORKFLOW_ID} />)
    expect(await screen.findByText(CANCELLED_LABEL)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '编辑' }))
    expect(screen.getByRole('button', { name: CANCELLED_LABEL, pressed: true })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '节点失败', pressed: true })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '工作流失败', pressed: false })).toBeInTheDocument()
    expect(reads).toHaveLength(3)
  })
})
