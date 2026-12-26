import { render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'

// Negative counterexample pair for the auto-fired evolution-knowledge queries:
// a user viewing a shared-Bot run of a restricted workflow has run scope but
// no owner-level workflow view grant. The knowledge GETs must stay disabled
// (no guaranteed-403 request) and the panel must degrade with a note.

const diagnosesSpy = vi.fn(() => ({ data: undefined, isLoading: false }))
const suggestionsSpy = vi.fn(() => ({ data: undefined, isLoading: false }))
let workflowAccess: { canView: boolean } = { canView: false }

vi.mock('../../api/hooks', () => ({
  useFlowRun: () => ({
    data: {
      run: {
        flow_id: 'flow-shared-run',
        workflow_id: 'wf-shared-restricted',
        workflow_title: '共享工作流',
        status: 'failed',
        evolution_analysis_status: 'completed',
        node_count: 1,
        succeeded_count: 0,
        failed_count: 1,
        started_at: 1,
      },
      nodes: [],
    },
    isLoading: false,
    isError: false,
    error: null,
    refetch: vi.fn(),
  }),
  useDbWorkflow: () => ({ data: { nodes: [] } }),
  useEvolveDiagnoses: (params: { workflowId: string; enabled?: boolean }) => diagnosesSpy(params),
  useEvolveSuggestions: (params: { workflowId: string; enabled?: boolean }) => suggestionsSpy(params),
  useAnalyzeRun: () => ({ mutate: vi.fn(), isPending: false, isError: false, error: null }),
  useResetAnalysisRun: () => ({ mutate: vi.fn(), isPending: false }),
  useAnalysisProgress: () => ({ data: null, isError: false }),
  useRunEvolutionAnalysis: () => ({ data: null, isLoading: false, isError: false, error: null, refetch: vi.fn() }),
}))

vi.mock('@avernet/clawweb-shared/web/api/hooks', () => ({
  useFlowApprovals: () => ({ data: { items: [] }, isLoading: false }),
  useWorkflowAccess: (workflowId: string | null) => ({
    data: workflowId ? { workflowId, canView: workflowAccess.canView, canEdit: workflowAccess.canView, canExecute: workflowAccess.canView, canDeploy: false } : undefined,
    isFetched: true,
  }),
}))

vi.mock('../../components/RunSummaryHeader', () => ({ default: () => <div>运行摘要</div> }))
vi.mock('../../components/SubworkflowLinks', () => ({ default: () => null, UnattributedSubworkflowLinks: () => null, SubworkflowProvider: ({ children }: { children: React.ReactNode }) => children }))
vi.mock('../../components/NodeExecutionList', () => ({ default: () => <div>节点列表</div> }))
vi.mock('../../components/RunDagView', () => ({ default: () => <div>DAG</div> }))
vi.mock('../../components/ErrorState', () => ({ default: ({ message }: { message: string }) => <div>{message}</div> }))
vi.mock('../../components/SimpleRunLogsPanel', () => ({ default: () => <div>日志</div> }))
vi.mock('../../components/AnalysisModal', () => ({ default: () => <div>节点分析</div> }))
vi.mock('../../components/InterventionPanel', () => ({ default: () => <div>人工干预</div> }))
vi.mock('../../components/AnalyzeRunBotModal', () => ({ default: () => null }))

import RunDetail from '../RunDetail'

function renderRunDetail() {
  render(
    <MemoryRouter initialEntries={['/runs/flow-shared-run']}>
      <Routes><Route path="/runs/:flowId" element={<RunDetail />} /></Routes>
    </MemoryRouter>,
  )
}

describe('run detail evolution knowledge access gating', () => {
  it('keeps knowledge queries disabled and degrades the panel when the user lacks workflow view access', () => {
    workflowAccess = { canView: false }
    renderRunDetail()

    expect(diagnosesSpy).toHaveBeenCalled()
    expect(suggestionsSpy).toHaveBeenCalled()
    const diagnosesArgs = diagnosesSpy.mock.calls.at(-1)![0] as { workflowId: string; enabled: boolean }
    const suggestionsArgs = suggestionsSpy.mock.calls.at(-1)![0] as { workflowId: string; enabled: boolean }
    expect(diagnosesArgs.workflowId).toBe('wf-shared-restricted')
    expect(diagnosesArgs.enabled).toBe(false)
    expect(suggestionsArgs.workflowId).toBe('wf-shared-restricted')
    expect(suggestionsArgs.enabled).toBe(false)
    expect(screen.getByText('当前账号对该工作流的诊断与建议数据无查看权限')).toBeInTheDocument()
  })

  it('fires knowledge queries when workflow view access is granted', () => {
    diagnosesSpy.mockClear()
    suggestionsSpy.mockClear()
    workflowAccess = { canView: true }
    renderRunDetail()

    const diagnosesArgs = diagnosesSpy.mock.calls.at(-1)![0] as { workflowId: string; enabled: boolean }
    const suggestionsArgs = suggestionsSpy.mock.calls.at(-1)![0] as { workflowId: string; enabled: boolean }
    expect(diagnosesArgs.enabled).toBe(true)
    expect(suggestionsArgs.enabled).toBe(true)
    expect(screen.queryByText('当前账号对该工作流的诊断与建议数据无查看权限')).not.toBeInTheDocument()
    // Default knowledge summary stays visible for authorized users.
    expect(screen.getByText('当前运行暂无诊断或建议')).toBeInTheDocument()
  })
})
