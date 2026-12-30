import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { WorkflowCompressionDashboard } from '../CompressionPanel'

const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })

afterEach(() => {
  cleanup()
  client.clear()
  vi.unstubAllGlobals()
})

function renderDashboard(summary: Record<string, unknown>) {
  const fetch = vi.fn().mockResolvedValue(Response.json({ events: [], summary }))
  vi.stubGlobal('fetch', fetch)
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <WorkflowCompressionDashboard workflowId="wf-1" from={10} to={20} />
      </MemoryRouter>
    </QueryClientProvider>,
  )
  return fetch
}

it.each([0, 1])('counts evidence-only runs as observed with %i instance events and no metric events', async (eventCount) => {
  const unavailableTokens = { inputTokens: null, outputTokens: null, savedTokens: null }
  const fetch = renderDashboard({
    eventCount: 0,
    sourceEventCount: 0,
    metricEventCount: 0,
    flowCount: 1,
    observedFlowCount: 1,
    unobservedRunCount: 1,
    totalRunCount: 2,
    ...unavailableTokens,
    instances: [
      { flowId: 'flow-evidence-only', eventCount, observed: true, ...unavailableTokens },
      { flowId: 'flow-no-evidence', eventCount: 0, observed: false, ...unavailableTokens },
    ],
  })

  const table = within(await screen.findByRole('table', { name: '当前工作流的上下文压缩运行实例' }))
  const evidenceRow = within(table.getByRole('row', { name: /flow-evidence-only/ }))
  const unobservedRow = within(table.getByRole('row', { name: /flow-no-evidence/ }))
  expect(fetch).toHaveBeenCalledExactlyOnceWith('/api/compression/overview?from=10&to=20&workflowId=wf-1', { credentials: 'include' })
  expect(within(screen.getByText('运行实例').parentElement!).getByText('2')).toBeInTheDocument()
  expect(screen.getByText('有观测 1 · 未观测 1')).toBeInTheDocument()
  expect(within(screen.getByText('观测覆盖率').parentElement!).getByText('50.0%')).toBeInTheDocument()
  expect(within(screen.getByText('指标事件').parentElement!).getByText('0')).toBeInTheDocument()
  expect(evidenceRow.getByRole('cell', { name: '已观测' })).toBeInTheDocument()
  expect(unobservedRow.getByRole('cell', { name: '未观测' })).toBeInTheDocument()
  expect(evidenceRow.getAllByRole('cell').slice(2, 4).map((cell) => cell.textContent)).toEqual(['—', '—'])
  expect(screen.getByText(/暂无可汇总的压缩指标/)).toBeInTheDocument()
  expect(screen.queryByText(/还没有 compression observation/)).not.toBeInTheDocument()
})

it.each([
  { fallbackCount: 0, status: 'effective' },
  { fallbackCount: 1, status: 'fallback' },
])('uses the legacy event count only when no boolean flag is given and preserves $status', async ({ fallbackCount, status }) => {
  renderDashboard({
    event_count: 1,
    metric_event_count: 1,
    flow_count: 2,
    total_run_count: 3,
    instances: [
      { flow_id: 'flow-legacy', event_count: 1, input_tokens: 100, output_tokens: 0, saved_tokens: 100, effective_count: 1, fallback_count: fallbackCount },
      { flow_id: 'flow-explicitly-unobserved', event_count: 1, observed: false },
      { flow_id: 'flow-malformed-flag', event_count: 1, observed: null },
    ],
  })

  const table = within(await screen.findByRole('table', { name: '当前工作流的上下文压缩运行实例' }))
  const legacy = within(table.getByRole('row', { name: /flow-legacy/ }))
  expect(legacy.getByRole('cell', { name: status })).toBeInTheDocument()
  expect(legacy.getByRole('cell', { name: '100 → 0' })).toBeInTheDocument()
  const unobserved = within(table.getByRole('row', { name: /flow-explicitly-unobserved/ }))
  expect(unobserved.getByRole('cell', { name: '未观测' })).toBeInTheDocument()
  const malformed = within(table.getByRole('row', { name: /flow-malformed-flag/ }))
  expect(malformed.getByRole('cell', { name: '已观测' })).toBeInTheDocument()
})
