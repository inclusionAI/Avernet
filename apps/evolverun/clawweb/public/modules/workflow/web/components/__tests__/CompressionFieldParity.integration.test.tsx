import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import {
  baseMs, digestA, digestB, matchDigests, simpleLegacy, sqliteFixture,
} from '../../../server/repositories/__tests__/compression-repository-fixture'
import CompressionPanel, { CompressionObservabilityCard } from '../CompressionPanel'

const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
const regionName = '关键字段一致性'
const aggregateRegionName = 'evidenceCritical完整性'
const legacyField = 'legacyRawField'
const rawValue = 'RAW_EVIDENCE_VALUE'
const runCompressionPath = '/api/runs/demo/compression?limit=500'
const partialRunWarning = '仅展示并统计已读取的压缩观测，不代表整个运行。'

afterEach(() => {
  cleanup()
  client.clear()
  vi.unstubAllGlobals()
})

function mockEvents(events: unknown[]) {
  const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({ events })))
  vi.stubGlobal('fetch', fetch)
  return fetch
}

function renderRun() {
  render(<QueryClientProvider client={client}><CompressionPanel flowId="demo" /></QueryClientProvider>)
}

it('renders sanitized parity in Run Detail and the timeline using real repository results', async () => {
  const fixture = sqliteFixture()
  const result = await (async () => {
    try {
      fixture.run('demo', 'wf-1', null)
      fixture.evidence('demo', 'wf-1', 'node-result', 1, baseMs, {
        schemaVersion: 'context-compression/v1',
        structuredContext: { stats: { inputTokens: 100, outputTokens: 60, evidence: [
          { field: 'approvalId', consumer: 'review-step', status: 'match',
            layerDigests: matchDigests },
          { field: 'ticketId', status: 'mismatch',
            layerDigests: { ...matchDigests, finalRequest: digestB } },
          { field: 'routeId', status: 'unavailable', layerDigests: {} },
          { field: 'decisionId', status: 'unavailable', layerDigests: { structured: digestA } },
          { field: 'unsafeRawField', status: 'match', layerDigests: matchDigests, rawValue },
        ] } },
      })
      fixture.observation('demo', 'wf-1', 'node-result', 1, baseMs, {
        phase: 'structured-context', algorithm: 'pipeline', input: 120, output: 60,
        metadata: { source: 'structuredContext.stats' },
      })
      fixture.evidence('demo', 'wf-1', 'old-node-result', 2, baseMs + 1, {
        stats: { ...simpleLegacy, evidence: [{ field: legacyField, status: 'match', layerDigests: matchDigests }] },
      })
      return await fixture.repo.listByFlowId('demo')
    } finally {
      await fixture.db.close()
    }
  })()
  const parityEvents = result.events.filter((event) => event.compression.evidenceFields?.length)
  expect(parityEvents).toHaveLength(1)
  expect(parityEvents[0].compression.inputTokens).toBe(120)
  expect(result.events).toContainEqual(expect.objectContaining({ eventId: 'old-node-result' }))
  const privateValues = ['layerDigests', digestA, digestB, rawValue, legacyField, 'unsafeRawField']
  for (const value of privateValues) expect(JSON.stringify(result)).not.toContain(value)
  const fetch = mockEvents(result.events)
  renderRun()

  const region = await screen.findByRole('region', { name: regionName })
  expect(fetch).toHaveBeenCalledExactlyOnceWith(runCompressionPath, { credentials: 'include' })
  expect(screen.queryByText(partialRunWarning)).not.toBeInTheDocument()
  expect(screen.getByText(/120 → 60 tokens/)).toBeInTheDocument()
  expect(region).toHaveAccessibleDescription(/压缩后的结构化值 → 构建器序列化字段 → 宿主主请求.*不核对压缩前源值.*不确认模型提供方是否收到请求/)
  const rows = within(region).getAllByRole('listitem')
  expect(rows).toHaveLength(4)
  expect(within(rows[0]).getByText('approvalId')).toBeInTheDocument()
  expect(within(rows[0]).getByText('使用方：review-step')).toBeInTheDocument()
  expect(within(rows[0]).getByText('一致')).toBeInTheDocument()
  expect(within(rows[0]).queryByText(/缺失观测层/)).not.toBeInTheDocument()
  expect(within(rows[1]).getByText('ticketId')).toBeInTheDocument()
  expect(within(rows[1]).getByText('不一致')).toBeInTheDocument()
  expect(within(rows[1]).queryByText(/使用方|缺失观测层/)).not.toBeInTheDocument()
  expect(within(rows[2]).getByText('routeId')).toBeInTheDocument()
  expect(within(rows[2]).getByText('无法核对')).toBeInTheDocument()
  expect(within(rows[2]).getByText('缺失观测层：压缩后的结构化值、构建器序列化字段、宿主主请求')).toBeInTheDocument()
  expect(within(rows[3]).getByText('decisionId')).toBeInTheDocument()
  expect(within(rows[3]).getByText('无法核对')).toBeInTheDocument()
  expect(within(rows[3]).getByText('缺失观测层：构建器序列化字段、宿主主请求')).toBeInTheDocument()

  const aggregate = within(screen.getByRole('region', { name: aggregateRegionName }))
  const [header, ...aggregateRows] = aggregate.getAllByRole('row')
  expect(within(header).getAllByRole('columnheader').map((cell) => cell.textContent)).toEqual([
    '字段', '使用方', '状态', '缺失观测层',
  ])
  expect(aggregateRows.map((row) => Array.from(row.children, (cell) => cell.textContent))).toEqual([
    ['approvalId', 'review-step', '一致', '—'],
    ['ticketId', '—', '不一致', '—'],
    ['routeId', '—', '无法核对', '压缩后的结构化值、构建器序列化字段、宿主主请求'],
    ['decisionId', '—', '无法核对', '构建器序列化字段、宿主主请求'],
  ])
  for (const value of privateValues) expect(document.body).not.toHaveTextContent(value)
})

it('loads Run Detail totals and parity beyond the default page size in one request', async () => {
  const fixture = sqliteFixture()
  try {
    fixture.run('demo', 'wf-1', null)
    // Both the legacy metrics and the canonical detail consume API rows, so the
    // default 100-row page covers only the first 50 envelopes.
    for (let seq = 1; seq <= 51; seq++) {
      fixture.evidence('demo', 'wf-1', `node-result-${seq}`, seq, baseMs + seq, {
        stats: { inputTokens: 100, outputTokens: 60 },
        structuredContext: { stats: { arm: 'experiment', evidence: [
          { field: seq === 51 ? 'lastApprovalId' : 'approvalId', status: 'match', layerDigests: matchDigests },
        ] } },
      })
    }

    const fetchMock = vi.fn(async (path: string) => {
      const url = new URL(path, location.origin)
      const result = await fixture.repo.listByFlowId('demo', {
        limit: Number(url.searchParams.get('limit') ?? 100),
        offset: Number(url.searchParams.get('offset') ?? 0),
      })
      return Response.json({ flowId: 'demo', ...result })
    })
    vi.stubGlobal('fetch', fetchMock)
    renderRun()

    expect((await screen.findByText('输入 token')).parentElement).toHaveTextContent('5,100')
    expect(screen.getByText('节省 token').parentElement).toHaveTextContent('2,040')
    expect(fetchMock).toHaveBeenCalledExactlyOnceWith(runCompressionPath, { credentials: 'include' })
    const aggregate = within(screen.getByRole('region', { name: aggregateRegionName }))
    expect(aggregate.getByRole('row', { name: /lastApprovalId/ })).toHaveTextContent('一致')
    expect(screen.queryByText(partialRunWarning)).not.toBeInTheDocument()
  } finally {
    await fixture.db.close()
  }
})

it('shows partial totals and does not follow an offset when the page has more observations', async () => {
  const fetchMock = vi.fn().mockResolvedValueOnce(Response.json({ hasMore: true, events: [
    { eventId: 'first', compression: { phase: 'first-page', inputTokens: 100, outputTokens: 60 } },
  ] }))
  vi.stubGlobal('fetch', fetchMock)
  renderRun()

  expect(await screen.findByRole('status')).toHaveTextContent(partialRunWarning)
  expect(screen.getByText('输入 token').parentElement).toHaveTextContent('100')
  expect(screen.getByText('节省 token').parentElement).toHaveTextContent('40')
  expect(screen.getByText('first-page')).toBeInTheDocument()
  expect(fetchMock).toHaveBeenCalledExactlyOnceWith(runCompressionPath, { credentials: 'include' })
})

it('does not show a run-wide empty state when a partial page has no displayable events', async () => {
  const fetchMock = vi.fn().mockResolvedValueOnce(Response.json({ hasMore: true, events: [null] }))
  vi.stubGlobal('fetch', fetchMock)
  renderRun()

  expect(await screen.findByRole('status')).toHaveTextContent(partialRunWarning)
  expect(screen.queryByText('暂无上下文压缩事件')).not.toBeInTheDocument()
  expect(screen.queryByText('输入 token')).not.toBeInTheDocument()
  expect(fetchMock).toHaveBeenCalledExactlyOnceWith(runCompressionPath, { credentials: 'include' })
})

it.each([
  [404, null, '当前部署未提供可用的上下文压缩观测数据源'],
  [503, null, '当前部署未提供可用的上下文压缩观测数据源'],
  [200, { available: false, reason: '该部署未配置压缩观测', hasMore: true }, '该部署未配置压缩观测'],
] as const)('keeps Run Detail unavailable for a %i response with payload %j', async (status, body, reason) => {
  const fetchMock = vi.fn().mockResolvedValueOnce(Response.json(body, { status }))
  vi.stubGlobal('fetch', fetchMock)
  renderRun()

  expect(await screen.findByText('上下文压缩观测暂不可用')).toBeInTheDocument()
  expect(screen.getByText(reason)).toBeInTheDocument()
  expect(screen.queryByText(partialRunWarning)).not.toBeInTheDocument()
  expect(fetchMock).toHaveBeenCalledExactlyOnceWith(runCompressionPath, { credentials: 'include' })
})

it('omits the parity section for legacy, malformed and misplaced rows', async () => {
  mockEvents([
    { eventId: 'legacy', compression: { phase: 'legacy-phase', stepsApplied: ['legacy-step'], evidence: [
      { field: legacyField, consumer: 'legacy-consumer', status: 'match', layerDigests: matchDigests, rawValue },
    ] } },
    { eventId: 'invalid', compression: { phase: 'invalid-phase', evidenceFields: [
      { field: 'unsafe label', status: 'match', missingLayers: [] },
      { field: 'validField', consumer: 'unsafe consumer', status: 'match', missingLayers: [] },
      { field: 'unknownStatus', status: 'private-status', missingLayers: [] },
      { field: 'unknownLayer', status: 'unavailable', missingLayers: ['private-layer'] },
      { field: 'inconsistent', status: 'match', missingLayers: ['finalRequest'] },
      { field: 'rawShape', status: 'unavailable', layerDigests: {} },
    ] } },
    { eventId: 'misplaced', phase: 'misplaced-phase',
      evidenceFields: [{ field: 'topLevelField', status: 'match', missingLayers: [] }] },
  ])
  renderRun()

  await screen.findByText('invalid-phase')
  expect(screen.getByText('legacy-step')).toBeInTheDocument()
  expect(screen.getByText('misplaced-phase')).toBeInTheDocument()
  expect(screen.queryByRole('region', { name: regionName })).not.toBeInTheDocument()
  expect(screen.queryByRole('region', { name: aggregateRegionName })).not.toBeInTheDocument()
  expect(document.body).not.toHaveTextContent(/unsafe|private-|rawShape|topLevelField|legacyRawField|legacy-consumer|RAW_EVIDENCE_VALUE/)
  expect(document.body).not.toHaveTextContent(digestA)
})

it('keeps parity out of the dashboard even if the overview returns rows', async () => {
  const fetch = mockEvents([{ flowId: 'demo', compression: {
    algorithmId: 'pipeline', inputTokens: 100, outputTokens: 60,
    evidenceFields: [{ field: 'approvalId', status: 'match', missingLayers: [] }],
  } }])
  render(<QueryClientProvider client={client}><CompressionObservabilityCard from={0} to={1} /></QueryClientProvider>)

  await screen.findByText('算法对比')
  expect(fetch).toHaveBeenCalledWith('/api/compression/overview?from=0&to=1', { credentials: 'include' })
  expect(screen.queryByRole('region', { name: regionName })).not.toBeInTheDocument()
  expect(screen.queryByRole('region', { name: aggregateRegionName })).not.toBeInTheDocument()
  expect(screen.queryByText('approvalId')).not.toBeInTheDocument()
})
