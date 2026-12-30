import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { mergeCompressionEvents } from '../../../server/repositories/compression-read-events'
import CompressionPanel, { CompressionObservabilityCard } from '../CompressionPanel'

const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
const regionName = '关键字段一致性'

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

it('renders all three parity statuses after merging a producer envelope with its metric projection', async () => {
  const digest = 'a'.repeat(64)
  const otherDigest = 'b'.repeat(64)
  const event = {
    event_id: 'node-result', flow_id: 'demo', workflow_id: 'wf-1', node_id: 'agent',
    producer: 'controller', event_seq: 1, occurred_at_ms: 1_700_000_000_000,
  }
  const events = mergeCompressionEvents([
    { ...event, id: 1, event_type: 'node.succeeded', payload_json: JSON.stringify({
      executorType: 'embedded-agent', attempt: 1,
      evidence: { compression: {
        schemaVersion: 'context-compression/v1',
        structuredContext: { stats: { inputTokens: 100, outputTokens: 60, evidence: [
          { field: 'approvalId', consumer: 'review-step', status: 'match',
            layerDigests: { structured: digest, prompt: digest, finalRequest: digest } },
          { field: 'ticketId', status: 'mismatch',
            layerDigests: { structured: digest, prompt: digest, finalRequest: otherDigest } },
          { field: 'routeId', status: 'unavailable', layerDigests: {} },
          { field: 'decisionId', status: 'unavailable', layerDigests: { structured: digest } },
        ] } },
      } },
    }) },
    {
      ...event, id: 2, observation_id: 'structured', phase: 'structured-context',
      algorithm_id: 'pipeline', algorithm_version: null, schema_version: 'context-compression/v1',
      status: 'compressed', input_tokens: 120, output_tokens: 60, saved_tokens: 60, compression_ratio: 0.5,
      duration_ms: null, input_messages: null, output_messages: null, effective_in_prompt: null,
      was_compressed: true, fallback: false, fallback_reason: null, skip_reason: null, steps_applied_json: null,
      metadata_json: JSON.stringify({ source: 'structuredContext.stats' }),
    },
  ], 'flow')
  expect(events).toHaveLength(1)
  expect(JSON.stringify(events)).not.toMatch(new RegExp(`layerDigests|${digest}|${otherDigest}`))
  const fetch = mockEvents(events)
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
})

it('omits the parity section for legacy, malformed and misplaced rows', async () => {
  mockEvents([
    { eventId: 'legacy', compression: { phase: 'legacy-phase', stepsApplied: ['legacy-step'] } },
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
  expect(screen.queryByText(/unsafe|private-|rawShape|topLevelField/)).not.toBeInTheDocument()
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
  expect(screen.queryByText('approvalId')).not.toBeInTheDocument()
})
