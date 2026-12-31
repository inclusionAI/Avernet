import { act, render, screen, within, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { BrowserRouter, MemoryRouter, useLocation, useNavigate } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'

const queryHooks = vi.hoisted(() => ({
  diagnoses: vi.fn(() => ({ data: { diagnoses: [] } })),
  lessons: vi.fn(() => ({ data: { lessons: [] } })),
  user: vi.fn((): { userId: string; isAdmin: boolean; isBenchAdmin?: boolean } => ({ userId: 'admin-1', isAdmin: true })),
  workflows: vi.fn(() => ({
    data: [
      { workflow_id: 'wf-1', workflow_title: '示例工作流', run_count: 4, last_status: 'succeeded', last_run_at: 1, updated_at: 1 },
      { workflow_id: 'wf-2', workflow_title: '备用工作流', run_count: 2, last_status: 'failed', last_run_at: 2, updated_at: 2 },
    ],
    isLoading: false,
    isError: false,
    error: null,
    refetch: vi.fn(),
  })),
}))

vi.mock('../../api/hooks', () => ({
  useWorkflowTypes: queryHooks.workflows,
  useCreateWorkflow: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useCloneWorkflow: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useEvolveDiagnoses: queryHooks.diagnoses,
  useEvolveSuggestions: () => ({ data: { suggestions: [] } }),
  useEvolveLessons: queryHooks.lessons,
}))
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
vi.mock('../../components/workflow-workspace/ApprovalTodoAdmin', () => ({ default: vi.fn(() => <div>待办管理内容</div>) }))
vi.mock('../Dashboard', () => ({ default: () => <div>管理员大盘内容</div> }))
vi.mock('../GuardianRsiDashboard', () => ({
  default: ({ workflowId, globalMode }: { workflowId?: string; globalMode?: boolean }) => (
    <div>{globalMode ? 'Guardian RSI 全局内容' : `Guardian RSI 工作流 ${workflowId}`}</div>
  ),
}))

import { useClientUser, clearCachedClientUserForTests } from '@avernet/clawweb-shared/web/hooks/useClientUser'
import { deferred } from '../../test/deferred'
import WorkflowWorkspace from '../WorkflowWorkspace'
import ApprovalTodoAdmin from '../../components/workflow-workspace/ApprovalTodoAdmin'
import { useEditorStore } from '../../editor/store'
afterEach(() => {
  vi.restoreAllMocks()
  vi.mocked(useClientUser).mockReset()
  clearCachedClientUserForTests()
  delete window.__TERN__
  vi.unstubAllGlobals()
  queryHooks.user.mockReset()
  queryHooks.workflows.mockReset()
  vi.mocked(ApprovalTodoAdmin).mockClear()
  useEditorStore.setState(useEditorStore.getInitialState(), true)
})

function LocationProbe() {
  const location = useLocation()
  const navigate = useNavigate()
  return <><button onClick={() => navigate(-1)}>浏览器后退</button><output aria-label="workspace-location">{location.search}</output></>
}

function renderWorkspace(path = '/workflows/workspace?workflowId=wf-1&tab=evolution&evoTab=suggestions') {
  render(<MemoryRouter initialEntries={[path]}><WorkflowWorkspace /><LocationProbe /></MemoryRouter>)
}

describe('unified task escort navigation', () => {
  it('opens the run overview when no tab is specified', () => {
    renderWorkspace('/workflows/workspace?workflowId=wf-1')

    expect(screen.getByRole('button', { name: '运行概览' })).toHaveAttribute('aria-current', 'page')
    expect(screen.getByText('运行概览内容')).toBeInTheDocument()
    expect(queryHooks.diagnoses).not.toHaveBeenCalled()
    expect(queryHooks.lessons).not.toHaveBeenCalled()
  })

  it('passes the workspace default workflow to Guardian RSI when the URL omits workflowId', () => {
    renderWorkspace('/workflows/workspace?tab=guardian-rsi')

    expect(screen.getByText('Guardian RSI 工作流 wf-1')).toBeInTheDocument()
  })

  it('opens the administrator Guardian RSI global view without a workflow', () => {
    queryHooks.workflows.mockReturnValue({ ...queryHooks.workflows(), data: [] })
    renderWorkspace('/workflows/workspace?tab=guardian-rsi&scope=all')

    expect(screen.getByRole('button', { name: 'Guardian RSI 全局' })).toHaveAttribute('aria-current', 'page')
    expect(screen.getByText('Guardian RSI 全局内容')).toBeInTheDocument()
    expect(screen.queryByText('暂无可访问的工作流')).not.toBeInTheDocument()
  })

  it('falls back to the workflow Guardian RSI view for non-admin global deep links', () => {
    queryHooks.user.mockReturnValue({ userId: 'user-1', isAdmin: false })
    renderWorkspace('/workflows/workspace?tab=guardian-rsi&scope=all')

    expect(screen.queryByRole('button', { name: 'Guardian RSI 全局' })).not.toBeInTheDocument()
    expect(screen.getByText('Guardian RSI 工作流 wf-1')).toBeInTheDocument()
  })

  it('opens the workflow-level compression dashboard as an independent workspace view', async () => {
    renderWorkspace('/workflows/workspace?workflowId=wf-1&tab=compression')

    expect(screen.getByRole('button', { name: '上下文压缩' })).toHaveAttribute('aria-current', 'page')
    expect(screen.getByText('工作流压缩大盘内容')).toBeInTheDocument()
  })

  it.each([true, false])('opens the global experiment deep link with no accessible workflow (platform admin: %s)', (isAdmin) => {
    queryHooks.user.mockReturnValue({ userId: 'admin-1', isAdmin, isBenchAdmin: !isAdmin })
    queryHooks.workflows.mockReturnValue({ ...queryHooks.workflows(), data: [] })
    renderWorkspace('/workflows/workspace?tab=compression-experiment&benchRunId=bench-1')

    expect(screen.getByRole('button', { name: '上下文压缩实验' })).toHaveAttribute('aria-current', 'page')
    expect(screen.getByText('上下文压缩实验内容')).toBeInTheDocument()
    expect(screen.queryByText('暂无可访问的工作流')).not.toBeInTheDocument()
    expect(screen.getByLabelText('workspace-location')).not.toHaveTextContent('workflowId=')
  })

  it('does not require the workflow list to load successfully for the global experiment', () => {
    queryHooks.workflows.mockReturnValue({ ...queryHooks.workflows(), data: [], isError: true })
    renderWorkspace('/workflows/workspace?workflowId=legacy&tab=compression-experiment')
    expect(screen.getByText('上下文压缩实验内容')).toBeInTheDocument()
    expect(screen.queryByText('加载工作流失败')).not.toBeInTheDocument()
  })

  it('clears workflow scope when opening the experiment from a workflow', async () => {
    renderWorkspace('/workflows/workspace?workflowId=wf-2&tab=evolution&evoTab=diagnosis&runId=workflow-run')
    await userEvent.click(screen.getByRole('button', { name: '上下文压缩实验' }))
    expect(screen.getByLabelText('workspace-location').textContent).toBe('?tab=compression-experiment')
    expect(screen.queryByRole('button', { name: /切换工作流/ })).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: '运行概览' }))
    expect(screen.getByLabelText('workspace-location')).toHaveTextContent('workflowId=wf-2')
  })

  it('does not switch editor workflows when browser history returns to a legacy experiment URL', async () => {
    const originalUrl = window.location.href
    const originalState = window.history.state
    window.history.replaceState({ idx: 0, key: 'experiment' }, '', '/workflows/workspace?workflowId=wf-1&tab=compression-experiment&benchRunId=bench-1')
    window.history.pushState({ idx: 1, key: 'workflow' }, '', '/workflows/workspace?workflowId=wf-2&tab=overview')
    const { unmount } = render(<BrowserRouter><WorkflowWorkspace /><LocationProbe /></BrowserRouter>)
    try {
      const sessionId = useEditorStore.getState().sessionId
      act(() => window.history.back())
      expect(await screen.findByText('上下文压缩实验内容')).toBeInTheDocument()
      expect(screen.getByLabelText('workspace-location')).toHaveTextContent('benchRunId=bench-1')
      expect(useEditorStore.getState().sessionId).toBe(sessionId)
      act(() => window.history.forward())
      expect(await screen.findByRole('button', { name: /切换工作流.*备用工作流/ })).toBeInTheDocument()
      expect(useEditorStore.getState().sessionId).toBe(sessionId)
    } finally {
      unmount()
      window.history.replaceState(originalState, '', originalUrl)
    }
  })

  it('does not mount an experiment deep link for users without either role', () => {
    queryHooks.user.mockReturnValue({ userId: 'personal-user', isAdmin: false, isBenchAdmin: false })
    renderWorkspace('/workflows/workspace?tab=compression-experiment&benchRunId=bench-1')
    expect(screen.queryByRole('button', { name: '上下文压缩实验' })).not.toBeInTheDocument()
    expect(screen.queryByText('上下文压缩实验内容')).not.toBeInTheDocument()
    expect(screen.getByText('运行概览内容')).toBeInTheDocument()
  })

  it('does not preload full evolution lists for sidebar counts', () => {
    renderWorkspace('/workflows/workspace?workflowId=wf-1&tab=evolution&evoTab=diagnosis')
    expect(queryHooks.diagnoses).not.toHaveBeenCalled()
    expect(queryHooks.lessons).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: '问题与优化' })).toHaveAttribute('aria-current', 'page')
  })

  it('switches workflows from the page header instead of the sidebar', async () => {
    renderWorkspace('/workflows/workspace?workflowId=wf-1&view=version-comparison&baseline=159&current=160')

    const header = screen.getByRole('banner')
    await userEvent.click(within(header).getByRole('button', { name: /切换工作流.*示例工作流/ }))
    await userEvent.click(screen.getByRole('button', { name: /备用工作流.*wf-2/ }))

    await waitFor(() => expect(screen.getByLabelText('workspace-location')).toHaveTextContent('workflowId=wf-2'))
    expect(screen.getByLabelText('workspace-location')).not.toHaveTextContent('baseline=')
    expect(screen.getByLabelText('workspace-location')).not.toHaveTextContent('current=')
    expect(within(header).getByRole('button', { name: /切换工作流.*备用工作流/ })).toBeInTheDocument()
    expect(screen.queryByText('当前工作流')).not.toBeInTheDocument()
  })

  it('keeps workflow creation as a separate header action', async () => {
    renderWorkspace('/workflows/workspace?workflowId=wf-1')

    const header = screen.getByRole('banner')
    expect(within(header).getByRole('button', { name: '新建工作流' })).toBeInTheDocument()

    await userEvent.click(within(header).getByRole('button', { name: /切换工作流.*示例工作流/ }))
    expect(within(screen.getByRole('dialog', { name: '选择工作流' })).queryByRole('button', { name: '新建' })).not.toBeInTheDocument()
  })

  it('maps the legacy suggestion deep link to the combined issue and optimization view', () => {
    renderWorkspace()

    expect(screen.getByRole('button', { name: '问题与优化' })).toHaveAttribute('aria-current', 'page')
    expect(screen.queryByRole('button', { name: /优化建议/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '任务护航' })).not.toBeInTheDocument()
  })

  it('keeps bare legacy evolution links on the issue and optimization view', () => {
    renderWorkspace('/workflows/workspace?workflowId=wf-1&tab=evolution')

    expect(screen.getByRole('button', { name: '问题与优化' })).toHaveAttribute('aria-current', 'page')
    expect(screen.getByText('护航内容')).toBeInTheDocument()
  })

  it('opens the administrator dashboard inside the same workspace shell', async () => {
    renderWorkspace()

    await userEvent.click(screen.getByRole('button', { name: '数据大盘' }))

    await waitFor(() => expect(screen.getByLabelText('workspace-location')).toHaveTextContent('tab=dashboard'))
    expect(screen.getByText('管理员大盘内容')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '数据大盘' })).toHaveAttribute('aria-current', 'page')
  })

  it('navigates to todo administration without a workflow-scoped URL', async () => {
    renderWorkspace()
    const adminTab = screen.getByRole('button', { name: '待办管理' })
    expect(screen.getByRole('button', { name: '工作台' }).nextElementSibling).toBe(adminTab)
    await userEvent.click(adminTab)
    expect(screen.getByLabelText('workspace-location')).toHaveTextContent('tab=todo-admin')
    expect(screen.getByLabelText('workspace-location')).not.toHaveTextContent('workflowId=')
    expect(screen.getByLabelText('workspace-location')).not.toHaveTextContent('evoTab=')
    expect(adminTab).toHaveAttribute('aria-current', 'page')
    expect(screen.getByText('待办管理内容')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: '浏览器后退' }))
    expect(screen.getByText('护航内容')).toBeInTheDocument()
    expect(screen.queryByText('待办管理内容')).not.toBeInTheDocument()
  })

  it.each(['standalone', 'TERN', 'late TERN'])('resolves server-side roles on a fresh %s deep link', async host => {
    const actual = await vi.importActual<typeof import('@avernet/clawweb-shared/web/hooks/useClientUser')>('@avernet/clawweb-shared/web/hooks/useClientUser')
    vi.mocked(useClientUser).mockImplementation(actual.useClientUser)
    if (host === 'TERN') window.__TERN__ = { user: { outUserNo: 'operator' } }
    const auth = deferred<Response>()
    const fetcher = vi.fn(() => auth.promise)
    vi.stubGlobal('fetch', fetcher)
    renderWorkspace('/workflows/workspace?tab=todo-admin')
    expect(ApprovalTodoAdmin).not.toHaveBeenCalled()
    expect(screen.queryByText('审批工作台内容')).not.toBeInTheDocument()
    expect(fetcher).toHaveBeenCalledWith('/api/auth/me', expect.objectContaining({ credentials: 'include' }))
    if (host === 'late TERN') {
      window.__TERN__ = { user: { outUserNo: 'operator' } }
      await screen.findByText('尚未确认管理员权限。也可从左侧进入工作台。')
      expect(ApprovalTodoAdmin).not.toHaveBeenCalled()
    }
    auth.resolve(Response.json({ userId: 'operator', isAdmin: true }))
    expect(await screen.findByText('待办管理内容')).toBeInTheDocument()
    expect(fetcher).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('button', { name: '待办管理' })).toHaveAttribute('aria-current', 'page')
  })

  it('does not trust an admin flag claimed by the embedded identity', async () => {
    const actual = await vi.importActual<typeof import('@avernet/clawweb-shared/web/hooks/useClientUser')>('@avernet/clawweb-shared/web/hooks/useClientUser')
    vi.mocked(useClientUser).mockImplementation(actual.useClientUser)
    window.__TERN__ = { user: { clientUser: { userId: 'operator', isAdmin: true } } }
    const fetcher = vi.fn(async () => Response.json({ userId: 'operator', isAdmin: false }))
    vi.stubGlobal('fetch', fetcher)
    renderWorkspace('/workflows/workspace?tab=todo-admin')
    await waitFor(() => expect(fetcher).toHaveBeenCalled())
    expect(await screen.findByText('审批工作台内容')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '待办管理' })).not.toBeInTheDocument()
    expect(ApprovalTodoAdmin).not.toHaveBeenCalled()
  })

  it.each([false, true])('opens an admin deep link without workflows (list error: %s)', (isError) => {
    queryHooks.workflows.mockReturnValue({ ...queryHooks.workflows(), data: [], isError })
    renderWorkspace('/workflows/workspace?tab=todo-admin')
    expect(screen.getByRole('button', { name: '待办管理' })).toHaveAttribute('aria-current', 'page')
    expect(screen.getByText('待办管理内容')).toBeInTheDocument()
  })

  it.each([false, true])('keeps nonadmins on the workbench for todo-admin deep links (no workflows: %s)', (empty) => {
    queryHooks.user.mockReturnValue({ userId: 'user-1', isAdmin: false })
    if (empty) queryHooks.workflows.mockReturnValue({ ...queryHooks.workflows(), data: [] })
    renderWorkspace('/workflows/workspace?tab=todo-admin')
    expect(screen.queryByRole('button', { name: '待办管理' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '工作台' })).toHaveAttribute('aria-current', 'page')
    expect(screen.getByText('审批工作台内容')).toBeInTheDocument()
    expect(ApprovalTodoAdmin).not.toHaveBeenCalled()
  })
})

it('clears the displayed workflow versions after browser Back leaves a different local selection', async () => {
  renderWorkspace('/workflows/workspace?workflowId=wf-1&view=version-comparison&baseline=159&current=160')
  const chooseSecond = async () => {
    await userEvent.click(screen.getByRole('button', { name: /切换工作流.*示例工作流/ }))
    await userEvent.click(screen.getByRole('button', { name: /备用工作流.*wf-2/ }))
  }
  await chooseSecond()
  await waitFor(() => expect(screen.getByLabelText('workspace-location')).toHaveTextContent('workflowId=wf-2'))
  await userEvent.click(screen.getByRole('button', { name: '浏览器后退' }))
  expect(screen.getByLabelText('workspace-location')).toHaveTextContent('workflowId=wf-1')
  expect(screen.getByLabelText('workspace-location')).toHaveTextContent('baseline=159')
  await chooseSecond()
  await waitFor(() => expect(screen.getByLabelText('workspace-location')).toHaveTextContent('workflowId=wf-2'))
  expect(screen.getByLabelText('workspace-location')).not.toHaveTextContent('baseline=')
  expect(screen.getByLabelText('workspace-location')).not.toHaveTextContent('current=')
})

it('drops workflow-specific deep links when switching and preserves the original link on browser Back', async () => {
  renderWorkspace('/workflows/workspace?workflowId=wf-1&tab=evolution&repairTaskId=FIX-A&runId=RUN-A&analysisId=AN-A&issueSignature=timeout&baseline=1&current=2')
  await userEvent.click(screen.getByRole('button', { name: /切换工作流.*示例工作流/ }))
  await userEvent.click(screen.getByRole('button', { name: /备用工作流.*wf-2/ }))
  const location = screen.getByLabelText('workspace-location')
  await waitFor(() => expect(location).toHaveTextContent('workflowId=wf-2'))
  expect(location).toHaveTextContent('tab=evolution')
  for (const name of ['repairTaskId', 'runId', 'analysisId', 'issueSignature', 'baseline', 'current']) {
    expect(location).not.toHaveTextContent(`${name}=`)
  }
  await userEvent.click(screen.getByRole('button', { name: '浏览器后退' }))
  expect(location).toHaveTextContent('workflowId=wf-1')
  expect(location).toHaveTextContent('repairTaskId=FIX-A')
})


it('does not discard the draft before a cancelled workspace route change', async () => {
  const state = useEditorStore.getState()
  state.loadSpec({ id: 'wf-1', title: 'Original', version: '1', nodes: [] })
  useEditorStore.getState().updateSpecField('title', 'Unsaved')
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
  renderWorkspace('/workflows/workspace?workflowId=wf-1&tab=editor')
  await userEvent.click(screen.getByRole('button', { name: '运行概览' }))
  expect(confirm).toHaveBeenCalledTimes(1)
  expect(screen.getByText('编辑器内容')).toBeInTheDocument()
  expect(useEditorStore.getState().spec?.title).toBe('Unsaved')
  expect(useEditorStore.getState().isDirty).toBe(true)
})

it('retains the in-memory draft after an approved workspace route change', async () => {
  useEditorStore.getState().loadSpec({ id: 'wf-1', title: 'Original', version: '1', nodes: [] })
  useEditorStore.getState().updateSpecField('title', 'Unsaved')
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true)
  renderWorkspace('/workflows/workspace?workflowId=wf-1&tab=editor')
  await userEvent.click(screen.getByRole('button', { name: '运行概览' }))
  expect(confirm).toHaveBeenCalledTimes(1)
  expect(screen.getByText('运行概览内容')).toBeInTheDocument()
  expect(useEditorStore.getState().spec?.title).toBe('Unsaved')
  const unload = new Event('beforeunload', { cancelable: true })
  window.dispatchEvent(unload)
  expect(unload.defaultPrevented).toBe(true)
})

 it('navigates to a global workbench independent of the selected workflow', async () => {
  renderWorkspace('/workflows/workspace?workflowId=wf-1&tab=overview')
  await userEvent.click(screen.getByRole('button', { name: '工作台' }))
  expect(screen.getByLabelText('workspace-location')).toHaveTextContent('tab=workbench')
  expect(screen.getByText('审批工作台内容')).toBeInTheDocument()
})
