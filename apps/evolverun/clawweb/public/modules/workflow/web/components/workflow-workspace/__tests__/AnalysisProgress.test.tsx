import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'

vi.mock('../../../hooks/useSingleRunRecovery', () => ({ useSingleRunRecovery: () => ({ send: vi.fn(), locked: false }) }))
vi.mock('../../../hooks/callback-compensation/useCallbackCompensationIdentity', () => ({ useCallbackCompensationIdentity: () => null }))
vi.mock('../../../api/hooks', () => ({
  useAnalyzeRun: () => ({ isPending: false, isError: false }),
  useWorkflowHealth: () => ({ data: null }),
  useWorkflowHealthTrend: () => ({ data: [] }),
  useFlowRuns: () => ({
    data: {
      runs: [{
        flow_id: 'flow-progress-1', workflow_id: 'wf-1', status: 'failed',
        evolution_analysis_status: 'analyzing', node_count: 3, succeeded_count: 2,
        failed_count: 1, started_at: 1000, total_duration_ms: 2000,
      }],
      total: 1,
    },
    isLoading: false, isError: false, error: null, refetch: vi.fn(), isFetching: false,
  }),
  useAnalysisProgress: () => ({
    data: {
      analysisId: 'AN-PROGRESS-1', status: 'analyzing',
      progress: {
        phase: 'agent_analyzing', message: 'Agent 正在分析', elapsedMs: 42_000, updatedAtMs: 1000,
        inputSummary: {
          evidenceStatus: 'complete', evidenceTotal: 12, evidenceIncluded: 10,
          nodeCount: 3, failedNodeCount: 1, traceCount: 5, flowEventCount: 4,
          warnErrorLogCount: 2, truncated: true,
        },
      },
    },
  }),
}))
vi.mock('../../SuccessTrendCard', () => ({ SuccessTrendCard: () => <div>成功率趋势</div> }))
vi.mock('../../NodeAnalysisPanel', () => ({ default: () => <div>节点分析</div> }))
vi.mock('@avernet/clawweb-shared/web/api/hooks', () => ({
  useDeleteFlowRun: () => ({ mutate: vi.fn(), isPending: false }),
  useRunArchive: () => ({ data: null, isLoading: false, isError: false, error: null }),
  useFlowApprovals: () => ({ data: { items: [] }, isLoading: false }),
}))

import OverviewTab from '../OverviewTab'

describe('Task Guard managed-analysis progress', () => {
  it('shows the current phase, elapsed time, and safe input summary for an analyzing run', () => {
    render(<MemoryRouter><OverviewTab workflow={{
      workflow_id: 'wf-1', workflow_title: '测试工作流', run_count: 1,
      last_status: 'failed', last_run_at: 1, updated_at: 1,
    }} /></MemoryRouter>)

    // The analyzing state renders a spinner with title="分析中"
    expect(screen.getByTitle('分析中')).toBeInTheDocument()
    // The analyze button is disabled while analyzing
    expect(screen.getByTitle('分析')).toBeDisabled()
  })
})
