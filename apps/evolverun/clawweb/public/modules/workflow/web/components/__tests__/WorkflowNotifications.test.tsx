import { useState } from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { NodeExecution } from '@avernet/clawweb-shared/web/types'
import NotificationDetail from '../../pages/NotificationDetail'
import NotificationNodeDetails from '../NotificationNodeDetails'
import DingTalkPanel from '../dingtalk-notifications/NotificationPanel'
import NodeExecutionList from '../NodeExecutionList'
import { workflowNotificationKey } from '../../api/workflow-notifications'
import { AUDIT, businessNotification, FLOW, json, LIST, notificationNode } from './notification-fixtures'

const clients: QueryClient[] = []
function harness(ui: React.ReactNode, handler: (url: string) => Response | Promise<Response> = url => {
  if (url === LIST) return json({ notifications: [businessNotification()] })
  if (url === AUDIT) return json({ items: [] })
  if (url === '/api/notifications/notice-1') return json({ notification: businessNotification() })
  throw new Error(`Unexpected request: ${url}`)
}, path = '/') {
  const fetchMock = vi.fn<typeof fetch>(async input => handler(String(input)))
  vi.stubGlobal('fetch', fetchMock)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity, refetchOnWindowFocus: false } } })
  clients.push(client)
  const view = render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[path]}>{ui}</MemoryRouter></QueryClientProvider>)
  return { ...view, fetchMock, client }
}
function DetailRoute() { return <Routes><Route path="/notifications/:id" element={<NotificationDetail />} /></Routes> }
function NodeList({ node = notificationNode() }: { node?: NodeExecution }) {
  const [selected, select] = useState<string>()
  return <NodeExecutionList nodes={[node]} selectedNodeId={selected} onSelectNode={id => select(previous => previous === id ? undefined : id)} />
}
const record = () => screen.findByRole('article', { name: '业务通知：检查完成通知' })
afterEach(() => { cleanup(); clients.splice(0).forEach(client => client.clear()); vi.unstubAllGlobals(); vi.restoreAllMocks() })

describe('persisted business notification reader', () => {
  it('renders people/groups, the frozen message and ALL target records, without approval/send/read controls', async () => {
    const h = harness(<DetailRoute />, undefined, '/notifications/notice-1')
    const article = await record()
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
    expect(article.textContent).not.toMatch(/审批人|待审批|已通过|已拒绝|已送达/)
    expect(screen.queryByRole('button', { name: /通过|拒绝|审批|重发|查询已读/ })).not.toBeInTheDocument()
    fireEvent.click(within(article).getByText('查看回执'))
    expect(article.textContent).toContain('test-receipt')
    expect(h.fetchMock).toHaveBeenCalledTimes(1)
    expect(h.fetchMock.mock.calls[0][0]).toBe('/api/notifications/notice-1')
    expect(h.fetchMock.mock.calls.every(([, init]) => !init?.method || init.method === 'GET')).toBe(true)
  })

  it.each(['pending', 'sending', 'partial', 'rejected', 'unknown'] as const)('keeps %s and HTTP 200 separate from delivery/read evidence', async status => {
    const source = businessNotification()
    source.deliveries = [{ ...source.deliveries[0], status, receipt: { httpStatus: 200 } }]
    harness(<NotificationNodeDetails flowId={FLOW} nodeId="inform" />, () => json({ notifications: [source] }))
    const article = await record()
    expect(within(article).getAllByRole('row')).toHaveLength(3) // even a snapshot target with no receipt stays visible
    expect(within(article).getByText('受理状态未知（无发送记录）')).toBeInTheDocument()
    expect(within(article).getAllByText('送达未知 / 阅读未知')).toHaveLength(2)
    expect(within(article).queryByText('已送达', { exact: true })).not.toBeInTheDocument()
    expect(within(article).queryByText('已读', { exact: true })).not.toBeInTheDocument()
    expect(within(article).queryByText('平台已受理', { exact: true })).not.toBeInTheDocument()
  })

  it('distinguishes initial loading, empty records and API errors', async () => {
    let resolve!: (response: Response) => void
    const h = harness(<NotificationNodeDetails flowId={FLOW} nodeId="inform" />, () => new Promise(done => { resolve = done }))
    expect(screen.getByRole('status')).toHaveTextContent('加载通知记录')
    expect(screen.queryByText(/暂无业务通知/)).not.toBeInTheDocument()
    await act(async () => { resolve(json({ notifications: [] })) })
    expect(await screen.findByText(/暂无业务通知记录/)).toBeInTheDocument()
    h.unmount()
    harness(<NotificationNodeDetails flowId={FLOW} nodeId="inform" />, () => json({ error: 'not available' }, 500))
    expect(await screen.findByRole('alert')).toHaveTextContent('通知记录加载失败')
    expect(screen.queryByText(/暂无业务通知/)).not.toBeInTheDocument()
  })

  it.each([401, 403, 404])('makes reader %s explicit rather than pretending a successful notification', async status => {
    harness(<DetailRoute />, () => json({ error: 'internal diagnostic must not leak' }, status), '/notifications/notice-1')
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(String(status))
    if (status === 403) expect(alert).toHaveTextContent('收件人身份不授予运行访问权限')
    expect(screen.queryByRole('article')).not.toBeInTheDocument()
    expect(screen.queryByText(/暂无业务通知/)).not.toBeInTheDocument()
    expect(alert).not.toHaveTextContent('internal diagnostic')
  })

  it('removes cached snapshot content when a subsequent read is forbidden', async () => {
    let status = 200
    const h = harness(<DetailRoute />, () => status === 200 ? json({ notification: businessNotification() }) : json({ error: 'forbidden' }, status), '/notifications/notice-1')
    await record()
    status = 403
    await act(async () => { await h.client.invalidateQueries({ queryKey: workflowNotificationKey('notice-1') }) })
    expect(await screen.findByRole('alert')).toHaveTextContent('403')
    expect(screen.queryByRole('article')).not.toBeInTheDocument()
  })

  it.each([{}, { notifications: null }, { notifications: [{ ...businessNotification(), flowId: 'another-run' }] }])('rejects malformed/misassociated success envelopes instead of showing empty: %j', async response => {
    harness(<NotificationNodeDetails flowId={FLOW} nodeId="inform" />, () => json(response))
    expect(await screen.findByRole('alert')).toHaveTextContent('通知记录加载失败')
    expect(screen.queryByText(/暂无业务通知/)).not.toBeInTheDocument()
  })

  it.each(['contradictory-delivery', 'reused-key', 'duplicate-snapshot'] as const)('fails closed on %s in both read envelopes', async kind => {
    const source = businessNotification()
    if (kind === 'contradictory-delivery') source.deliveries.push({ ...source.deliveries[0], targetKey: 'other-key', status: 'rejected' })
    if (kind === 'reused-key') source.deliveries[1].targetKey = source.deliveries[0].targetKey
    if (kind === 'duplicate-snapshot') source.snapshot.recipients.push({ ...source.snapshot.recipients[0] })
    harness(<><NotificationNodeDetails flowId={FLOW} nodeId="inform" /><DetailRoute /></>, url =>
      url === LIST ? json({ notifications: [source] }) : json({ notification: source }), '/notifications/notice-1')
    await waitFor(() => expect(screen.getAllByRole('alert')).toHaveLength(2))
    expect(screen.queryByRole('article')).not.toBeInTheDocument()
    expect(screen.queryByText('平台已受理')).not.toBeInTheDocument()
  })

  it('keeps the same target ID in distinct people/group namespaces valid', async () => {
    const source = businessNotification()
    source.snapshot.recipients[1].targetId = source.snapshot.recipients[0].targetId
    source.deliveries[1].targetId = source.deliveries[0].targetId
    harness(<NotificationNodeDetails flowId={FLOW} nodeId="inform" />, () => json({ notifications: [source] }))
    expect(within(await record()).getAllByRole('row')).toHaveLength(3)
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('refreshes an expanded empty node and its shared tab query using GET only, disabling repeat clicks', async () => {
    let resolve!: (response: Response) => void
    let initial = true
    const h = harness(<><NotificationNodeDetails flowId={FLOW} nodeId="inform" /><DingTalkPanel flowId={FLOW} /></>, url => {
      if (url === AUDIT) return json({ items: [] })
      if (initial) return json({ notifications: [] })
      return new Promise(done => { resolve = done })
    })
    await screen.findByText(/暂无业务通知记录/)
    const node = screen.getByRole('region', { name: '通知详情' })
    initial = false
    fireEvent.click(within(node).getByRole('button', { name: '刷新通知记录' }))
    await waitFor(() => expect(within(node).getByRole('button', { name: '刷新通知记录' })).toBeDisabled())
    expect(screen.getAllByRole('button', { name: '刷新通知记录' }).every(button => button.hasAttribute('disabled'))).toBe(true)
    await act(async () => { resolve(json({ notifications: [businessNotification()] })) })
    await waitFor(() => expect(screen.getAllByRole('article', { name: '业务通知：检查完成通知' })).toHaveLength(2))
    expect(within(node).getByRole('button', { name: '刷新通知记录' })).toBeEnabled()
    expect(h.fetchMock.mock.calls.filter(([url]) => url === LIST)).toHaveLength(2)
    expect(h.fetchMock.mock.calls.every(([, init]) => !init?.method || init.method === 'GET')).toBe(true)
  })

  it('refreshes the detail from sending to accepted, then hides stale records on forbidden refresh', async () => {
    const source = businessNotification()
    source.deliveries = [{ ...source.deliveries[0], status: 'sending' }]
    let forbidden = false
    const h = harness(<DetailRoute />, () => forbidden ? json({ error: 'Forbidden' }, 403) : json({ notification: source }), '/notifications/notice-1')
    await record()
    expect(screen.getByText('发送中（受理未知）')).toBeInTheDocument()
    source.deliveries[0].status = 'accepted'
    fireEvent.click(screen.getByRole('button', { name: '刷新通知记录' }))
    expect(await screen.findByText('平台已受理')).toBeInTheDocument()
    forbidden = true
    fireEvent.click(screen.getByRole('button', { name: '刷新通知记录' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('403')
    expect(screen.queryByRole('article')).not.toBeInTheDocument()
    expect(h.fetchMock).toHaveBeenCalledTimes(3)
    expect(h.fetchMock.mock.calls.every(([, init]) => !init?.method || init.method === 'GET')).toBe(true)
  })

  it('URL-encodes run IDs and notification IDs using the exact read envelopes', async () => {
    const flowId = 'run/with space'
    const notificationId = 'notice/id with space'
    const h = harness(<><NotificationNodeDetails flowId={flowId} nodeId="inform" /><DetailRoute /></>, url =>
      url.startsWith('/api/runs/') ? json({ notifications: [businessNotification({ flowId })] }) : json({ notification: businessNotification({ notificationId }) }),
    `/notifications/${encodeURIComponent(notificationId)}`)
    await waitFor(() => expect(screen.getAllByRole('article')).toHaveLength(2))
    expect(h.fetchMock.mock.calls.map(([url]) => url)).toEqual(expect.arrayContaining([
      `/api/runs/${encodeURIComponent(flowId)}/notifications`, `/api/notifications/${encodeURIComponent(notificationId)}`,
    ]))
  })

  it('renders snapshot content as text and redacts unsafe receipt fields/URLs', async () => {
    const source = businessNotification()
    source.snapshot.content = '<img src=x onerror=alert(1)>'
    source.deliveries[0].receipt = { accessToken: 'do-not-show', url: 'https://example.invalid/private' }
    harness(<NotificationNodeDetails flowId={FLOW} nodeId="inform" />, () => json({ notifications: [source] }))
    const article = await record()
    expect(article.querySelector('img')).toBeNull()
    expect(article.textContent).toContain(source.snapshot.content)
    expect(article.textContent).not.toContain('do-not-show')
    expect(article.textContent).not.toContain('https://example.invalid')
  })
})

describe('additive node/tab integration', () => {
  it('only fetches when the notification row expands, and keeps existing table columns untouched', async () => {
    const h = harness(<NodeList />)
    const headers = screen.getAllByRole('columnheader').map(item => item.textContent)
    expect(h.fetchMock).not.toHaveBeenCalled()
    fireEvent.click(screen.getByText('通知节点').closest('tr')!)
    const article = await record()
    expect(screen.getByRole('region', { name: '通知详情' })).toContainElement(article)
    expect(h.fetchMock.mock.calls.map(([url]) => url)).toEqual([LIST])
    expect(screen.queryByRole('region', { name: '审批详情' })).not.toBeInTheDocument()
    expect(screen.getAllByRole('columnheader').slice(0, headers.length).map(item => item.textContent)).toEqual(headers)
    fireEvent.click(screen.getByText('通知节点').closest('tr')!)
    expect(screen.queryByRole('article')).not.toBeInTheDocument()
  })

  it('does not read notifications for an expanded ordinary node', async () => {
    const h = harness(<NodeList node={notificationNode({ executor_type: 'action' })} />)
    fireEvent.click(screen.getByText('通知节点').closest('tr')!)
    expect(screen.getByText('节点详情')).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: '通知详情' })).not.toBeInTheDocument()
    expect(h.fetchMock).not.toHaveBeenCalled()
  })

  it('waits for business identities before exposing legacy audit rows, then retains unrelated history', async () => {
    let resolve!: (response: Response) => void
    const h = harness(<DingTalkPanel flowId={FLOW} />, url => {
      if (url === LIST) return new Promise(done => { resolve = done })
      if (url === AUDIT) return json({ items: [
        { notificationId: 'notice-1', title: '不得短暂显示的重复 audit', nodeId: 'inform', purpose: 'approval', recipients: [], attempts: [], canQuery: false, canResend: false },
        { notificationId: 'legacy', title: '保留原审计', nodeId: 'old', purpose: 'run-completed', recipients: [], attempts: [], canQuery: false, canResend: false },
      ] })
      throw new Error(url)
    })
    await waitFor(() => expect(h.client.getQueryData(['dingtalk-notifications', FLOW])).toBeDefined())
    expect(screen.queryByRole('article')).not.toBeInTheDocument()
    expect(screen.queryByText('不得短暂显示的重复 audit')).not.toBeInTheDocument()
    await act(async () => { resolve(json({ notifications: [businessNotification()] })) })
    await record()
    expect(screen.queryByText('不得短暂显示的重复 audit')).not.toBeInTheDocument()
    expect(screen.getByRole('article', { name: '保留原审计' })).toBeInTheDocument()
  })

  it('shares one persisted list across tab/node details and removes duplicate audit IDs, not approval/lifecycle history', async () => {
    const audit = (id: string, title: string) => ({ notificationId: id, title, nodeId: 'inform', cardId: null, purpose: 'approval', targetType: 'user', recipients: [], attempts: [], canQuery: false, canResend: false })
    const h = harness(<><DingTalkPanel flowId={FLOW} /><NotificationNodeDetails flowId={FLOW} nodeId="inform" /></>, url => {
      if (url === LIST) return json({ notifications: [businessNotification(), businessNotification({ notificationId: 'notice-other', nodeId: 'other', snapshot: { ...businessNotification().snapshot, title: '其他节点通知' } })] })
      if (url === AUDIT) return json({ items: [audit('notice-1', '不得重复的 audit'), audit('approval-audit', '保留审批通知'), { ...audit('lifecycle-audit', '保留生命周期通知'), purpose: 'run-completed' }] })
      throw new Error(url)
    })
    await waitFor(() => expect(screen.getAllByRole('article', { name: '业务通知：检查完成通知' })).toHaveLength(2))
    const tab = screen.getByRole('region', { name: '钉钉通知', exact: true })
    const node = screen.getByRole('region', { name: '通知详情', exact: true })
    expect(within(tab).getAllByRole('article', { name: '业务通知：检查完成通知' })).toHaveLength(1)
    expect(within(tab).getByRole('article', { name: '业务通知：其他节点通知' })).toBeInTheDocument()
    expect(within(node).queryByText('其他节点通知')).not.toBeInTheDocument()
    expect(screen.queryByText('不得重复的 audit')).not.toBeInTheDocument()
    expect(within(tab).getByRole('article', { name: '保留审批通知' })).toBeInTheDocument()
    expect(within(tab).getByRole('article', { name: '保留生命周期通知' })).toBeInTheDocument()
    expect(h.fetchMock.mock.calls.filter(([url]) => url === LIST)).toHaveLength(1)
  })
})
