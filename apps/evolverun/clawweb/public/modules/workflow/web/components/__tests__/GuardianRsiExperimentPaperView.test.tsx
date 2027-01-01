// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import { afterEach, describe, expect, it, vi } from 'vitest'
import GuardianRsiExperimentPaperView from '../GuardianRsiExperimentPaperView'

const api = vi.hoisted(() => ({ get: vi.fn(), exportUrl: vi.fn() }))
vi.mock('../../api/guardian-rsi-experiment', () => ({ guardianRsiExperimentApi: api }))

afterEach(() => { cleanup(); vi.clearAllMocks() })

describe('GuardianRsiExperimentPaperView', () => {
  it('shows confidence intervals, paired comparison, and read-only export links', async () => {
    api.get.mockResolvedValue({ experiment: {
      contractVersion: 'guardian-rsi-experiment/v1', readOnly: true, deterministic: true,
      scope: { workflowId: 'wf-1', fromMs: null, toMs: null }, generatedAt: 123,
      overall: { sampleSize: 2, rescued: 1, failed: 1, rescueEligibleSampleSize: 2, rescueRate: { value: 0.5, numerator: 1, denominator: 2, confidenceInterval: { level: 0.95, lower: 0.1, upper: 0.9, method: 'wilson-binomial' } }, successRate: { value: 0.5, numerator: 1, denominator: 2, confidenceInterval: null } },
      stats: {} as never,
      cohorts: {
        baseline: { arm: 'baseline', source: 'observed', sampleSize: 1, rescued: 0, failed: 1, rescueEligibleSampleSize: 1, applied: 1, succeeded: 0, rescueRate: { value: 0, numerator: 0, denominator: 1, confidenceInterval: null }, successRate: { value: 0, numerator: 0, denominator: 1, confidenceInterval: null }, episodeIds: ['base'] },
        candidate: { arm: 'candidate', source: 'observed', sampleSize: 1, rescued: 1, failed: 0, rescueEligibleSampleSize: 1, applied: 1, succeeded: 1, rescueRate: { value: 1, numerator: 1, denominator: 1, confidenceInterval: null }, successRate: { value: 1, numerator: 1, denominator: 1, confidenceInterval: null }, episodeIds: ['candidate'] },
        holdout: { arm: 'holdout', source: 'unassigned', sampleSize: 0, rescued: 0, failed: 0, rescueEligibleSampleSize: 0, applied: 0, succeeded: 0, rescueRate: { value: null, numerator: 0, denominator: 0, confidenceInterval: null }, successRate: { value: null, numerator: 0, denominator: 0, confidenceInterval: null }, episodeIds: [] },
      },
      pairedComparison: { pairKey: 'workflow-flow-run-node-failure-signature', pairCount: 1, comparablePairCount: 1, candidateWins: 1, baselineWins: 0, ties: 0, effect: 1, confidenceInterval: null },
      references: { episodeRefs: [], traceRefs: [], artifactRefs: ['sha256:a'], truncated: false },
      availability: { status: 'ready', reason: null, assignedEpisodes: 2, unassignedEpisodes: 0 },
    } })
    api.exportUrl.mockImplementation(({ format }: { format: string }) => `/export?format=${format}`)

    render(<GuardianRsiExperimentPaperView workflowId="wf-1" />)
    await waitFor(() => expect(api.get).toHaveBeenCalledWith({ workflowId: 'wf-1' }))

    expect(await screen.findByText('Experiment / Paper View')).toBeInTheDocument()
    expect(screen.getByText('95% CI [10.0%, 90.0%]')).toBeInTheDocument()
    expect(screen.getByText('Paired effect (candidate − baseline)')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'JSON evidence package' })).toHaveAttribute('href', '/export?format=json')
    expect(screen.getByRole('link', { name: 'Artifact manifest' })).toHaveAttribute('href', '/export?format=manifest')
  })

  it('narrows a 413 scope and keeps the selected range on export links', async () => {
    api.get
      .mockRejectedValueOnce(new Error('Guardian RSI evidence scope contains 201 episodes; narrow the time range'))
      .mockResolvedValueOnce({ experiment: {
        contractVersion: 'guardian-rsi-experiment/v1', readOnly: true, deterministic: true,
        scope: { workflowId: 'wf-1', fromMs: 1796083200000, toMs: 1796169599999 }, generatedAt: 123,
        overall: { sampleSize: 1, rescued: 1, failed: 0, rescueEligibleSampleSize: 1, rescueRate: { value: 1, numerator: 1, denominator: 1, confidenceInterval: null }, successRate: { value: 1, numerator: 1, denominator: 1, confidenceInterval: null } },
        stats: {} as never,
        cohorts: {
          baseline: { arm: 'baseline', source: 'unassigned', sampleSize: 0, rescued: 0, failed: 0, rescueEligibleSampleSize: 0, applied: 0, succeeded: 0, rescueRate: { value: null, numerator: 0, denominator: 0, confidenceInterval: null }, successRate: { value: null, numerator: 0, denominator: 0, confidenceInterval: null }, episodeIds: [] },
          candidate: { arm: 'candidate', source: 'observed', sampleSize: 1, rescued: 1, failed: 0, rescueEligibleSampleSize: 1, applied: 1, succeeded: 1, rescueRate: { value: 1, numerator: 1, denominator: 1, confidenceInterval: null }, successRate: { value: 1, numerator: 1, denominator: 1, confidenceInterval: null }, episodeIds: ['candidate'] },
          holdout: { arm: 'holdout', source: 'unassigned', sampleSize: 0, rescued: 0, failed: 0, rescueEligibleSampleSize: 0, applied: 0, succeeded: 0, rescueRate: { value: null, numerator: 0, denominator: 0, confidenceInterval: null }, successRate: { value: null, numerator: 0, denominator: 0, confidenceInterval: null }, episodeIds: [] },
        },
        pairedComparison: { pairKey: 'workflow-flow-run-node-failure-signature', pairCount: 0, comparablePairCount: 0, candidateWins: 0, baselineWins: 0, ties: 0, effect: null, confidenceInterval: null },
        assignment: { source: 'derived-contract', recorded: false, experimentId: null, manifestDigest: null, mechanismRevisionIds: [], consistent: false },
        references: { episodeRefs: [], traceRefs: [], artifactRefs: [], truncated: false },
        availability: { status: 'partial', reason: null, assignedEpisodes: 1, unassignedEpisodes: 0 },
      } })
    api.exportUrl.mockImplementation((params: { format?: string; fromMs?: number; toMs?: number }) => `/export?format=${params.format}&fromMs=${params.fromMs}&toMs=${params.toMs}`)

    render(<GuardianRsiExperimentPaperView workflowId="wf-1" />)
    expect(await screen.findByText(/scope contains 201 episodes/)).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('开始时间'), { target: { value: '2026-12-01T12:00' } })
    fireEvent.change(screen.getByLabelText('结束时间'), { target: { value: '2026-12-01T12:30' } })
    fireEvent.click(screen.getByRole('button', { name: '重新查询' }))

    await waitFor(() => expect(api.get).toHaveBeenLastCalledWith({
      workflowId: 'wf-1',
      fromMs: new Date('2026-12-01T12:00').getTime(),
      toMs: new Date('2026-12-01T12:30').getTime(),
    }))
    expect(await screen.findByText('Paired effect (candidate − baseline)')).toBeInTheDocument()
    expect(api.exportUrl).toHaveBeenCalledWith(expect.objectContaining({
      format: 'csv',
      workflowId: 'wf-1',
      fromMs: new Date('2026-12-01T12:00').getTime(),
      toMs: new Date('2026-12-01T12:30').getTime(),
    }))
  })


  it('retries the same bounded query after a conflict', async () => {
    const experiment = {
      contractVersion: 'guardian-rsi-experiment/v1', readOnly: true, deterministic: true,
      scope: { workflowId: 'wf-1', fromMs: 1796083200000, toMs: 1796085000000 }, generatedAt: 123,
      overall: { sampleSize: 1, rescued: 1, failed: 0, rescueEligibleSampleSize: 1, rescueRate: { value: 1, numerator: 1, denominator: 1, confidenceInterval: null }, successRate: { value: 1, numerator: 1, denominator: 1, confidenceInterval: null } },
      stats: {} as never,
      cohorts: {
        baseline: { arm: 'baseline', source: 'unassigned', sampleSize: 0, rescued: 0, failed: 0, rescueEligibleSampleSize: 0, applied: 0, succeeded: 0, rescueRate: { value: null, numerator: 0, denominator: 0, confidenceInterval: null }, successRate: { value: null, numerator: 0, denominator: 0, confidenceInterval: null }, episodeIds: [] },
        candidate: { arm: 'candidate', source: 'observed', sampleSize: 1, rescued: 1, failed: 0, rescueEligibleSampleSize: 1, applied: 1, succeeded: 1, rescueRate: { value: 1, numerator: 1, denominator: 1, confidenceInterval: null }, successRate: { value: 1, numerator: 1, denominator: 1, confidenceInterval: null }, episodeIds: ['candidate'] },
        holdout: { arm: 'holdout', source: 'unassigned', sampleSize: 0, rescued: 0, failed: 0, rescueEligibleSampleSize: 0, applied: 0, succeeded: 0, rescueRate: { value: null, numerator: 0, denominator: 0, confidenceInterval: null }, successRate: { value: null, numerator: 0, denominator: 0, confidenceInterval: null }, episodeIds: [] },
      },
      pairedComparison: { pairKey: 'workflow-flow-run-node-failure-signature', pairCount: 0, comparablePairCount: 0, candidateWins: 0, baselineWins: 0, ties: 0, effect: null, confidenceInterval: null },
      references: { episodeRefs: [], traceRefs: [], artifactRefs: [], truncated: false },
      availability: { status: 'partial', reason: null, assignedEpisodes: 1, unassignedEpisodes: 0 },
    } as never
    api.get
      .mockResolvedValueOnce({ experiment })
      .mockRejectedValueOnce(new Error('snapshot changed; retry'))
      .mockResolvedValueOnce({ experiment })
    api.exportUrl.mockReturnValue('/export?format=json')

    render(<GuardianRsiExperimentPaperView workflowId="wf-1" />)
    await waitFor(() => expect(api.get).toHaveBeenCalledWith({ workflowId: 'wf-1' }))
    fireEvent.change(screen.getByLabelText('开始时间'), { target: { value: '2026-12-01T12:00' } })
    fireEvent.change(screen.getByLabelText('结束时间'), { target: { value: '2026-12-01T12:30' } })
    fireEvent.click(screen.getByRole('button', { name: '重新查询' }))

    const boundedQuery = {
      workflowId: 'wf-1',
      fromMs: new Date('2026-12-01T12:00').getTime(),
      toMs: new Date('2026-12-01T12:30').getTime(),
    }
    await waitFor(() => expect(api.get).toHaveBeenLastCalledWith(boundedQuery))
    expect(await screen.findByText(/snapshot changed; retry/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '重新查询' }))
    await waitFor(() => expect(api.get).toHaveBeenLastCalledWith(boundedQuery))
    expect(api.get).toHaveBeenCalledTimes(3)
    expect(await screen.findByText('Paired effect (candidate − baseline)')).toBeInTheDocument()
  })

})
