// @vitest-environment jsdom
import React from 'react'
import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'

const guardianRsiApi = vi.hoisted(() => ({ getStats: vi.fn(), listEpisodes: vi.fn() }))
vi.mock('../../api/guardian-rsi', () => ({ guardianRsiApi }))
afterEach(() => { cleanup(); vi.clearAllMocks(); vi.unstubAllGlobals() })

it('renders rescue statistics and the latest redacted episode', async () => {
  guardianRsiApi.getStats.mockResolvedValue({ stats: {
    total: 2, received: 2, applied: 1, succeeded: 1, failed: 0, rescued: 1,
    notApplied: 1, analysisDegraded: 0, proposed: 1, settled: 1, unverified: 0,
    appliedRate: 0.5, successRate: 1, rescueRate: 0.25, byAction: [{ action: 'patch-prompt', total: 1, applied: 1, succeeded: 1 }],
    byResolution: [{ resolution: 'rescued', total: 1 }],
  } })
  guardianRsiApi.listEpisodes.mockResolvedValue({ total: 1, limit: 30, offset: 0, episodes: [{
    episodeId: 'REP-1', phase: 'settled', resolution: 'rescued', flowId: 'flow-1', workflowId: 'wf-1', runId: null,
    nodeId: 'node-1', executorType: 'embedded-agent', attempt: 2, maxAttempts: 2,
    failureSignature: 'output-contract · embedded-agent · node-1', observedFailureMode: 'output-contract',
    proposedFailureReason: 'output-contract', action: 'patch-prompt', lessonIdHit: 'L-1', analysisStatus: 'succeeded',
    applied: true, succeeded: true, analysisLatencyMs: 20, createdAt: Date.now(), source: 'clawmind-guardian', scope: 'attempt', evidence: null,
  }] })
  render(<MemoryRouter initialEntries={['/workflows/workspace?workflowId=wf-1&tab=guardian-rsi']}><__TEST_ONLY__ /></MemoryRouter>)
  expect(await screen.findByText('Guardian RSI 运行时护航')).toBeTruthy()
  expect(screen.getByText('已救回')).toBeTruthy()
  expect(screen.getByText('25.0%')).toBeTruthy()
  expect(screen.getByText('L-1')).toBeTruthy()
  expect(screen.getByText('output-contract · embedded-agent · node-1')).toBeTruthy()
})

it('surfaces a telemetry load failure without crashing the dashboard', async () => {
  guardianRsiApi.getStats.mockRejectedValue(new Error('ClawWeb unavailable'))
  guardianRsiApi.listEpisodes.mockRejectedValue(new Error('ClawWeb unavailable'))
  render(<MemoryRouter initialEntries={['/workflows/workspace?workflowId=wf-1&tab=guardian-rsi']}><__TEST_ONLY__ /></MemoryRouter>)
  expect((await screen.findByRole('alert')).textContent).toContain('ClawWeb unavailable')
})

it('does not fetch global telemetry without an explicit scope=all', async () => {
  render(<MemoryRouter initialEntries={['/workflows/workspace?tab=guardian-rsi']}><__TEST_ONLY__ /></MemoryRouter>)
  expect(await screen.findByText(/请通过/)).toBeTruthy()
  expect(guardianRsiApi.getStats).not.toHaveBeenCalled()
  expect(guardianRsiApi.listEpisodes).not.toHaveBeenCalled()
})

it('loads global telemetry only when scope=all is explicit', async () => {
  guardianRsiApi.getStats.mockResolvedValue({ stats: {
    total: 1, received: 1, applied: 1, succeeded: 1, failed: 0, rescued: 1,
    notApplied: 0, analysisDegraded: 0, proposed: 0, settled: 1, unverified: 0,
    appliedRate: 1, successRate: 1, rescueRate: 1, byAction: [], byResolution: [],
  } })
  guardianRsiApi.listEpisodes.mockResolvedValue({ total: 0, limit: 30, offset: 0, episodes: [] })
  render(<MemoryRouter initialEntries={['/workflows/workspace?tab=guardian-rsi&scope=all']}><__TEST_ONLY__ /></MemoryRouter>)
  expect(await screen.findByText(/全局视图（仅管理员）/)).toBeTruthy()
  expect(guardianRsiApi.getStats).toHaveBeenCalledWith({ scope: 'all' })
  expect(guardianRsiApi.listEpisodes).toHaveBeenCalledWith({ scope: 'all', limit: 30 })
})

// Kept as a local indirection so the test can mock the page without importing workspace wiring.
import GuardianRsiDashboard from '../GuardianRsiDashboard'
const __TEST_ONLY__ = GuardianRsiDashboard
