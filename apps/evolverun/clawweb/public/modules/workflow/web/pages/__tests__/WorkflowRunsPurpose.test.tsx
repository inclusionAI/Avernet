import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'

const hooks = vi.hoisted(() => ({
  useFlowRuns: vi.fn(() => ({ data: { runs: [{ flow_id: 'visible-flow', workflow_title: 'Workflow', status: 'succeeded', started_at: 1,
    origin_bot_id: 'bot:owner', origin_session_id: null, origin_session_key: null, node_count: 1, succeeded_count: 1, failed_count: 0, total_token_usage: 123 }], total: 1 }, isLoading: false, refetch: vi.fn() })),
  // Keep cached formal data present even when disabled, to catch accidental rendering.
  useWorkflowHealth: vi.fn(() => ({ data: { totalTokens: 999999 } })),
  useAnalyzeRun: () => ({ mutate: vi.fn() }), useDeleteFlowRun: () => ({ mutate: vi.fn() }), useRerunFlowRun: () => ({ mutate: vi.fn() }),
}))
vi.mock('@avernet/workflow/web/api/hooks', () => hooks)
vi.mock('@avernet/clawweb-shared/web/hooks/useClientUser', () => ({ getClientUser: () => ({ isAdmin: true }) }))
vi.mock('@avernet/workflow/web/components/SuccessTrendCard', () => ({ SuccessTrendCard: () => <div>正式趋势与版本对比</div> }))
vi.mock('../../components/HealthScoreCard', () => ({ HealthScoreCard: () => <div>正式健康评分</div> }))
vi.mock('@avernet/workflow/web/components/NodeAnalysisPanel', () => ({ NodeAnalysisPanel: () => <div>正式节点分析</div> }))
vi.mock('../../components/AutoHealPanel', () => ({ default: () => null }))
vi.mock('../../components/AnalyzeRunBotModal', () => ({ default: () => null }))
import WorkflowRuns from '../WorkflowRuns'

function renderRuns() {
  const client = new QueryClient()
  return render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/workflows/wf/runs']}>
    <Routes><Route path="/workflows/:workflowId/runs" element={<WorkflowRuns />} /></Routes>
  </MemoryRouter></QueryClientProvider>)
}

afterEach(() => vi.unstubAllGlobals())

it('isolates candidate rows from formal analytics and resets the node tab when switching purpose', async () => {
  renderRuns()
  expect(screen.getByText('正式趋势与版本对比')).toBeInTheDocument()
  expect(screen.getByText('正式健康评分')).toBeInTheDocument()
  expect(screen.getByText((999999).toLocaleString())).toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: '节点分析', exact: true }))
  expect(screen.getByText('正式节点分析')).toBeInTheDocument()
  await userEvent.selectOptions(screen.getByRole('combobox', { name: '运行用途' }), 'trial')
  expect(hooks.useFlowRuns).toHaveBeenLastCalledWith(expect.objectContaining({ purpose: 'trial' }))
  expect(hooks.useWorkflowHealth).toHaveBeenLastCalledWith(null)
  expect(screen.queryByText('正式趋势与版本对比')).not.toBeInTheDocument()
  expect(screen.queryByText('正式健康评分')).not.toBeInTheDocument()
  expect(screen.queryByText('正式节点分析')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '节点分析', exact: true })).not.toBeInTheDocument()
  expect(screen.queryByText((999999).toLocaleString())).not.toBeInTheDocument()
  expect(screen.getByText('123')).toBeInTheDocument()
  expect(screen.getByText('visible-flow')).toBeInTheDocument()
  await userEvent.selectOptions(screen.getByRole('combobox', { name: '运行用途' }), 'production')
  expect(hooks.useWorkflowHealth).toHaveBeenLastCalledWith('wf')
  expect(screen.getByText('正式趋势与版本对比')).toBeInTheDocument()
  expect(screen.getByText('正式健康评分')).toBeInTheDocument()
  expect(screen.getByText('visible-flow')).toBeInTheDocument()
})


it('holds a row after ambiguous delivery and requires verification after revisiting', async () => {
  let respond!: (error: Error) => void
  const network = vi.fn()
    .mockImplementationOnce(() => new Promise<Response>((_resolve, reject) => { respond = reject }))
    .mockResolvedValueOnce(Response.json({ code: 'dispatch_rejected' }, { status: 502 }))
  vi.stubGlobal('fetch', network)
  vi.stubGlobal('confirm', vi.fn(() => true))
  renderRuns()
  const user = userEvent.setup()
  const row = () => within(screen.getByRole('row', { name: /visible-flow/ }))
  const rerun = () => row().getByRole('button', { name: '重跑' })
  vi.mocked(window.confirm).mockReturnValueOnce(false)
  expect(rerun()).toHaveAttribute('title', expect.stringContaining('在原 Bot 的新会话中，按原工作流和启动参数'))
  await user.click(rerun())
  expect(window.confirm).toHaveBeenCalledExactlyOnceWith(expect.stringContaining('确认重跑 visible-flow？\n发起 Bot：bot:owner'))
  expect(network).not.toHaveBeenCalled()
  await user.click(rerun())
  expect(rerun()).toBeDisabled()
  expect(rerun()).toHaveTextContent('发送中')
  expect(network).toHaveBeenCalledExactlyOnceWith('/api/runs/visible-flow/rerun', expect.objectContaining({
    method: 'POST', body: '{}', redirect: 'error', credentials: 'include',
    headers: expect.objectContaining({ 'Content-Type': 'application/json', 'x-run-recovery-csrf': '1' }),
  }))
  respond(new TypeError('connection reset'))
  expect(await row().findByRole('status')).toHaveTextContent('重跑请求结果未确认，Bot 可能已收到请求')
  expect(rerun()).toBeDisabled()
  expect(row().queryByRole('button', { name: '我已核对运行记录' })).not.toBeInTheDocument()
  await user.click(rerun())
  expect(network).toHaveBeenCalledTimes(1)

  await user.click(screen.getByRole('button', { name: '节点分析', exact: true }))
  await user.click(screen.getByRole('button', { name: '运行列表', exact: true }))
  expect(row().getByRole('status')).toHaveTextContent('刷新运行列表并核对是否已出现新 Run')
  expect(rerun()).toBeDisabled()
  await user.click(row().getByRole('button', { name: '我已核对运行记录' }))
  expect(rerun()).toBeEnabled()
  expect(network).toHaveBeenCalledTimes(1)
  await user.click(rerun())
  expect(await row().findByRole('alert')).toHaveTextContent('Bot 拒绝了重跑请求')
  expect(rerun()).toBeEnabled()
  expect(network).toHaveBeenCalledTimes(2)
})

it('keeps rerun pending across a row remount, then asks for verification after acceptance', async () => {
  let respond!: (response: Response) => void
  const network = vi.fn(() => new Promise<Response>(resolve => { respond = resolve }))
  vi.stubGlobal('fetch', network)
  vi.stubGlobal('confirm', vi.fn(() => true))
  renderRuns()
  const user = userEvent.setup()
  const rerun = () => screen.getByRole('button', { name: '重跑' })
  await user.click(rerun())
  await user.click(screen.getByRole('button', { name: '节点分析', exact: true }))
  await user.click(screen.getByRole('button', { name: '运行列表', exact: true }))
  expect(rerun()).toBeDisabled()
  expect(screen.queryByRole('button', { name: '我已核对运行记录' })).not.toBeInTheDocument()
  respond(Response.json({ ok: true, messageId: 'rerun-receipt', newFlowId: null }))
  expect(await screen.findByText(/重跑命令已受理，尚未确认新 Run/)).toHaveRole('status')
  expect(screen.getByRole('button', { name: '我已核对运行记录' })).toBeInTheDocument()
  expect(rerun()).toBeDisabled()
  expect(network).toHaveBeenCalledTimes(1)
})
