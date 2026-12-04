import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { RetryDelivery, RetrySourceBlocker } from '@avernet/clawweb-shared/web/types'
import RunDetail from '../RunDetail'

vi.mock('../../api/hooks', async importOriginal => ({
  ...await importOriginal<typeof import('../../api/hooks')>(),
  useDbWorkflow: () => ({ data: { nodes: [] } }),
  useEvolveDiagnoses: () => ({ data: { diagnoses: [] } }),
  useEvolveSuggestions: () => ({ data: { suggestions: [] } }),
  useAnalysisProgress: () => ({}),
  useRunEvolutionAnalysis: () => ({ data: null }),
}))
vi.mock('../../components/RunDagSection', () => ({ default: () => null }))
vi.mock('../../components/NodeExecutionList', () => ({ default: () => null }))
vi.mock('../../components/AnalyzeRunBotModal', () => ({ default: () => null }))

const runPath = '/api/runs/source-run'
const detail = (retrySourceBlocker?: RetrySourceBlocker, retryDelivery?: RetryDelivery) => Response.json({
  run: { flow_id: 'source-run', workflow_id: 'wf', origin_bot_id: 'bot:owner', status: 'failed', retry_epoch: 3,
    node_count: 1, succeeded_count: 0, failed_count: 1, total_token_usage: null },
  nodes: [{ flow_id: 'source-run', node_id: 'review', status: 'failed', started_at: null }],
  retrySourceBlocker, retryDelivery,
})

async function open(blocker?: RetrySourceBlocker, retryDelivery?: RetryDelivery) {
  const getDetail = vi.fn<() => Promise<Response>>().mockResolvedValueOnce(detail(blocker, retryDelivery))
  const post = vi.fn<() => Promise<Response>>()
  const network = vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') return post()
    if (url === runPath) return getDetail()
    if (url === `${runPath}/interventions`) return Response.json({
      interventionReady: true, originBotId: 'bot:owner', originSessionKey: 'session-key',
      availableInterventions: ['retry', 'skip', 'revise', 'confirm'],
    })
    if (url === '/api/approval/by-flow/source-run') return Response.json({ items: [] })
    if (url === `${runPath}/subworkflows`) return Response.json({ items: [], completeness: 'best_effort' })
    throw new Error(`Unexpected request: ${url}`)
  })
  vi.stubGlobal('fetch', network)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  const user = userEvent.setup()
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/runs/source-run']}>
    <Routes><Route path="/runs/:flowId" element={<RunDetail />} /></Routes>
  </MemoryRouter></QueryClientProvider>)
  await screen.findByText('会话就绪')
  return { user, getDetail, post, network }
}

afterEach(() => vi.unstubAllGlobals())

const strictRetry = () => screen.getByRole('button', { name: '重试失败节点' })
const legacyRetry = () => screen.queryByRole('button', { name: '↻重试' })
const retryForm = () => screen.queryByRole('form', { name: '重试失败节点' })

describe('Run Detail retry-source recovery', () => {
  it('offers only the Run-ID retry when the detail advertises it', async () => {
    const { user, post } = await open(undefined, 'run-id-mailbox')
    expect(strictRetry()).toBeEnabled()
    expect(legacyRetry()).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '⏭跳过' })).toBeEnabled()
    await user.click(strictRetry())
    expect(retryForm()).toHaveTextContent('在原运行中重试：review')
    expect(post).not.toHaveBeenCalled()
  })

  it('checks an unavailable source again with only a read and keeps the other intervention actions', async () => {
    const { user, getDetail, post, network } = await open('source_check_unavailable')
    let finishCheck!: (response: Response) => void
    getDetail.mockReturnValueOnce(new Promise(resolve => { finishCheck = resolve }))
    expect(strictRetry()).toBeDisabled()
    expect(legacyRetry()).not.toBeInTheDocument()
    for (const name of ['⏭跳过', '✎修正', '✓确认', '会话设置', '发送']) {
      expect(screen.getByRole('button', { name })).toBeInTheDocument()
    }

    network.mockClear()
    await user.click(screen.getByRole('button', { name: '重新检查重试来源' }))
    expect(screen.getByRole('button', { name: '正在重新检查重试来源…' })).toBeDisabled()
    expect(strictRetry()).toBeDisabled()
    expect(network).toHaveBeenCalledTimes(1)
    expect(network.mock.calls[0][0]).toBe(runPath)
    expect(network.mock.calls[0][1]?.method ?? 'GET').toBe('GET')

    finishCheck(detail())
    await waitFor(() => expect(strictRetry()).toBeEnabled())
    expect(screen.queryByRole('button', { name: '重新检查重试来源' })).not.toBeInTheDocument()
    expect(legacyRetry()).toBeEnabled()
    expect(retryForm()).not.toBeInTheDocument()
    expect(post).not.toHaveBeenCalled()
  })

  it.each(['unverified_launch', 'invalid_original_route', 'not_eligible'] as const)(
    'does not offer a check-again or legacy retry for %s', async blocker => {
      const { getDetail, post } = await open(blocker)
      expect(strictRetry()).toBeDisabled()
      expect(legacyRetry()).not.toBeInTheDocument()
      expect(screen.queryByRole('button', { name: '重新检查重试来源' })).not.toBeInTheDocument()
      expect(screen.getByRole('button', { name: '🔄 重跑' })).toBeEnabled()
      expect(getDetail).toHaveBeenCalledTimes(1)
      expect(post).not.toHaveBeenCalled()
    },
  )

  it('dismisses a rejected strict confirmation during the read and never reuses it even if the same run is eligible', async () => {
    const { user, getDetail, post, network } = await open()
    let finishCheck!: (response: Response) => void
    getDetail.mockReturnValueOnce(new Promise(resolve => { finishCheck = resolve }))
    post.mockResolvedValueOnce(Response.json({ error: 'invalid_source' }, { status: 422 }))
    expect(legacyRetry()).toBeEnabled()
    network.mockClear()

    await user.click(strictRetry())
    await user.click(screen.getByRole('button', { name: '确认重试' }))
    await waitFor(() => expect(retryForm()).not.toBeInTheDocument())
    expect(getDetail).toHaveBeenCalledTimes(2)
    expect(strictRetry()).toBeDisabled()
    expect(legacyRetry()).not.toBeInTheDocument()
    expect(network.mock.calls.map(([url, init]) => [url, init?.method ?? 'GET'])).toEqual([
      [`${runPath}/retry`, 'POST'], [runPath, 'GET'],
    ])

    finishCheck(detail())
    await waitFor(() => expect(strictRetry()).toBeEnabled())
    expect(screen.getByRole('alert')).toHaveTextContent('缺少可安全重试的原始运行信息。')
    expect(retryForm()).not.toBeInTheDocument()
    expect(post).toHaveBeenCalledTimes(1)
    await user.click(strictRetry())
    const confirmation = screen.getByRole('button', { name: '确认重试' })
    expect(confirmation).toBeEnabled()
    expect(post).toHaveBeenCalledTimes(1)

    post.mockResolvedValueOnce(Response.json({ ok: true, outcome: 'sent', messageId: 'retry-receipt' }))
    getDetail.mockResolvedValueOnce(detail())
    await user.click(confirmation)
    expect(await screen.findByText('已发送')).toBeVisible()
    expect(post).toHaveBeenCalledTimes(2)
    expect(network.mock.calls.filter(([, init]) => init?.method === 'POST').map(([url, init]) => [url, init?.body])).toEqual([
      [`${runPath}/retry`, '{"nodeId":"review","expectedEpoch":3}'],
      [`${runPath}/retry`, '{"nodeId":"review","expectedEpoch":3}'],
    ])
  })

  it('leaves the strict and legacy actions blocked if the refreshed source is invalid', async () => {
    const { user, getDetail, post } = await open()
    getDetail.mockResolvedValueOnce(detail('invalid_original_route'))
    post.mockResolvedValueOnce(Response.json({ error: 'invalid_source' }, { status: 422 }))
    await user.click(strictRetry())
    await user.click(screen.getByRole('button', { name: '确认重试' }))
    expect(await screen.findByText(/原会话路由无效/)).toBeVisible()
    expect(strictRetry()).toBeDisabled()
    expect(legacyRetry()).not.toBeInTheDocument()
    expect(retryForm()).not.toBeInTheDocument()
    expect(getDetail).toHaveBeenCalledTimes(2)
    expect(post).toHaveBeenCalledTimes(1)
  })

  it('does not run the strict retry refresh on a rerun invalid_source rejection', async () => {
    const { user, getDetail, post } = await open()
    post.mockResolvedValueOnce(Response.json({ error: 'invalid_source' }, { status: 422 }))
    await user.click(screen.getByRole('button', { name: '🔄 重跑' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('缺少可安全重放的启动信息，无法重跑。')
    expect(getDetail).toHaveBeenCalledTimes(1)
    expect(strictRetry()).toBeEnabled()
    expect(legacyRetry()).toBeEnabled()
  })
})
