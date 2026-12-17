import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { api } from '@avernet/clawweb-shared/web/api/client'
import ManagementTab from '../ManagementTab'

vi.mock('@avernet/clawweb-shared/web/hooks/useClientUser', () => {
  const user = { userId: 'editor', nickName: '编辑者' }
  return { useClientUser: () => ({ user }), getClientUser: () => user }
})
vi.mock('../../PermissionPanel', () => ({ default: () => null }))

const workflowId = 'draft/测试 ?#'
const historyKey = ['workflow-history', workflowId, 20]
const emptyHistory = { workflowId, history: [], active: null }
const request = vi.fn<typeof fetch>()
const onDeleted = vi.fn()
let client: QueryClient

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: 3, retryDelay: 0 } } })
  client.setQueryData(['workflow-access', workflowId], { workflowId, canEdit: true })
  client.setQueryData(historyKey, emptyHistory)
  vi.spyOn(api.facades, 'list').mockResolvedValue([])
  vi.stubGlobal('fetch', request.mockReset())
  vi.spyOn(window, 'confirm').mockReturnValue(true)
  vi.spyOn(window, 'alert').mockImplementation(() => {})
  onDeleted.mockReset()
})

afterEach(() => {
  cleanup()
  client.clear()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

async function openDelete() {
  render(<QueryClientProvider client={client}>
    <ManagementTab workflowId={workflowId} workflowTitle="测试流程" onDeleted={onDeleted} />
  </QueryClientProvider>)
  await userEvent.click(screen.getByText('高级操作'))
  return screen.getByRole('button', { name: '删除工作流' })
}

it('sends one authenticated, CSRF-protected retainPack DELETE and clears only the deleted draft', async () => {
  const lists = ['workflow-types', 'db-workflows', 'workflows-page', 'facades-page', 'workflow-clone-candidates']
  for (const key of lists) client.setQueryData([key, 1], [])
  client.setQueryData(['editor-workflow-document', workflowId, 1], { id: workflowId })
  client.setQueryData(['db-workflow', workflowId], { id: workflowId })
  client.setQueryData(['db-workflow', 'other'], { id: 'other' })
  request.mockResolvedValueOnce(Response.json({ ok: true, workflowId }))

  await userEvent.click(await openDelete())
  await waitFor(() => expect(onDeleted).toHaveBeenCalledTimes(1))
  expect(request).toHaveBeenCalledTimes(1)
  expect(request).toHaveBeenCalledWith('/api/workflows/draft%2F%E6%B5%8B%E8%AF%95%20%3F%23?retainPack=true', expect.objectContaining({
    method: 'DELETE', cache: 'no-store', headers: expect.objectContaining({
      'X-Pack-Version-CSRF': '1', 'X-User-Id': 'editor', 'X-User-Name': encodeURIComponent('编辑者'),
    }),
  }))
  for (const key of lists) expect(client.getQueryState([key, 1])?.isInvalidated).toBe(true)
  expect(api.facades.list).toHaveBeenCalledTimes(2)
  expect(client.getQueryData(['db-workflow', 'other'])).toEqual({ id: 'other' })
  expect(client.getQueryData(['db-workflow', workflowId])).toBeUndefined()
  expect(client.getQueryData(['editor-workflow-document', workflowId, 1])).toBeUndefined()
  expect(client.getQueryData(['workflow-access', workflowId])).toBeUndefined()
  expect(client.getQueryData(historyKey)).toBeUndefined()
})

it('explains what remains and sends nothing if confirmation is cancelled', async () => {
  vi.mocked(window.confirm).mockReturnValue(false)
  await userEvent.click(await openDelete())
  const [notice] = vi.mocked(window.confirm).mock.calls[0]
  expect(notice).toContain('测试流程')
  expect(notice).toContain('仅删除未发布的草稿和相关配置')
  expect(notice).toContain('保留 Git Pack')
  expect(notice).toContain('可能无法使用相同 ID 重建')
  expect(request).not.toHaveBeenCalled()
  expect(onDeleted).not.toHaveBeenCalled()
})

it.each([
  { ok: 'true', workflowId },
  { ok: true, workflowId: `${workflowId} ` },
])('keeps the draft and caches on an invalid HTTP 200 receipt: %j', async (receipt) => {
  const remove = vi.spyOn(client, 'removeQueries')
  const invalidate = vi.spyOn(client, 'invalidateQueries')
  request.mockResolvedValueOnce(Response.json(receipt))
  await userEvent.click(await openDelete())
  await waitFor(() => expect(window.alert).toHaveBeenCalledWith(expect.stringContaining('未能确认删除结果')))
  expect(request).toHaveBeenCalledTimes(1)
  expect(onDeleted).not.toHaveBeenCalled()
  expect(remove).not.toHaveBeenCalled()
  expect(invalidate).not.toHaveBeenCalled()
  expect(client.getQueryData(historyKey)).toEqual(emptyHistory)
})

it.each([
  ['WORKFLOW_RETIREMENT_REQUIRED', '不能直接删除'],
  ['LEGACY_PACK_OPERATION_UNRESOLVED', '未完成的旧版 Pack 操作'],
])('explains %s without retrying or removing the draft', async (code, explanation) => {
  request.mockImplementation(async () => Response.json({ code }, { status: 409 }))
  await userEvent.click(await openDelete())
  await waitFor(() => expect(window.alert).toHaveBeenCalledWith(expect.stringContaining(explanation)))
  expect(request).toHaveBeenCalledTimes(1)
  expect(onDeleted).not.toHaveBeenCalled()
  expect(client.getQueryData(historyKey)).toEqual(emptyHistory)
})

it('does not retry a DELETE with an unknown outcome', async () => {
  request.mockRejectedValue(new TypeError('connection lost'))
  await userEvent.click(await openDelete())
  await waitFor(() => expect(window.alert).toHaveBeenCalledTimes(1))
  expect(request).toHaveBeenCalledTimes(1)
  expect(onDeleted).not.toHaveBeenCalled()
})

it.each([
  { history: [{ action: 'edit', version: 1, deployNumber: 1, gmtCreate: 1 }], active: null },
  { history: [], active: { deployNumber: 2 } },
])('blocks deletion with history or a separate active deployment: %j', async (data) => {
  client.setQueryData(historyKey, { workflowId, ...data })
  const button = await openDelete()
  expect(button).toBeDisabled()
  expect(screen.getByText(/不能直接删除/)).toBeVisible()
  await userEvent.click(button)
  expect(window.confirm).not.toHaveBeenCalled()
  expect(request).not.toHaveBeenCalled()
})

it.each([false, true])('blocks deletion during and after a failed history load (cached: %s)', async (cached) => {
  if (cached) await client.invalidateQueries({ queryKey: historyKey })
  else client.removeQueries({ queryKey: historyKey })
  let finish!: (response: Response) => void
  request.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
  const button = await openDelete()
  expect(button).toBeDisabled()
  await userEvent.click(button)
  finish(Response.json({}, { status: 503 }))
  expect(await screen.findByText(/无法确认版本历史/)).toBeVisible()
  expect(button).toBeDisabled()
  await userEvent.click(button)
  expect(window.confirm).not.toHaveBeenCalled()
  expect(request).toHaveBeenCalledTimes(1)
  expect(request.mock.calls[0][0]).toContain('/history?')
})
