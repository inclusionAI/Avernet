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
  expect(fetch).toHaveBeenCalledWith('/api/runs/demo/compression', { credentials: 'include' })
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
