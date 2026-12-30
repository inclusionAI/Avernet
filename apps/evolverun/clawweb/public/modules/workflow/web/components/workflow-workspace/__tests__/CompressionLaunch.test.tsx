import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import CompressionLaunch from '../CompressionLaunch'

const executorPath = '/api/bench/compression/executor'
const runsPath = '/api/bench/compression/runs'
const ready = { available: true, executor: '预发评测池' }
const receipt = { runId: 'tc-bench-1', status: 'pending' }
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
const button = (name: string) => screen.getByRole('button', { name })
const field = (name: string) => screen.getByRole('spinbutton', { name })
const checkbox = (algorithm: string) => screen.getByRole('checkbox', { name: new RegExp(`^${algorithm} `) })
const change = (input: HTMLElement, value: string) => fireEvent.change(input, { target: { value } })

function mount() {
  const fetch = vi.fn<typeof globalThis.fetch>()
  vi.stubGlobal('fetch', fetch)
  const onCreated = vi.fn()
  render(<CompressionLaunch onCreated={onCreated} />)
  const posts = () => fetch.mock.calls.filter(([url]) => url === runsPath).map(([, init]) => JSON.parse(String(init?.body)))
  return { fetch, onCreated, posts }
}

function open() {
  fireEvent.click(button('发起实验'))
  return screen.getByRole('dialog', { name: '发起实验' })
}

afterEach(() => vi.unstubAllGlobals())

describe('CompressionLaunch', () => {
  it('opens by keyboard, explains the actual scope, calculates the workload and submits the v1 form', async () => {
    const user = userEvent.setup()
    const { fetch, onCreated, posts } = mount()
    fetch.mockResolvedValueOnce(json(ready)).mockResolvedValueOnce(json(receipt, 202))
    expect(fetch).not.toHaveBeenCalled()
    await user.tab()
    expect(button('发起实验')).toHaveFocus()
    await user.keyboard('{Enter}')
    const dialog = screen.getByRole('dialog', { name: '发起实验' })
    const name = within(dialog).getByRole('textbox', { name: '实验名称' })
    expect(name).toHaveFocus()
    expect(await screen.findByText(ready.executor)).toBeVisible()
    expect(fetch).toHaveBeenCalledWith(executorPath, expect.objectContaining({ method: 'GET', credentials: 'include', cache: 'no-store' }))
    expect(dialog).toHaveTextContent(/独立 TraceComp Worker.*ClawWeb 只提交实验并展示结果/)
    expect(dialog).toHaveTextContent(/Workflow-DAG-FaultBench 合成样本（dev）.*不调用模型.*不运行真实工作流/)
    expect(within(dialog).queryByRole('combobox')).not.toBeInTheDocument()
    expect(checkbox('full')).toBeDisabled()
    expect(checkbox('full')).toBeChecked()
    expect(within(dialog).getAllByRole('checkbox')).toHaveLength(7)
    change(name, '  预算对比  ')
    change(field('样本数'), '12')
    change(field('随机种子'), '2147483647')
    change(field('Token 预算 (%)'), '1')
    for (const algorithm of ['random', 'summary', 'priority', 'typed', 'recency']) await user.click(checkbox(algorithm))
    expect(dialog).toHaveTextContent('预计执行 84 条（12 个样本 × 7 种算法）')
    await user.click(name)
    await user.keyboard('{Enter}')
    await waitFor(() => expect(onCreated).toHaveBeenCalledWith(receipt.runId))
    expect(onCreated).toHaveBeenCalledTimes(1)
    expect(fetch).toHaveBeenCalledWith(runsPath, expect.objectContaining({
      method: 'POST', credentials: 'include',
      headers: { 'Content-Type': 'application/json', 'X-ClawWeb-Compression': 'v1' },
    }))
    expect(posts()).toEqual([{
      requestId: expect.stringMatching(/^[a-f\d]{8}-[a-f\d]{4}-4[a-f\d]{3}-[89ab][a-f\d]{3}-[a-f\d]{12}$/i),
      name: '预算对比', cases: 12, seed: 2147483647, budgetPercent: 1,
      algorithms: ['full', 'recency', 'priority', 'summary', 'random', 'typed', 'typed-compact'],
    }])
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(button('发起实验')).toHaveFocus()
  })

  it.each([
    ['absent worker', () => json({ available: false, executor: null }), '没有可用的 TraceComp Worker'],
    ['old deployment', () => new Response('', { status: 404 }), '旧版 ClawWeb'],
    ['HTML fallback', () => new Response('<html>Home</html>'), '旧版 ClawWeb'],
    ['missing location', () => json({ available: true, executor: null }), '无法确认 Worker'],
    ['non-string location', () => json({ available: true, executor: { label: '本机评测' } }), '无法确认 Worker'],
    ['invalid flag', () => json({ available: 'true', executor: '不可用' }), '无法确认 Worker'],
    ['service failure', () => json({ message: '实验表未部署' }, 503), '实验表未部署'],
    ['offline', () => { throw new TypeError('network') }, '请检查网络'],
  ] as const)('keeps configuration accessible but blocks writes until refresh: %s', async (_, response, explanation) => {
    const { fetch, posts } = mount()
    fetch.mockImplementationOnce(async () => response()).mockResolvedValueOnce(json(ready))
    const dialog = open()
    expect(button('提交实验')).toBeDisabled()
    expect(await screen.findByRole('alert')).toHaveTextContent(explanation)
    expect(screen.getByRole('alert')).toHaveTextContent('暂不能提交')
    expect(button('提交实验')).toBeDisabled()
    change(field('样本数'), '17')
    fireEvent.submit(dialog.querySelector('form')!)
    expect(posts()).toHaveLength(0)
    fireEvent.click(button('刷新状态'))
    expect(await screen.findByText(ready.executor)).toBeVisible()
    expect(field('样本数')).toHaveValue(17)
    expect(button('提交实验')).toBeEnabled()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('cancels pending checks, ignores stale results on reopen, and restores focus for native cancel and button dismissal', async () => {
    const { fetch, onCreated, posts } = mount()
    let resolve!: (response: Response) => void
    fetch.mockReturnValueOnce(new Promise(done => { resolve = done })).mockResolvedValueOnce(json({ available: false, executor: null }))
    const first = open()
    expect(button('提交实验')).toBeDisabled()
    fireEvent(first, new Event('cancel', { cancelable: true }))
    expect(button('发起实验')).toHaveFocus()
    expect(fetch.mock.calls[0][1]?.signal?.aborted).toBe(true)
    open()
    await screen.findByRole('alert')
    await act(async () => resolve(json(ready)))
    expect(button('提交实验')).toBeDisabled()
    expect(screen.queryByText(ready.executor)).not.toBeInTheDocument()
    fireEvent.click(button('取消'))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(button('发起实验')).toHaveFocus()
    expect(onCreated).not.toHaveBeenCalled()
    expect(posts()).toHaveLength(0)
  })

  it('guards name, numeric bounds, integers and the additional algorithm even on direct form submit', async () => {
    const { fetch, posts } = mount()
    fetch.mockResolvedValueOnce(json(ready))
    const dialog = open()
    await screen.findByText(ready.executor)
    const name = screen.getByRole('textbox', { name: '实验名称' })
    const form = dialog.querySelector('form')!
    const submit = button('提交实验')
    for (const [control, invalidValues, validValue] of [
      [name, ['  ', '  --test', 'a\u0001b', 'a\u007fb', '长'.repeat(81)], '长'.repeat(80)],
      [field('样本数'), ['', '3', '201', '4.5'], '200'],
      [field('随机种子'), ['0', '2147483648', '1.5'], '1'],
      [field('Token 预算 (%)'), ['0', '101', '10.5'], '100'],
    ] as const) {
      for (const invalid of invalidValues) {
        change(control, invalid)
        expect(control).toHaveAttribute('aria-invalid', 'true')
        expect(submit).toBeDisabled()
        fireEvent.submit(form)
      }
      change(control, validValue)
      expect(submit).toBeEnabled()
    }
    fireEvent.click(checkbox('typed-compact'))
    expect(screen.getByRole('alert')).toHaveTextContent('请至少选择一种')
    expect(submit).toBeDisabled()
    fireEvent.submit(form)
    fireEvent.click(checkbox('recency'))
    expect(submit).toBeEnabled()
    expect(dialog).toHaveTextContent('预计执行 400 条')
    expect(posts()).toHaveLength(0)
  })

  it('deduplicates pending submits and reuses IDs only for an unconfirmed identical configuration', async () => {
    const { fetch, onCreated, posts } = mount()
    let reject!: (error: Error) => void
    fetch.mockResolvedValueOnce(json(ready))
      .mockReturnValueOnce(new Promise((_, fail) => { reject = fail }))
      .mockResolvedValueOnce(json(ready))
      .mockResolvedValueOnce(json({ message: '队列已满，请稍后再试。' }, 429))
      .mockResolvedValueOnce(json(receipt, 202))
      .mockResolvedValueOnce(json(ready))
      .mockResolvedValueOnce(json({ runId: 'tc-bench-2', status: 'pending' }, 202))
    const dialog = open()
    await screen.findByText(ready.executor)
    change(field('样本数'), '4')
    fireEvent.click(button('提交实验'))
    expect(button('提交中…')).toBeDisabled()
    expect(field('样本数')).toBeDisabled()
    fireEvent.submit(dialog.querySelector('form')!)
    expect(posts()).toHaveLength(1)
    reject(new Error('lost response'))
    expect(await screen.findByRole('alert')).toHaveTextContent('相同参数重试不会重复创建实验')
    fireEvent.click(button('取消'))
    open()
    await screen.findByText(ready.executor)
    expect(field('样本数')).toHaveValue(4)
    fireEvent.click(button('重试提交'))
    expect(await screen.findByRole('alert')).toHaveTextContent('队列已满')
    expect(posts()[1]).toEqual(posts()[0])
    expect(onCreated).not.toHaveBeenCalled()
    change(field('样本数'), '20')
    fireEvent.click(button('提交实验'))
    await waitFor(() => expect(onCreated).toHaveBeenCalledWith(receipt.runId))
    expect(posts()[2].requestId).not.toBe(posts()[0].requestId)
    open()
    await screen.findByText(ready.executor)
    fireEvent.click(button('提交实验'))
    await waitFor(() => expect(onCreated).toHaveBeenCalledWith('tc-bench-2'))
    expect(posts()[3]).toEqual({ ...posts()[2], requestId: expect.any(String) })
    expect(posts()[3].requestId).not.toBe(posts()[2].requestId)
  })

  it.each([
    [200, receipt, 'HTTP 200'], [202, { runId: '  ', status: 'pending' }, '未收到有效'], [202, { runId: 'tc' }, '未收到有效'],
  ] as const)('does not report success for an invalid receipt (HTTP %s, %j)', async (status, body, reason) => {
    const { fetch, onCreated } = mount()
    fetch.mockResolvedValueOnce(json(ready)).mockResolvedValueOnce(json(body, status))
    open()
    await screen.findByText(ready.executor)
    fireEvent.click(button('提交实验'))
    expect(await screen.findByRole('alert')).toHaveTextContent(reason)
    expect(button('重试提交')).toBeEnabled()
    expect(onCreated).not.toHaveBeenCalled()
  })
})
