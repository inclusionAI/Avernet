// @vitest-environment jsdom
import React from 'react'
import { afterEach, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'

const queryHooks = vi.hoisted(() => ({
  user: vi.fn(() => ({ userId: 'user-1', isAdmin: false })),
  workflows: vi.fn(() => ({
    data: [
      { workflow_id: 'wf-1', workflow_title: '示例工作流', run_count: 4, last_status: 'succeeded', last_run_at: 1, updated_at: 1 },
    ],
    isLoading: false,
    isError: false,
    error: null,
    refetch: vi.fn(),
  })),
}))
const guardianRsiApi = vi.hoisted(() => ({ getStats: vi.fn(), listEpisodes: vi.fn() }))

vi.mock('../../api/hooks', () => ({
  useWorkflowTypes: queryHooks.workflows,
  useCreateWorkflow: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useCloneWorkflow: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useEvolveDiagnoses: () => ({ data: { diagnoses: [] } }),
  useEvolveSuggestions: () => ({ data: { suggestions: [] } }),
  useEvolveLessons: () => ({ data: { lessons: [] } }),
}))
vi.mock('../../api/guardian-rsi', () => ({ guardianRsiApi }))
vi.mock('@avernet/clawweb-shared/web/api/client', () => ({
  api: { workflows: { get: async (id: string) => ({ id, title: id, version: '1', nodes: [] }) } },
  fetchJson: async (url: string, init?: RequestInit) => {
    const match = /^\/api\/workflows\/([^/]+)\/editor-draft$/.exec(url)
    if (!match || init?.method !== 'GET') throw new Error(`Unexpected request: ${url}`)
    const id = decodeURIComponent(match[1])
    return { workflowId: id, packId: null, specJson: JSON.stringify({ id, title: id, version: '1', nodes: [] }), draftToken: 'a'.repeat(64) }
  },
}))
vi.mock('@avernet/clawweb-shared/web/hooks/useClientUser', async (importOriginal) => ({
  ...await importOriginal<typeof import('@avernet/clawweb-shared/web/hooks/useClientUser')>(),
  useClientUser: vi.fn(() => ({ user: queryHooks.user(), authState: 'ready' })),
}))
vi.mock('../../components/workflow-workspace/OverviewTab', () => ({ default: () => <div>运行概览内容</div> }))
vi.mock('../../components/workflow-workspace/WorkflowCompressionView', () => ({ default: () => <div>工作流压缩大盘内容</div> }))
vi.mock('../../components/workflow-workspace/ContextCompressionExperimentView', () => ({ default: () => <div>上下文压缩实验内容</div> }))
vi.mock('../../components/workflow-workspace/EditorTab', () => ({ default: () => <div>编辑器内容</div> }))
vi.mock('../../components/workflow-workspace/ManagementTab', () => ({ default: () => <div>管理内容</div> }))
vi.mock('../../components/workflow-workspace/EvolutionTab', () => ({ default: () => <div>护航内容</div> }))
vi.mock('../../components/workflow-workspace/ApprovalWorkbench', () => ({ default: () => <div>审批工作台内容</div> }))
vi.mock('../../components/workflow-workspace/ApprovalTodoAdmin', () => ({ default: () => <div>待办管理内容</div> }))
vi.mock('../Dashboard', () => ({ default: () => <div>管理员大盘内容</div> }))

import WorkflowWorkspace from '../WorkflowWorkspace'

afterEach(() => {
  queryHooks.user.mockReset()
  vi.clearAllMocks()
  vi.unstubAllGlobals()
})

it('uses the real workflow Guardian dashboard after a non-admin scope=all fallback', async () => {
  guardianRsiApi.getStats.mockResolvedValue({ stats: {
    total: 0, received: 0, applied: 0, succeeded: 0, failed: 0, rescued: 0,
    notApplied: 0, analysisDegraded: 0, proposed: 0, settled: 0, unverified: 0,
    appliedRate: 0, successRate: 0, rescueRate: 0, byAction: [], byResolution: [],
  } })
  guardianRsiApi.listEpisodes.mockResolvedValue({ total: 0, limit: 30, offset: 0, episodes: [] })

  render(<MemoryRouter initialEntries={['/workflows/workspace?workflowId=wf-1&tab=guardian-rsi&scope=all']}><WorkflowWorkspace /></MemoryRouter>)

  expect(await screen.findByText('Guardian RSI 运行时护航')).toBeTruthy()
  expect(screen.getByText(/Workflow：wf-1/)).toBeTruthy()
  expect(screen.queryByText('全局视图（仅管理员）')).toBeNull()
  expect(guardianRsiApi.getStats).toHaveBeenCalledWith({ workflowId: 'wf-1' })
  expect(guardianRsiApi.listEpisodes).toHaveBeenCalledWith({ workflowId: 'wf-1', limit: 30 })
})

it.each([
  [true, '&scope=all'],
  [true, ''],
  [false, ''],
  [false, '&scope=all'],
] as const)('hides both Guardian views and falls back on unsupported hosts (admin=%s, scope=%s)', (isAdmin, scope) => {
  queryHooks.user.mockReturnValue({ userId: 'user-1', isAdmin })
  const path = `/workflows/workspace?workflowId=wf-1&tab=guardian-rsi${scope}`
  render(<MemoryRouter initialEntries={[path]}><WorkflowWorkspace guardianRsiEnabled={false} /></MemoryRouter>)

  expect(screen.getByText('运行概览内容')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /Guardian RSI/ })).not.toBeInTheDocument()
  expect(guardianRsiApi.getStats).not.toHaveBeenCalled()
  expect(guardianRsiApi.listEpisodes).not.toHaveBeenCalled()
})
