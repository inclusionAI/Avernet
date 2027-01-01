// @vitest-environment jsdom
import React from 'react'
import { afterEach, expect, it, vi } from 'vitest'
import { act, cleanup, render, screen } from '@testing-library/react'
import { MemoryRouter, useNavigate } from 'react-router-dom'

const guardianRsiApi = vi.hoisted(() => ({ getStats: vi.fn(), listEpisodes: vi.fn() }))
vi.mock('../../api/guardian-rsi', () => ({ guardianRsiApi }))
afterEach(() => { cleanup(); vi.clearAllMocks(); vi.unstubAllGlobals() })

it('renders rescue statistics and the latest redacted episode', async () => {
  guardianRsiApi.getStats.mockResolvedValue({ stats: {
    total: 2, received: 2, applied: 1, succeeded: 1, failed: 0, rescued: 1,
    notApplied: 1, analysisDegraded: 0, proposed: 1, settled: 1, unverified: 0,
    appliedRate: 0.5, successRate: 1, rescueRate: 0.25, failureSignatureRecurrenceNumerator: 0, failureSignatureRecurrenceDenominator: 1, failureSignatureRecurrenceRate: 0, lessonPrecisionNumerator: 1, lessonPrecisionDenominator: 2, lessonPrecision: 0.5, byAction: [{ action: 'patch-prompt', total: 1, applied: 1, succeeded: 1 }],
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
  expect(screen.getByText('Lesson Precision')).toBeTruthy()
  expect(screen.getByText('Failure-Signature Recurrence')).toBeTruthy()
  expect(screen.getByText('L-1')).toBeTruthy()
  expect(screen.getByText('output-contract · embedded-agent · node-1')).toBeTruthy()
})

it('surfaces a telemetry load failure without crashing the dashboard', async () => {
  guardianRsiApi.getStats.mockRejectedValue(new Error('ClawWeb unavailable'))
  guardianRsiApi.listEpisodes.mockRejectedValue(new Error('ClawWeb unavailable'))
  render(<MemoryRouter initialEntries={['/workflows/workspace?workflowId=wf-1&tab=guardian-rsi']}><__TEST_ONLY__ /></MemoryRouter>)
  expect((await screen.findByRole('alert')).textContent).toContain('ClawWeb unavailable')
})

it('uses the workspace-selected workflow when the URL has no workflowId', async () => {
  guardianRsiApi.getStats.mockResolvedValue({ stats: {
    total: 0, received: 0, applied: 0, succeeded: 0, failed: 0, rescued: 0,
    notApplied: 0, analysisDegraded: 0, proposed: 0, settled: 0, unverified: 0,
    appliedRate: 0, successRate: 0, rescueRate: 0, failureSignatureRecurrenceNumerator: 0, failureSignatureRecurrenceDenominator: 0, failureSignatureRecurrenceRate: 0, lessonPrecisionNumerator: 0, lessonPrecisionDenominator: 0, lessonPrecision: 0, byAction: [], byResolution: [],
  } })
  guardianRsiApi.listEpisodes.mockResolvedValue({ total: 0, limit: 30, offset: 0, episodes: [] })
  render(<MemoryRouter initialEntries={['/workflows/workspace?tab=guardian-rsi']}><__TEST_ONLY__ workflowId="wf-default" /></MemoryRouter>)
  await screen.findByText('Guardian RSI 运行时护航')
  expect(guardianRsiApi.getStats).toHaveBeenCalledWith({ workflowId: 'wf-default' })
  expect(guardianRsiApi.listEpisodes).toHaveBeenCalledWith({ workflowId: 'wf-default', limit: 30 })
})

it('does not fetch global telemetry without an explicit scope=all', async () => {
  render(<MemoryRouter initialEntries={['/workflows/workspace?tab=guardian-rsi']}><__TEST_ONLY__ /></MemoryRouter>)
  expect(await screen.findByText(/请通过/)).toBeTruthy()
  expect(guardianRsiApi.getStats).not.toHaveBeenCalled()
  expect(guardianRsiApi.listEpisodes).not.toHaveBeenCalled()
})

it('honors explicit workflow mode when the URL keeps scope=all', async () => {
  guardianRsiApi.getStats.mockResolvedValue({ stats: {
    total: 0, received: 0, applied: 0, succeeded: 0, failed: 0, rescued: 0,
    notApplied: 0, analysisDegraded: 0, proposed: 0, settled: 0, unverified: 0,
    appliedRate: 0, successRate: 0, rescueRate: 0, byAction: [], byResolution: [],
  } })
  guardianRsiApi.listEpisodes.mockResolvedValue({ total: 0, limit: 30, offset: 0, episodes: [] })
  render(<MemoryRouter initialEntries={['/workflows/workspace?workflowId=wf-1&tab=guardian-rsi&scope=all']}><__TEST_ONLY__ workflowId="wf-1" globalMode={false} /></MemoryRouter>)
  expect(await screen.findByText('Guardian RSI 运行时护航')).toBeTruthy()
  expect(screen.getByText(/Workflow：wf-1/)).toBeTruthy()
  expect(guardianRsiApi.getStats).toHaveBeenCalledWith({ workflowId: 'wf-1' })
  expect(guardianRsiApi.listEpisodes).toHaveBeenCalledWith({ workflowId: 'wf-1', limit: 30 })
})

it('treats scope=all as authoritative when a stale workflowId is also present', async () => {
  guardianRsiApi.getStats.mockResolvedValue({ stats: {
    total: 1, received: 1, applied: 1, succeeded: 1, failed: 0, rescued: 1,
    notApplied: 0, analysisDegraded: 0, proposed: 0, settled: 1, unverified: 0,
    appliedRate: 1, successRate: 1, rescueRate: 1, byAction: [], byResolution: [],
  } })
  guardianRsiApi.listEpisodes.mockResolvedValue({ total: 0, limit: 30, offset: 0, episodes: [] })
  render(<MemoryRouter initialEntries={['/workflows/workspace?workflowId=wf-1&tab=guardian-rsi&scope=all']}><__TEST_ONLY__ /></MemoryRouter>)
  expect(await screen.findByText(/全局视图（仅管理员）/)).toBeTruthy()
  expect(screen.queryByText('Workflow：wf-1')).toBeNull()
  expect(guardianRsiApi.getStats).toHaveBeenCalledWith({ scope: 'all' })
  expect(guardianRsiApi.listEpisodes).toHaveBeenCalledWith({ scope: 'all', limit: 30 })
})

it('loads global telemetry only when scope=all is explicit', async () => {
  guardianRsiApi.getStats.mockResolvedValue({ stats: {
    total: 1, received: 1, applied: 1, succeeded: 1, failed: 0, rescued: 1,
    notApplied: 0, analysisDegraded: 0, proposed: 0, settled: 1, unverified: 0,
    appliedRate: 1, successRate: 1, rescueRate: 1, failureSignatureRecurrenceNumerator: 0, failureSignatureRecurrenceDenominator: 1, failureSignatureRecurrenceRate: 0, lessonPrecisionNumerator: 1, lessonPrecisionDenominator: 1, lessonPrecision: 1, byAction: [], byResolution: [],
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


function ScopeSwitcher() {
  const navigate = useNavigate()
  return <button onClick={() => navigate('/workflows/workspace?workflowId=wf-2&tab=guardian-rsi')}>切换到 wf-2</button>
}

it('clears workflow A data when switching to workflow B fails', async () => {
  guardianRsiApi.getStats
    .mockResolvedValueOnce({ stats: {
      total: 1, received: 1, applied: 1, succeeded: 1, failed: 0, rescued: 1,
      notApplied: 0, analysisDegraded: 0, proposed: 0, settled: 1, unverified: 0,
      appliedRate: 1, successRate: 1, rescueRate: 1, failureSignatureRecurrenceNumerator: 0, failureSignatureRecurrenceDenominator: 1, failureSignatureRecurrenceRate: 0, lessonPrecisionNumerator: 1, lessonPrecisionDenominator: 1, lessonPrecision: 1, byAction: [], byResolution: [],
    } })
    .mockRejectedValueOnce(new Error('workflow B permission denied'))
  guardianRsiApi.listEpisodes
    .mockResolvedValueOnce({ total: 1, limit: 30, offset: 0, episodes: [{
      episodeId: 'A-1', phase: 'settled', resolution: 'rescued', flowId: 'flow-a', workflowId: 'wf-1', runId: null,
      nodeId: 'node-a', executorType: 'http', attempt: 1, maxAttempts: 1,
      failureSignature: 'workflow-a-only', observedFailureMode: 'timeout', proposedFailureReason: null,
      action: 'retry', lessonIdHit: 'LESSON-A', analysisStatus: 'succeeded', applied: true, succeeded: true,
      analysisLatencyMs: 1, createdAt: Date.now(), source: 'clawmind-guardian', scope: 'attempt', evidence: null,
    }] })
    .mockRejectedValueOnce(new Error('workflow B permission denied'))

  render(<MemoryRouter initialEntries={['/workflows/workspace?workflowId=wf-1&tab=guardian-rsi']}>
    <ScopeSwitcher />
    <__TEST_ONLY__ />
  </MemoryRouter>)
  expect(await screen.findByText('LESSON-A')).toBeTruthy()

  await act(async () => {
    screen.getByText('切换到 wf-2').click()
  })
  expect((await screen.findByRole('alert')).textContent).toContain('workflow B permission denied')
  expect(screen.queryByText('LESSON-A')).toBeNull()
  expect(screen.queryByText('workflow-a-only')).toBeNull()
})
