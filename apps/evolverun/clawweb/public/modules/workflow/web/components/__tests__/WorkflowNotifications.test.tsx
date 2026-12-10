import { useState } from 'react'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { NodeExecution } from '@avernet/clawweb-shared/web/types'
import NotificationNodeDetails from '../NotificationNodeDetails'
import DingTalkPanel from '../dingtalk-notifications/NotificationPanel'
import NodeExecutionList from '../NodeExecutionList'
import { notificationStatusLabel } from '../WorkflowNotificationRecord'
import { readNodeNotification } from '../../utils/workflow-notifications'
import { AUDIT, businessNotification, FLOW, json, notificationNode, notificationOutput } from './notification-fixtures'

const clients: QueryClient[] = []
function harness(ui: React.ReactNode, handler: (url: string) => Response | Promise<Response> = url => {
  if (url === AUDIT) return json({ items: [] })
  throw new Error(`Unexpected request: ${url}`)
}) {
  const fetchMock = vi.fn<typeof fetch>(async input => handler(String(input)))
  vi.stubGlobal('fetch', fetchMock)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity, refetchOnWindowFocus: false } } })
  clients.push(client)
  const view = render(ui, { wrapper: ({ children }) => <QueryClientProvider client={client}><MemoryRouter>{children}</MemoryRouter></QueryClientProvider> })
  return { ...view, fetchMock, client }
}
function NodeList({ node = notificationNode() }: { node?: NodeExecution }) {
  const [selected, select] = useState<string>()
  return <NodeExecutionList nodes={[node]} selectedNodeId={selected} onSelectNode={id => select(previous => previous === id ? undefined : id)} />
}
const record = () => screen.getByRole('article', { name: '业务通知：检查完成通知' })
afterEach(() => { cleanup(); clients.splice(0).forEach(client => client.clear()); vi.unstubAllGlobals(); vi.restoreAllMocks() })

describe('node execution notification output reader', () => {
  it('reads result.notification directly from tracker output_json without a provider, request or notification store', () => {
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    render(<NotificationNodeDetails node={notificationNode()} />)
    const article = record()
    expect(within(article).getByText('收件人 A')).toBeInTheDocument()
    expect(within(article).getByText('通知测试群')).toBeInTheDocument()
    expect(within(article).getByText('test-person')).toBeInTheDocument()
    expect(within(article).getByText('test-group')).toBeInTheDocument()
    expect(within(article).getByText('只读摘要')).toBeInTheDocument()
    expect(within(article).getByText('检查完成', { exact: true })).toBeInTheDocument()
    expect(article.textContent).toContain('消息正文\n保留原始换行')
    expect(within(article).getAllByRole('row')).toHaveLength(3)
    expect(within(article).getByText('平台已受理')).toBeInTheDocument()
    expect(within(article).getByText('受理状态未知')).toBeInTheDocument()
    expect(within(article).getAllByText('送达未知 / 阅读未知')).toHaveLength(2)
    expect(within(article).getByRole('link')).toHaveAttribute('href', `/runs/${FLOW}`)
    expect(article.querySelector('a[href^="/notifications/"]')).toBeNull()
    expect(article.textContent).not.toMatch(/审批人|待审批|已通过|已拒绝|已送达/)
    expect(screen.queryByRole('button', { name: /通过|拒绝|审批|重发|查询已读|刷新通知/ })).not.toBeInTheDocument()
    fireEvent.click(within(article).getByText('查看回执'))
    expect(article.textContent).toContain('test-receipt')
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it.each(['pending', 'sending', 'accepted', 'partial', 'rejected', 'unknown'] as const)('shows saved %s receipt without inferring from node success, counts or HTTP 200', status => {
    const source = businessNotification()
    source.deliveries = [{ ...source.deliveries[0], status, receipt: { httpStatus: 200 } }]
    const h = harness(<NotificationNodeDetails node={notificationNode({ output_json: notificationOutput(source) })} />)
    const article = record()
    expect(within(article).getByText(notificationStatusLabel[status], { exact: true })).toBeInTheDocument()
    expect(within(article).getAllByRole('row')).toHaveLength(3)
    expect(within(article).getByText('受理状态未知（无发送记录）')).toBeInTheDocument()
    expect(within(article).getAllByText('送达未知 / 阅读未知')).toHaveLength(2)
    expect(within(article).queryByText('已送达', { exact: true })).not.toBeInTheDocument()
    expect(within(article).queryByText('已读', { exact: true })).not.toBeInTheDocument()
    expect(h.fetchMock).not.toHaveBeenCalled()
  })

  it.each([null, '', '{}', 'null', '{"acceptance":"accepted","counts":{"accepted":2}}', '{"result":{"notification":{}}}'])('makes old/missing notification output explicit: %s', output_json => {
    const h = harness(<NotificationNodeDetails node={notificationNode({ status: 'succeeded', output_json })} />)
    expect(screen.getByText('通知未记录，无法判断发送成功或失败。')).toBeInTheDocument()
    expect(screen.queryByRole('article')).not.toBeInTheDocument()
    expect(screen.queryByText('平台已受理')).not.toBeInTheDocument()
    expect(h.fetchMock).not.toHaveBeenCalled()
  })

  it.each(['{"notification":', '{"notification":{}}', notificationOutput(businessNotification({ flowId: 'another-run' })), notificationOutput(businessNotification({ nodeId: 'other' }))])('fails closed on malformed/truncated or misassociated output: %s', output_json => {
    const h = harness(<NotificationNodeDetails node={notificationNode({ output_json })} />)
    expect(screen.getByRole('alert')).toHaveTextContent('通知输出记录无效，无法判断发送成功或失败。')
    expect(screen.queryByRole('article')).not.toBeInTheDocument()
    expect(h.fetchMock).not.toHaveBeenCalled()
  })

  it('rejects repo-truncated outer output even when its notification DTO remains valid', () => {
    const output_json = JSON.stringify({ ...JSON.parse(notificationOutput()), _truncated: true })
    const node = notificationNode({ output_json })
    expect(readNodeNotification(node)).toEqual({ status: 'invalid' })
    const h = harness(<NotificationNodeDetails node={node} />)
    expect(screen.getByRole('alert')).toHaveTextContent('通知输出记录无效，无法判断发送成功或失败。')
    expect(screen.queryByRole('article')).not.toBeInTheDocument()
    expect(screen.queryByText('平台已受理')).not.toBeInTheDocument()
    expect(h.fetchMock).not.toHaveBeenCalled()
  })

  it.each(['contradictory-delivery', 'reused-key', 'duplicate-snapshot'] as const)('rejects %s rather than concealing contradictory evidence', kind => {
    const source = businessNotification()
    if (kind === 'contradictory-delivery') source.deliveries.push({ ...source.deliveries[0], targetKey: 'other-key', status: 'rejected' })
    if (kind === 'reused-key') source.deliveries[1].targetKey = source.deliveries[0].targetKey
    if (kind === 'duplicate-snapshot') source.snapshot.recipients.push({ ...source.snapshot.recipients[0] })
    harness(<NotificationNodeDetails node={notificationNode({ output_json: notificationOutput(source) })} />)
    expect(screen.getByRole('alert')).toHaveTextContent('通知输出记录无效')
    expect(screen.queryByRole('article')).not.toBeInTheDocument()
  })

  it('preserves user/group namespaces and encodes the existing run link without using detailUrl from output', () => {
    const flowId = 'run/with space'
    const source = businessNotification({ flowId })
    source.snapshot.recipients[1].targetId = source.snapshot.recipients[0].targetId
    source.deliveries[1].targetId = source.deliveries[0].targetId
    const output_json = JSON.stringify({ ...JSON.parse(notificationOutput(source)), detailUrl: 'https://example.invalid/untrusted' })
    const h = harness(<NotificationNodeDetails node={notificationNode({ flow_id: flowId, output_json })} />)
    expect(within(record()).getAllByRole('row')).toHaveLength(3)
    expect(within(record()).getByRole('link')).toHaveAttribute('href', `/runs/${encodeURIComponent(flowId)}`)
    expect(h.fetchMock).not.toHaveBeenCalled()
  })

  it('renders snapshots as text, redacts receipts and does not log message bodies or targets', () => {
    const log = vi.spyOn(console, 'log')
    const warn = vi.spyOn(console, 'warn')
    const error = vi.spyOn(console, 'error')
    const source = businessNotification()
    source.snapshot.content = '<img src=x onerror=alert(1)>'
    source.deliveries[0].receipt = { accessToken: 'do-not-show', url: 'https://example.invalid/private' }
    harness(<NotificationNodeDetails node={notificationNode({ output_json: notificationOutput(source) })} />)
    expect(record().querySelector('img')).toBeNull()
    expect(record().textContent).toContain(source.snapshot.content)
    expect(record().textContent).not.toContain('do-not-show')
    expect(record().textContent).not.toContain('https://example.invalid')
    expect(log).not.toHaveBeenCalled()
    expect(warn).not.toHaveBeenCalled()
    expect(error).not.toHaveBeenCalled()
  })

  it('updates solely from new node props and removes the previous attempt snapshot when output is cleared', () => {
    const h = harness(<NotificationNodeDetails node={notificationNode()} />)
    record()
    h.rerender(<NotificationNodeDetails node={notificationNode({ attempt: 2, output_json: null })} />)
    expect(screen.queryByRole('article')).not.toBeInTheDocument()
    expect(screen.getByText(/通知未记录/)).toBeInTheDocument()
    const next = businessNotification({ snapshot: { ...businessNotification().snapshot, title: '下一次执行快照' } })
    h.rerender(<NotificationNodeDetails node={notificationNode({ attempt: 2, output_json: notificationOutput(next) })} />)
    expect(screen.getByRole('article', { name: '业务通知：下一次执行快照' })).toBeInTheDocument()
    expect(screen.queryByText('检查完成通知')).not.toBeInTheDocument()
    expect(h.fetchMock).not.toHaveBeenCalled()
  })
})

describe('local node/tab integration with unchanged delivery audit', () => {
  it('expands the saved node without requests and keeps existing execution table columns untouched', () => {
    const h = harness(<NodeList />)
    const headers = screen.getAllByRole('columnheader').map(item => item.textContent)
    fireEvent.click(screen.getByText('通知节点').closest('tr')!)
    expect(screen.getByRole('region', { name: '通知详情' })).toContainElement(record())
    expect(h.fetchMock).not.toHaveBeenCalled()
    expect(screen.queryByRole('region', { name: '审批详情' })).not.toBeInTheDocument()
    expect(screen.getAllByRole('columnheader').slice(0, headers.length).map(item => item.textContent)).toEqual(headers)
    fireEvent.click(screen.getByText('通知节点').closest('tr')!)
    expect(screen.queryByRole('article')).not.toBeInTheDocument()
  })

  it('does not mount business notification details for an ordinary node', () => {
    const h = harness(<NodeList node={notificationNode({ executor_type: 'action' })} />)
    fireEvent.click(screen.getByText('通知节点').closest('tr')!)
    expect(screen.getByText('节点详情')).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: '通知详情' })).not.toBeInTheDocument()
    expect(h.fetchMock).not.toHaveBeenCalled()
  })

  it('derives shared tab/node snapshots immediately, deduplicates audit IDs and retains approval/lifecycle history', async () => {
    const audit = (id: string, title: string) => ({ notificationId: id, title, nodeId: 'inform', purpose: 'approval', recipients: [], attempts: [], canQuery: false, canResend: false })
    const nodes = [notificationNode(), notificationNode({ node_id: 'other', output_json: notificationOutput(businessNotification({ notificationId: 'notice-other', nodeId: 'other', snapshot: { ...businessNotification().snapshot, title: '其他节点通知' } })) })]
    const h = harness(<><DingTalkPanel flowId={FLOW} nodeExecutions={nodes} /><NotificationNodeDetails node={nodes[0]} /></>, () => json({ items: [
      audit('notice-1', '不得重复的 audit'), audit('approval-audit', '保留审批通知'), { ...audit('lifecycle-audit', '保留生命周期通知'), purpose: 'run-completed' },
    ] }))
    expect(screen.getAllByRole('article', { name: '业务通知：检查完成通知' })).toHaveLength(2)
    const tab = screen.getByRole('region', { name: '钉钉通知', exact: true })
    const node = screen.getByRole('region', { name: '通知详情', exact: true })
    expect(within(tab).getByRole('article', { name: '业务通知：其他节点通知' })).toBeInTheDocument()
    expect(within(node).queryByText('其他节点通知')).not.toBeInTheDocument()
    expect(await within(tab).findByRole('article', { name: '保留审批通知' })).toBeInTheDocument()
    expect(within(tab).getByRole('article', { name: '保留生命周期通知' })).toBeInTheDocument()
    expect(screen.queryByText('不得重复的 audit')).not.toBeInTheDocument()
    expect(h.fetchMock.mock.calls.map(([url]) => url)).toEqual([AUDIT])
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'test-person' } })
    expect(within(tab).getAllByRole('article')).toHaveLength(2)
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'rejected' } })
    expect(within(tab).queryByRole('article')).not.toBeInTheDocument()
    expect(screen.getByText(/没有匹配的通知/)).toBeInTheDocument()
  })

  it('ignores other runs/ordinary nodes, reports missing local records and does not invent audit evidence', async () => {
    const nodes = [notificationNode({ output_json: null }), notificationNode({ executor_type: 'action' }), notificationNode({ flow_id: 'other-run' })]
    const h = harness(<DingTalkPanel flowId={FLOW} nodeExecutions={nodes} />)
    expect(screen.getByText(/节点 inform：通知未记录/)).toHaveTextContent('无法判断发送成功或失败')
    expect(screen.queryByRole('article')).not.toBeInTheDocument()
    await waitFor(() => expect(h.client.getQueryData(['dingtalk-notifications', FLOW])).toBeDefined())
    expect(h.fetchMock.mock.calls.map(([url]) => url)).toEqual([AUDIT])
  })

  it('refreshes delivery audit only; local snapshots stay visible even if that independent read fails', async () => {
    let fail = false
    const h = harness(<DingTalkPanel flowId={FLOW} nodeExecutions={[notificationNode()]} />, () => fail ? json({ error: 'audit unavailable' }, 500) : json({ items: [] }))
    record()
    await waitFor(() => expect(screen.getByRole('button', { name: '刷新通知记录' })).toBeEnabled())
    fail = true
    fireEvent.click(screen.getByRole('button', { name: '刷新通知记录' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('通知证据读取失败')
    record()
    expect(h.fetchMock.mock.calls.map(([url]) => url)).toEqual([AUDIT, AUDIT])
    expect(h.fetchMock.mock.calls.every(([, init]) => !init?.method || init.method === 'GET')).toBe(true)
  })

  it('parses the persisted DTO without modifying it', () => {
    const node = notificationNode()
    const previous = node.output_json
    const output = readNodeNotification(node)
    expect(output).toEqual({ status: 'recorded', notification: businessNotification() })
    expect(node.output_json).toBe(previous)
  })
})
