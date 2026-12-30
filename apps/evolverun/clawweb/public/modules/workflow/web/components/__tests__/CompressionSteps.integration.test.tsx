import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import CompressionPanel from '../CompressionPanel'

const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })

afterEach(() => {
  cleanup()
  client.clear()
  vi.unstubAllGlobals()
})

it('shows safe reported steps in order and keeps the legacy labels', async () => {
  const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({ events: [
    {
      eventId: 'new',
      compression: {
        phase: 'structured-context',
        inputTokens: 100,
        outputTokens: 40,
        steps: [
          { stepId: 'configured-step-1', technique: 'dedup', inputTokens: 100, outputTokens: 84, durationMs: 0,
            triggeredRules: ['configured', 'private_rule'], prompt: 'private prompt' },
          { stepId: 'private_step', technique: 'private_technique', inputTokens: -1, durationMs: 1.3, triggeredRules: ['private_rule'] },
          ...Array.from({ length: 62 }, (_, index) => ({ stepId: `configured-step-${index + 2}`, technique: 'truncate' })),
          { stepId: 'overflow', technique: 'priority-evict' },
          { stepId: 'llm-summarize', technique: 'llm-summarize' },
        ],
      },
    },
    { eventId: 'old', compression: { phase: 'legacy', stepsApplied: ['old-step'], inputTokens: 10 } },
  ] }), { status: 200 }))
  vi.stubGlobal('fetch', fetch)
  render(<QueryClientProvider client={client}><CompressionPanel flowId="demo" /></QueryClientProvider>)

  const steps = await screen.findByRole('region', { name: '压缩步骤明细' })
  expect(fetch).toHaveBeenCalledExactlyOnceWith('/api/runs/demo/compression?limit=500', { credentials: 'include' })
  expect(screen.getByText('old-step')).toBeInTheDocument()
  expect(within(steps).getByText('100 → 84 tokens · 0 ms')).toBeInTheDocument()
  expect(within(steps).getByText('触发规则：configured')).toBeInTheDocument()
  expect(within(steps).getAllByRole('listitem')).toHaveLength(5)
  expect(steps.textContent).not.toMatch(/private|overflow/)
  fireEvent.click(within(steps).getByRole('button', { name: '显示其余 58 步' }))
  const items = within(steps).getAllByRole('listitem')
  expect(items).toHaveLength(63)
  expect(items.at(-1)).toHaveTextContent('configured-step-63')
  expect(steps.textContent).not.toMatch(/private|priority-evict|llm-summarize/)
  fireEvent.click(within(steps).getByRole('button', { name: '收起步骤' }))
  expect(within(steps).getAllByRole('listitem')).toHaveLength(5)
})
