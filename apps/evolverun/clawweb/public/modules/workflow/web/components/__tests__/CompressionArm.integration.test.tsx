import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import CompressionPanel from '../CompressionPanel'

const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })

afterEach(() => {
  cleanup()
  client.clear()
  vi.unstubAllGlobals()
})

it('labels only explicitly assigned events without inferring compression status', async () => {
  const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({ events: [
    { eventId: 'baseline', compression: { phase: 'structured-context', arm: 'baseline', status: 'compressed' } },
    { eventId: 'experiment', compression: { phase: 'structured-context', arm: 'experiment', status: 'skipped' } },
    { eventId: 'legacy', compression: { phase: 'session-summary' } },
    { eventId: 'invalid', compression: { phase: 'pre-run', arm: 'private-not-an-arm' } },
  ] })))
  vi.stubGlobal('fetch', fetch)
  render(<QueryClientProvider client={client}><CompressionPanel flowId="demo" /></QueryClientProvider>)

  await screen.findByText('压缩实验分组：基线组（baseline）')
  expect(fetch).toHaveBeenCalledExactlyOnceWith('/api/runs/demo/compression?limit=500', { credentials: 'include' })
  const [baseline, experiment, legacy, invalid] = screen.getAllByRole('article')
  expect(within(baseline).getByText('压缩实验分组：基线组（baseline）')).toBeInTheDocument()
  expect(within(baseline).getByText('observed')).toBeInTheDocument()
  expect(within(experiment).getByText('压缩实验分组：实验组（experiment）')).toBeInTheDocument()
  expect(within(experiment).getByText('skipped')).toBeInTheDocument()
  expect(within(legacy).queryByText(/压缩实验分组/)).not.toBeInTheDocument()
  expect(within(invalid).queryByText(/压缩实验分组|private-not-an-arm/)).not.toBeInTheDocument()
})
