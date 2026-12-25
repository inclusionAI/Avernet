import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { CompressionBenchResult } from '../../../api/hooks'

const benchMock = vi.hoisted(() => vi.fn())

vi.mock('../../../api/hooks', () => ({
  useCompressionBench: benchMock,
  useCompressionBenchDetail: benchMock,
}))

import ContextCompressionExperimentView from '../ContextCompressionExperimentView'

function query(overrides: Partial<CompressionBenchResult> = {}) {
  return {
    data: {
      available: true,
      runs: [],
      cases: [],
      metrics: [],
      ...overrides,
    },
    isLoading: false,
    isFetching: false,
    isError: false,
    error: null,
  } as ReturnType<typeof import('../../../api/hooks').useCompressionBench>
}

function LocationProbe() {
  const location = useLocation()
  return <output aria-label="location">{location.search}</output>
}

function renderView() {
  return render(
    <MemoryRouter initialEntries={['/workflows/workspace?workflowId=wf-1&tab=compression-experiment']}>
      <ContextCompressionExperimentView workflowId="wf-1" />
      <LocationProbe />
    </MemoryRouter>,
  )
}

beforeEach(() => {
  benchMock.mockReturnValue(query())
})

afterEach(() => {
  vi.resetAllMocks()
})

describe('ContextCompressionExperimentView', () => {
  it('renders run list, selected run detail, algorithm comparison and case metrics', () => {
    benchMock.mockReturnValue(query({
      runs: [{
        runId: 'bench-run-1',
        workflowId: 'wf-1',
        name: '摘要算法回归实验',
        status: 'completed',
        createdAt: 1_700_000_000_000,
        startedAt: 1_700_000_000_000,
        completedAt: 1_700_000_005_000,
        caseCount: 2,
        algorithmCount: 2,
      }, {
        runId: 'bench-run-2',
        workflowId: 'wf-1',
        status: 'running',
        caseCount: 0,
        algorithmCount: 0,
      }],
      cases: [{
        caseId: 'case-a',
        runId: 'bench-run-1',
        name: '长对话窗口',
        status: 'succeeded',
        algorithmId: 'summary-v1',
        inputTokens: 1_000,
        outputTokens: 400,
        savedTokens: 600,
        compressionRatio: 0.4,
        durationMs: 80,
      }, {
        caseId: 'case-b',
        runId: 'bench-run-1',
        name: '工具结果窗口',
        status: 'succeeded',
        algorithmId: 'summary-v2',
        inputTokens: 800,
        outputTokens: 300,
        savedTokens: 500,
        compressionRatio: 0.375,
        durationMs: 60,
      }],
      metrics: [{
        metricId: 'metric-a',
        runId: 'bench-run-1',
        caseId: 'case-a',
        algorithmId: 'summary-v1',
        metricName: 'compression_ratio',
        value: 0.4,
        unit: 'ratio',
        inputTokens: 1_000,
        outputTokens: 400,
        savedTokens: 600,
        compressionRatio: 0.4,
        durationMs: 80,
        qualityScore: 0.92,
        fallback: false,
        effective: true,
      }, {
        metricId: 'metric-b',
        runId: 'bench-run-1',
        caseId: 'case-b',
        algorithmId: 'summary-v2',
        metricName: 'quality_score',
        value: 0.88,
        unit: 'score',
        inputTokens: 800,
        outputTokens: 300,
        savedTokens: 500,
        compressionRatio: 0.375,
        durationMs: 60,
        qualityScore: 0.88,
        fallback: false,
        effective: true,
      }],
    }))

    renderView()

    expect(screen.getByRole('region', { name: '上下文压缩实验运行列表' })).toBeInTheDocument()
    expect(screen.getAllByText('摘要算法回归实验')).toHaveLength(2)
    expect(screen.getAllByText('bench-run-1')).toHaveLength(2)
    expect(screen.getByRole('region', { name: '上下文压缩实验运行详情' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: '算法对比' })).toBeInTheDocument()
    expect(screen.getAllByText('summary-v1').length).toBeGreaterThan(0)
    expect(screen.getAllByText('summary-v2').length).toBeGreaterThan(0)
    expect(screen.getByRole('region', { name: '实验 case 明细' })).toBeInTheDocument()
    expect(screen.getAllByText('长对话窗口')).toHaveLength(2)
    expect(screen.queryByText('结构化指标')).not.toBeInTheDocument()
    expect(screen.getByText('compression_ratio')).toBeInTheDocument()
  })

  it('updates the route when selecting a run and a case', () => {
    benchMock.mockReturnValue(query({
      runs: [{ runId: 'run-1', status: 'completed', caseCount: 1, algorithmCount: 1 }, { runId: 'run-2', status: 'completed', caseCount: 1, algorithmCount: 1 }],
      cases: [{ caseId: 'case-2', runId: 'run-2', name: '第二个 case', algorithmId: 'algo-2', inputTokens: 10, outputTokens: 5, savedTokens: 5, compressionRatio: 0.5, durationMs: 10 }],
      metrics: [],
    }))

    renderView()

    fireEvent.click(screen.getAllByRole('button', { name: '查看详情' })[1])
    expect(screen.getByLabelText('location')).toHaveTextContent('benchRunId=run-2')
    expect(screen.getAllByText('第二个 case')).toHaveLength(2)
    fireEvent.click(screen.getByRole('button', { name: '查看 case' }))
    expect(screen.getByLabelText('location')).toHaveTextContent('benchCaseId=case-2')
  })

  it('shows loading, unavailable and empty states without inventing benchmark rows', () => {
    benchMock.mockReturnValue(query({ available: false, reason: '实验数据源尚未部署' }))
    const view = renderView()
    expect(screen.getByText('上下文压缩实验暂不可用')).toBeInTheDocument()
    expect(screen.getByText('实验数据源尚未部署')).toBeInTheDocument()
    expect(screen.queryByText('暂无上下文压缩实验运行')).not.toBeInTheDocument()

    benchMock.mockReturnValue({ ...query(), data: undefined, isLoading: true })
    view.rerender(
      <MemoryRouter initialEntries={['/workflows/workspace?workflowId=wf-1&tab=compression-experiment']}>
        <ContextCompressionExperimentView workflowId="wf-1" />
      </MemoryRouter>,
    )
    expect(document.querySelectorAll('.animate-pulse')).toHaveLength(3)

    benchMock.mockReturnValue(query())
    view.rerender(
      <MemoryRouter initialEntries={['/workflows/workspace?workflowId=wf-1&tab=compression-experiment']}>
        <ContextCompressionExperimentView workflowId="wf-1" />
      </MemoryRouter>,
    )
    expect(screen.getByText('暂无上下文压缩实验运行')).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: '实验 case 明细' })).not.toBeInTheDocument()
  })
})
