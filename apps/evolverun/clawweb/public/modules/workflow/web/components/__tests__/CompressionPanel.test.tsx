import { cleanup, render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { CompressionObservation } from '../../api/hooks'

vi.mock('../../api/hooks', () => ({
  useCompressionDashboard: vi.fn(),
  useRunCompression: vi.fn(),
}))

import { useCompressionDashboard, useRunCompression } from '../../api/hooks'
import CompressionPanel, { CompressionAlgorithmComparison, CompressionObservabilityCard, WorkflowCompressionDashboard } from '../CompressionPanel'

const runCompressionMock = vi.mocked(useRunCompression)
const compressionDashboardMock = vi.mocked(useCompressionDashboard)

function runQuery(overrides: Partial<ReturnType<typeof useRunCompression>> = {}) {
  return {
    data: { available: true, events: [] },
    isLoading: false,
    isFetching: false,
    isError: false,
    error: null,
    ...overrides,
  } as ReturnType<typeof useRunCompression>
}

function dashboardQuery(overrides: Partial<ReturnType<typeof useCompressionDashboard>> = {}) {
  return {
    data: {
      available: true,
      summary: {
        eventCount: 0,
        compressedEventCount: 0,
        effectiveEventCount: 0,
        fallbackCount: 0,
        inputTokens: 0,
        outputTokens: 0,
        savedTokens: 0,
        averageRatio: null,
        averageDurationMs: null,
        algorithms: [],
      },
    },
    isLoading: false,
    isFetching: false,
    isError: false,
    error: null,
    ...overrides,
  } as ReturnType<typeof useCompressionDashboard>
}

function renderPanel() {
  return render(<CompressionPanel flowId="flow-compression-1" />)
}

const formatNumber = (value: number) => new Intl.NumberFormat('zh-CN').format(value)

afterEach(() => {
  cleanup()
  vi.resetAllMocks()
})

beforeEach(() => {
  runCompressionMock.mockReturnValue(runQuery())
  compressionDashboardMock.mockReturnValue(dashboardQuery())
})

describe('CompressionPanel', () => {
  it('shows loading placeholders while the run observation query is loading', () => {
    runCompressionMock.mockReturnValue(runQuery({ isLoading: true, isFetching: true }))

    const { container } = renderPanel()
    const panel = screen.getByRole('region', { name: '上下文压缩' })

    expect(within(panel).getByText('刷新中…')).toBeInTheDocument()
    expect(container.querySelectorAll('.animate-pulse')).toHaveLength(3)
    expect(within(panel).queryByText('暂无上下文压缩事件')).not.toBeInTheDocument()
  })

  it('explains when the compression read API is unavailable', () => {
    runCompressionMock.mockReturnValue(runQuery({
      data: {
        available: false,
        events: [],
        reason: '当前部署未接入压缩观测读取 API',
      },
    }))

    renderPanel()

    expect(screen.getByText('上下文压缩观测暂不可用')).toBeInTheDocument()
    expect(screen.getByText('当前部署未接入压缩观测读取 API')).toBeInTheDocument()
  })

  it('shows the empty state when the run has no recorded compression events', () => {
    renderPanel()

    expect(screen.getByText('暂无上下文压缩事件')).toBeInTheDocument()
    expect(screen.getByText('当前运行没有已记录的压缩事件。')).toBeInTheDocument()
    expect(screen.queryByText('观测事件')).not.toBeInTheDocument()
  })

  it('marks displayed run metrics as partial when the observation read is capped', () => {
    runCompressionMock.mockReturnValue(runQuery({ data: {
      available: true,
      truncated: true,
      events: [{ eventId: 'first-page', primary: true, inputTokens: 100, outputTokens: 60 }],
    } }))

    renderPanel()

    expect(screen.getByRole('status')).toHaveTextContent('仅展示并统计已读取的压缩观测，不代表整个运行。')
    expect(screen.getByText('输入 token').parentElement).toHaveTextContent('100')
  })

  it('renders aggregate metrics from structured compression events', () => {
    const events: CompressionObservation[] = [
      {
        eventId: 'compression-effective',
        phase: '压缩完成',
        algorithmId: 'summary-v1',
        inputTokens: 1_200,
        outputTokens: 800,
        effectiveInPrompt: true,
        stepsApplied: ['summarize'],
      },
      {
        eventId: 'compression-fallback',
        phase: '压缩回退',
        algorithmId: 'summary-v1',
        inputTokens: 300,
        outputTokens: 250,
        savedTokens: 50,
        fallbackReason: '预算不足',
      },
    ]
    runCompressionMock.mockReturnValue(runQuery({ data: { available: true, events } }))

    renderPanel()
    const panel = screen.getByRole('region', { name: '上下文压缩' })

    expect(within(panel).getByText('观测事件')).toBeInTheDocument()
    expect(within(panel).getByText('2')).toBeInTheDocument()
    expect(within(panel).getByText(formatNumber(1_500))).toBeInTheDocument()
    expect(within(panel).getByText(formatNumber(450))).toBeInTheDocument()
    expect(within(panel).getByText('压缩完成')).toBeInTheDocument()
    expect(within(panel).getByText('压缩回退')).toBeInTheDocument()
    expect(within(panel).getAllByText('summary-v1')).toHaveLength(2)
    expect(within(panel).getByText('预算不足')).toBeInTheDocument()
  })

  it('keeps phase detail visible without adding it to primary token or cost totals', () => {
    const events: CompressionObservation[] = [
      {
        eventId: 'compression-primary',
        source: 'structuredContext.stats',
        primary: true,
        inputTokens: 100,
        outputTokens: 60,
        savedTokens: 40,
        prefixCacheDestructionLoss: 2,
        contextAssemblyRetryCost: 3,
        replayCallCost: 4,
        humanWaitCost: 5,
      },
      {
        eventId: 'compression-phase',
        source: 'session.phase',
        primary: false,
        phase: 'detail phase',
        inputTokens: 1_000,
        outputTokens: 1,
        savedTokens: 999,
        prefixCacheDestructionLoss: 100,
        contextAssemblyRetryCost: 100,
        replayCallCost: 100,
        humanWaitCost: 100,
      },
    ]
    runCompressionMock.mockReturnValue(runQuery({ data: { available: true, events } }))

    renderPanel()

    const panel = screen.getByRole('region', { name: '上下文压缩' })
    const inputMetric = within(panel).getByText('输入 token').parentElement as HTMLElement
    const savedMetric = within(panel).getByText('节省 token').parentElement as HTMLElement
    expect(inputMetric).toHaveTextContent('100')
    expect(inputMetric).not.toHaveTextContent('1,100')
    expect(savedMetric).toHaveTextContent('40')
    expect(savedMetric).not.toHaveTextContent('1,039')
    expect(within(panel).getByText('detail phase')).toBeInTheDocument()

    const benefit = within(panel).getByRole('region', { name: '压缩收益' })
    expect(benefit).toHaveTextContent('9 tokens')
    expect(benefit).not.toHaveTextContent('309 tokens')
  })

  it('does not promote explicitly labeled legacy phase rows when primary is absent', () => {
    const events: CompressionObservation[] = [
      {
        eventId: 'legacy-event',
        source: 'event',
        inputTokens: 100,
        outputTokens: 60,
        savedTokens: 40,
      },
      {
        eventId: 'legacy-phase',
        source: 'session.phase',
        phase: 'legacy detail',
        inputTokens: 1_000,
        outputTokens: 1,
        savedTokens: 999,
      },
    ]
    runCompressionMock.mockReturnValue(runQuery({ data: { available: true, events } }))

    renderPanel()

    const panel = screen.getByRole('region', { name: '上下文压缩' })
    const inputMetric = within(panel).getByText('输入 token').parentElement as HTMLElement
    expect(inputMetric).toHaveTextContent('100')
    expect(inputMetric).not.toHaveTextContent('1,100')
    expect(within(panel).getByText('legacy detail')).toBeInTheDocument()
  })

  it('renders skipped and error lifecycle statuses distinctly', () => {
    const events: CompressionObservation[] = [
      { eventId: 'compression-skipped', phase: '预算判断', status: 'skipped', skipReason: 'under-budget' },
      { eventId: 'compression-error', phase: '压缩异常', status: 'error' },
    ]
    runCompressionMock.mockReturnValue(runQuery({ data: { available: true, events } }))

    renderPanel()

    const articles = screen.getAllByRole('article')
    const skippedArticle = articles.find((article) => article.textContent?.includes('预算判断'))
    const errorArticle = articles.find((article) => article.textContent?.includes('压缩异常'))
    expect(skippedArticle).toBeDefined()
    expect(errorArticle).toBeDefined()
    expect(within(skippedArticle as HTMLElement).getByText('skipped')).toBeInTheDocument()
    expect(within(skippedArticle as HTMLElement).getByText('跳过：under-budget')).toBeInTheDocument()
    expect(within(errorArticle as HTMLElement).getByText('error')).toBeInTheDocument()
  })

  it('does not render raw prompt or tool output content', () => {
    const rawPrompt = 'RAW_PROMPT_SHOULD_NOT_RENDER'
    const rawToolOutput = 'RAW_TOOL_OUTPUT_SHOULD_NOT_RENDER'
    const event = {
      eventId: 'compression-safe-event',
      phase: '压缩完成',
      inputTokens: 100,
      outputTokens: 50,
      prompt: rawPrompt,
      toolOutput: rawToolOutput,
    } as CompressionObservation & { prompt: string; toolOutput: string }
    runCompressionMock.mockReturnValue(runQuery({ data: { available: true, events: [event] } }))

    renderPanel()

    expect(screen.getByText('结构化观测事件 · 不展示原始 prompt 或工具输出')).toBeInTheDocument()
    expect(screen.queryByText(rawPrompt)).not.toBeInTheDocument()
    expect(screen.queryByText(rawToolOutput)).not.toBeInTheDocument()
    expect(document.body.textContent).not.toContain(rawPrompt)
    expect(document.body.textContent).not.toContain(rawToolOutput)
  })

  it('uses fallback and effective state labels for their corresponding events', () => {
    const events: CompressionObservation[] = [
      {
        eventId: 'compression-fallback',
        phase: '回退事件',
        fallbackReason: '压缩结果未采用',
        effectiveInPrompt: true,
      },
      {
        eventId: 'compression-effective',
        phase: '生效事件',
        effectiveInPrompt: true,
      },
    ]
    runCompressionMock.mockReturnValue(runQuery({ data: { available: true, events } }))

    renderPanel()

    const articles = screen.getAllByRole('article')
    const fallbackArticle = articles.find((article) => article.textContent?.includes('回退事件'))
    const effectiveArticle = articles.find((article) => article.textContent?.includes('生效事件'))
    expect(fallbackArticle).toBeDefined()
    expect(effectiveArticle).toBeDefined()
    expect(within(fallbackArticle as HTMLElement).getByText('fallback')).toBeInTheDocument()
    expect(within(fallbackArticle as HTMLElement).queryByText('effective')).not.toBeInTheDocument()
    expect(within(effectiveArticle as HTMLElement).getByText('effective')).toBeInTheDocument()
    expect(within(effectiveArticle as HTMLElement).queryByText('fallback')).not.toBeInTheDocument()
    expect(screen.getByText('压缩结果未采用')).toBeInTheDocument()
    expect(screen.getAllByText('已进入 prompt')).toHaveLength(2)
  })
})

describe('CompressionAlgorithmComparison', () => {
  it('exposes the global algorithm benchmark comparison as a dedicated dashboard', () => {
    compressionDashboardMock.mockReturnValue(dashboardQuery({
      data: {
        available: true,
        summary: {
          eventCount: 2,
          compressedEventCount: 2,
          effectiveEventCount: 1,
          fallbackCount: 1,
          inputTokens: 1_000,
          outputTokens: 500,
          savedTokens: 500,
          averageRatio: 0.5,
          averageDurationMs: 80,
          p50DurationMs: 60,
          p95DurationMs: 120,
          algorithms: [{ algorithmId: 'summary-v2', count: 2, effectiveCount: 1, fallbackCount: 1 }],
        },
      },
    }))

    render(<CompressionAlgorithmComparison from={1} to={2} />)
    const card = screen.getByRole('region', { name: '上下文压缩算法压测对比' })
    expect(within(card).getByText('上下文压缩算法压测效果对比')).toBeInTheDocument()
    expect(within(card).getByText('全局算法对比')).toBeInTheDocument()
    expect(within(card).getByText('summary-v2 · 2')).toBeInTheDocument()
    expect(within(card).getAllByText('50.0%').length).toBeGreaterThanOrEqual(2)
  })
})

describe('CompressionObservabilityCard', () => {
  it('renders dashboard metrics and algorithms without raw content', () => {
    compressionDashboardMock.mockReturnValue(dashboardQuery({
      data: {
        available: true,
        summary: {
          eventCount: 4,
          compressedEventCount: 3,
          effectiveEventCount: 2,
          fallbackCount: 1,
          inputTokens: 4_000,
          outputTokens: 2_800,
          savedTokens: 1_200,
          averageRatio: 0.7,
          averageDurationMs: 125,
          algorithms: [{ algorithmId: 'summary-v1', count: 3 }],
        },
      },
    }))

    render(<CompressionObservabilityCard from={1} to={2} />)
    const card = screen.getByRole('region', { name: '上下文压缩观测' })

    expect(within(card).getByText('指标事件')).toBeInTheDocument()
    expect(within(card).getByText('4')).toBeInTheDocument()
    expect(within(card).getByText(formatNumber(1_200))).toBeInTheDocument()
    expect(within(card).getByText('70.0%')).toBeInTheDocument()
    expect(within(card).getByText('summary-v1 · 3')).toBeInTheDocument()
    expect(within(card).queryByText('RAW_PROMPT_SHOULD_NOT_RENDER')).not.toBeInTheDocument()
  })

  it('shows unavailable and empty dashboard states without inventing metrics', () => {
    compressionDashboardMock.mockReturnValue(dashboardQuery({
      data: {
        available: false,
        summary: {
          eventCount: null,
          compressedEventCount: null,
          effectiveEventCount: null,
          fallbackCount: null,
          inputTokens: null,
          outputTokens: null,
          savedTokens: null,
          averageRatio: null,
          averageDurationMs: null,
          algorithms: [],
        },
        reason: '当前部署未接入聚合 API',
      },
    }))

    const view = render(<CompressionObservabilityCard from={1} to={2} />)
    expect(screen.getByText('上下文压缩观测暂不可用')).toBeInTheDocument()
    expect(screen.getByText('当前部署未接入聚合 API')).toBeInTheDocument()

    compressionDashboardMock.mockReturnValue(dashboardQuery({
      data: {
        available: true,
        summary: {
          eventCount: 0,
          compressedEventCount: 0,
          effectiveEventCount: 0,
          fallbackCount: 0,
          inputTokens: 0,
          outputTokens: 0,
          savedTokens: 0,
          averageRatio: null,
          averageDurationMs: null,
          algorithms: [],
        },
      },
    }))
    view.rerender(<CompressionObservabilityCard from={1} to={2} />)

    expect(screen.getByText('暂无上下文压缩事件')).toBeInTheDocument()
    expect(screen.queryByText('平均压缩比')).not.toBeInTheDocument()
  })

  it('keeps unobserved workflow runs visible instead of treating missing evidence as zero compression', () => {
    compressionDashboardMock.mockReturnValue(dashboardQuery({
      data: {
        available: true,
        summary: {
          eventCount: 0,
          flowCount: 1,
          observedFlowCount: 0,
          unobservedRunCount: 1,
          totalRunCount: 1,
          compressedCount: 0,
          compressedEventCount: 0,
          effectiveEventCount: 0,
          fallbackCount: 0,
          inputTokens: 0,
          outputTokens: 0,
          savedTokens: 0,
          averageRatio: null,
          averageDurationMs: null,
          p50DurationMs: null,
          p95DurationMs: null,
          algorithms: [],
          instances: [{
            flowId: 'flow-unobserved',
            workflowId: 'workflow-7',
            eventCount: 0,
            observed: false,
            status: 'succeeded',
            algorithmIds: [],
            inputTokens: 0,
            outputTokens: 0,
            savedTokens: 0,
            averageRatio: null,
            averageDurationMs: null,
            effectiveCount: 0,
            fallbackCount: 0,
            compressedCount: 0,
            lastTimestamp: 1_700_000_000_000,
          }],
        },
      },
    }))

    render(
      <MemoryRouter>
        <WorkflowCompressionDashboard workflowId="workflow-7" from={10} to={20} />
      </MemoryRouter>,
    )

    expect(screen.getByText('观测覆盖率')).toBeInTheDocument()
    expect(screen.getByText('0.0%')).toBeInTheDocument()
    expect(screen.getByText('未观测')).toBeInTheDocument()
    expect(screen.getByText('flow-unobserved')).toBeInTheDocument()
    expect(screen.queryByText('暂无上下文压缩事件')).not.toBeInTheDocument()
  })

  it('renders the workflow-level instance table and passes workflow/time filters to the API', () => {
    compressionDashboardMock.mockReturnValue(dashboardQuery({
      data: {
        available: true,
        summary: {
          eventCount: 2,
          flowCount: 2,
          compressedCount: 2,
          compressedEventCount: 2,
          effectiveEventCount: 1,
          fallbackCount: 1,
          inputTokens: 300,
          outputTokens: 150,
          savedTokens: 150,
          averageRatio: 0.5,
          averageDurationMs: 20,
          p50DurationMs: 10,
          p95DurationMs: 30,
          algorithms: [{ algorithmId: 'dedup', count: 2, flowCount: 2, inputTokens: 300, outputTokens: 150, savedTokens: 150, averageRatio: 0.5, averageDurationMs: 20, compressedCount: 2, effectiveCount: 1, fallbackCount: 1 }],
          instances: [{ flowId: 'flow-42', workflowId: 'workflow-7', eventCount: 1, algorithmIds: ['dedup'], inputTokens: 200, outputTokens: 100, savedTokens: 100, averageRatio: 0.5, averageDurationMs: 20, effectiveCount: 1, fallbackCount: 0, compressedCount: 1, lastTimestamp: 1_700_000_000_000 }],
        },
      },
    }))

    render(
      <MemoryRouter>
        <WorkflowCompressionDashboard workflowId="workflow-7" from={10} to={20} />
      </MemoryRouter>,
    )

    expect(compressionDashboardMock).toHaveBeenCalledWith({ workflowId: 'workflow-7', from: 10, to: 20 })
    expect(screen.getByText('全部运行实例')).toBeInTheDocument()
    expect(screen.getByText('flow-42')).toBeInTheDocument()
    expect(screen.getByText('查看实例')).toBeInTheDocument()
  })

})
