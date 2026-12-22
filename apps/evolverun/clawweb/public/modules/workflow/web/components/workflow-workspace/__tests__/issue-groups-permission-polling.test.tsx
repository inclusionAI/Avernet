import React from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({
  fetchJson: vi.fn(),
}))

vi.mock('@avernet/clawweb-shared/web/api/client', () => ({ fetchJson: api.fetchJson }))

import { useIssueGroups } from '../issue-groups'

const PAGE = { groups: [], page: { page: 1, pageSize: 50, total: 0, totalPages: 1 } }

/** Advance the fake clock and flush the scheduled refetch plus its settle. */
async function tick(ms = 0) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
  if (ms > 0) {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1)
    })
  }
}

function mount() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  const wrapper = ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  )
  return renderHook(() => useIssueGroups('wf-1', { page: 1, pageSize: 50 }), { wrapper })
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.resetAllMocks()
})

afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

describe('useIssueGroups permission-aware auto refresh', () => {
  it('keeps refreshing every minute while reads succeed or fail without a permission denial', async () => {
    api.fetchJson
      .mockResolvedValueOnce(PAGE)
      .mockResolvedValueOnce(PAGE)
      .mockRejectedValueOnce(new Error('server hiccup'))
      .mockResolvedValue(PAGE)
    const { result } = mount()
    await tick()
    expect(result.current.isSuccess).toBe(true)
    await tick(60_000)
    await tick(60_000)
    await tick(60_000)
    expect(api.fetchJson).toHaveBeenCalledTimes(4)
  })

  it('stops the minute refetch after a 403 denial and keeps the error visible', async () => {
    api.fetchJson
      .mockResolvedValueOnce(PAGE)
      .mockRejectedValue({ status: 403, body: '{"error":"Forbidden"}' })
    const { result } = mount()
    await tick()
    expect(result.current.isSuccess).toBe(true)
    await tick(60_000)
    expect(result.current.isError).toBe(true)
    expect((result.current.error as { status?: number }).status).toBe(403)
    await tick(60_000)
    await tick(60_000)
    await tick(150_000)
    // One successful read, one denied read, then silence instead of a 403 per minute.
    expect(api.fetchJson).toHaveBeenCalledTimes(2)
  })

  it('resumes the interval when a manual refetch recovers after a denial', async () => {
    api.fetchJson
      .mockResolvedValueOnce(PAGE)
      .mockRejectedValueOnce({ status: 403, body: '{"error":"Forbidden"}' })
      .mockResolvedValue(PAGE)
    const { result } = mount()
    await tick()
    await tick(60_000)
    expect(result.current.isError).toBe(true)
    // Manual retry still works after the auto refresh stopped; flush the
    // post-refetch state commit before asserting it.
    await act(async () => { await result.current.refetch() })
    await tick()
    expect(result.current.isSuccess).toBe(true)
    await tick(60_000)
    expect(api.fetchJson).toHaveBeenCalledTimes(4)
  })
})
