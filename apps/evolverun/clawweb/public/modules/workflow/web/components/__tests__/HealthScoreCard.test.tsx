import { render, screen } from '@testing-library/react'
import type { WorkflowHealth } from '@avernet/clawweb-shared/web/types'
import { describe, expect, it, vi } from 'vitest'
import { HealthScoreCard } from '../HealthScoreCard'

const { useWorkflowHealth } = vi.hoisted(() => ({ useWorkflowHealth: vi.fn() }))
vi.mock('@avernet/workflow/web/api/hooks', () => ({
  useWorkflowHealth,
  useWorkflowHealthTrend: () => ({ data: [] }),
}))

const noNodes: WorkflowHealth = {
  overallScore: null, successRate: null, nodeFailureRate: null, p95DurationMs: null, retryRate: null,
  totalTokens: null, bottleneckNode: null, fragileNode: null, recommendation: '暂无节点观测',
}

function metric(label: string) {
  return screen.getByText(label).nextElementSibling
}

describe('HealthScoreCard', () => {
  it.each([[66.7, '66.7%'], [0, '0%'], [null, '—']] as const)(
    'keeps terminal success rate %s independent of missing node observations', (successRate, expected) => {
      useWorkflowHealth.mockReturnValue({ data: { ...noNodes, successRate } })
      render(<HealthScoreCard workflowId="wf" />)

      expect(screen.getByText('暂无评分')).toBeInTheDocument()
      expect(screen.queryByText('需修复')).not.toBeInTheDocument()
      expect(metric('成功率')).toHaveTextContent(expected)
      for (const label of ['节点失败率', 'P95 耗时', '平均重试']) expect(metric(label)).toHaveTextContent('—')
    },
  )

  it('still shows measured zeroes, including a real low score', () => {
    useWorkflowHealth.mockReturnValue({ data: { ...noNodes, overallScore: 0, successRate: 0, nodeFailureRate: 0, p95DurationMs: 0, retryRate: 0 } })
    render(<HealthScoreCard workflowId="wf" />)

    expect(screen.getByText('需修复')).toBeInTheDocument()
    expect(screen.getByText('/100').previousElementSibling).toHaveTextContent(/^0$/)
    expect(metric('节点失败率')).toHaveTextContent('0%')
    expect(metric('P95 耗时')).toHaveTextContent('0ms')
    expect(metric('平均重试')).toHaveTextContent(/^0$/)
  })
})
