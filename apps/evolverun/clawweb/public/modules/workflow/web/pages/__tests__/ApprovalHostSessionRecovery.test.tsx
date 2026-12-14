// @vitest-environment jsdom
import React from 'react'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import Approval from '../Approval'

// jsdom cannot navigate. Observe only the legacy navigation boundary; response
// classification, polling, rendering and submission all use the real page.
const legacyLogin = vi.hoisted(() => vi.fn(() => false))
vi.mock('../approval-session-fetch', async (importOriginal) => ({
  ...await importOriginal<typeof import('../approval-session-fetch')>(),
  beginApprovalLogin: legacyLogin,
}))

const card = {
  id: 42, flowId: 'flow-1', nodeId: 'review', workflowId: 'release', workflowTitle: '发布审批',
  approvalType: 'APPROVAL', cardFields: [], approverIds: ['reviewer'], approverNames: ['审核人'],
  approvalPolicy: 'any', approvedBy: [], rejectedBy: [], status: 'pending',
  deliveryMode: 'card-web', createdAt: 100, resolvedAt: null,
}
const approved = { ...card, status: 'approved', approvedBy: ['reviewer'], resolvedAt: 130 }
const path = `/api/approval/${card.id}`
const post = `POST ${path}/resolve/session`
const json = (body: unknown, status = 200) => Response.json(body, { status })
const unauthorized = () => json({ error: 'Unauthorized', message: '未登录' }, 401)
const loginEnvelope = () => json({ actionType: 'LOGIN', buserviceErrorCode: 'USER_NOT_LOGIN' })
const browserHint = /浏览器.*打开/

type Reply = () => Response | Promise<Response>
type HostLogin = () => 'redirecting' | 'unavailable'

function serve({ detail = () => json(card), resolve, poll = detail }: {
  detail?: Reply; resolve: (body: unknown) => ReturnType<Reply>; poll?: Reply
}) {
  const requests: string[] = []
  vi.stubGlobal('fetch', vi.fn<typeof fetch>(async (input, init) => {
    const url = input instanceof Request ? input.url : String(input)
    const method = init?.method ?? (input instanceof Request ? input.method : 'GET')
    const request = `${method} ${new URL(url, document.baseURI).pathname}`
    requests.push(request)
    if (request === `GET ${path}`) return detail()
    if (request === post) {
      const body = init?.body ?? (input instanceof Request ? await input.text() : '')
      return resolve(JSON.parse(String(body)))
    }
    if (request === `GET ${path}/status`) return poll()
    throw new Error(`Unexpected approval request: ${request}`)
  }))
  return requests
}

function deferredReply() {
  let resolve!: (response: Response) => void
  const promise = new Promise<Response>(done => { resolve = done })
  return { promise, resolve }
}

function openCard(onSessionLoginRequired?: HostLogin) {
  return render(
    <MemoryRouter initialEntries={[`/approval/${card.id}?empId=legacy&corpId=legacy`]}>
      <Routes><Route path='/approval/:id' element={<Approval onSessionLoginRequired={onSessionLoginRequired} />} /></Routes>
    </MemoryRouter>,
  )
}

async function vote(name = '同意') {
  const button = await screen.findByRole('button', { name })
  await act(async () => { fireEvent.click(button) })
}

function expectNoVoteActions() {
  for (const name of ['同意', '拒绝']) {
    const action = screen.queryByRole('button', { name })
    if (action) expect(action).toBeDisabled()
  }
}

function expectReadOnlyApproved() {
  expect(screen.getAllByText(/审批已通过/)[0]).toBeVisible()
  expect(screen.queryByText(/待审批/)).not.toBeInTheDocument()
  expectNoVoteActions()
}

const writes = (requests: string[]) => requests.filter(request => !request.startsWith('GET '))

afterEach(() => {
  cleanup()
  window.sessionStorage.clear()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  legacyLogin.mockClear()
})

describe('standalone approval session recovery', () => {
  it.each([
    ['HTTP 401', unauthorized, '同意', 'approve'],
    ['IAM login envelope', loginEnvelope, '拒绝', 'reject'],
  ] as const)('hands %s from an explicit vote to the host, not the legacy reload', async (_, reply, name, action) => {
    const resolve = vi.fn(reply)
    const requests = serve({ resolve })
    const login = vi.fn<HostLogin>(() => 'redirecting')
    openCard(login)
    await screen.findByRole('button', { name })
    expect(writes(requests)).toEqual([])
    expect(login).not.toHaveBeenCalled()

    await vote(name)
    expect(resolve).toHaveBeenCalledWith(expect.objectContaining({ action }))
    expect(writes(requests)).toEqual([post])
    expect(login).toHaveBeenCalledTimes(1)
    expect(legacyLogin).not.toHaveBeenCalled()
  })

  it('does not hand an unauthenticated initial detail GET to the action host', async () => {
    const requests = serve({ detail: unauthorized, resolve: unauthorized })
    const login = vi.fn<HostLogin>(() => 'redirecting')
    await act(async () => { openCard(login) })
    expect(requests).toContain(`GET ${path}`)
    expect(screen.queryByRole('button', { name: '同意' })).not.toBeInTheDocument()
    expect(legacyLogin).not.toHaveBeenCalled()
    expect(writes(requests)).toEqual([])
    expect(login).not.toHaveBeenCalled()
  })

  it('reports HTTP 503 rather than a missing login for an initial HTML detail response', async () => {
    const requests = serve({
      detail: () => new Response('<html>Service unavailable</html>', { status: 503, headers: { 'content-type': 'text/html' } }),
      resolve: unauthorized,
    })
    const login = vi.fn<HostLogin>(() => 'redirecting')
    await act(async () => { openCard(login) })

    expect(screen.getByText(/\b503\b/)).toBeVisible()
    expect(document.body).not.toHaveTextContent(/未登录|登录状态已失效/)
    expect(requests).toEqual([`GET ${path}`])
    expect(login).not.toHaveBeenCalled()
    expect(legacyLogin).not.toHaveBeenCalled()
  })

  it.each([200, 401])('reports an HTTP %i AUTH_CHECK vote response as an error, not login or success', async status => {
    vi.useFakeTimers() // Isolate the vote from scheduled status reads.
    const requests = serve({ resolve: () => json({ actionType: 'AUTH_CHECK', buserviceErrorCode: 'USER_NOT_LOGIN' }, status) })
    const login = vi.fn<HostLogin>(() => 'redirecting')
    await act(async () => { openCard(login) })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '同意' })) })

    expect(login).not.toHaveBeenCalled()
    expect(legacyLogin).not.toHaveBeenCalled()
    expect(screen.getByText(/操作失败|提交失败|审批结果未确认/)).toBeVisible()
    expect(document.body).not.toHaveTextContent(/操作成功|投票已记录|审批已通过/)
    expect(requests).toEqual([`GET ${path}`, post])
  })

  it('submits once for a signed-in user and displays the approved card', async () => {
    let resolved = false
    const requests = serve({
      detail: () => json(resolved ? approved : card),
      resolve: () => { resolved = true; return json({ ok: true, status: 'approved' }) },
    })
    const login = vi.fn<HostLogin>(() => 'redirecting')
    openCard(login)
    await vote()
    expectReadOnlyApproved()
    expect(writes(requests)).toEqual([post])
    expect(login).not.toHaveBeenCalled()
    expect(legacyLogin).not.toHaveBeenCalled()
  })

  it.each(['pending', 'approved', 'unauthenticated'] as const)('reopens the same %s card without replaying the vote', async status => {
    let returned = false
    const requests = serve({
      detail: () => returned && status === 'unauthenticated' ? unauthorized() : json(returned && status === 'approved' ? approved : card),
      resolve: unauthorized,
    })
    const login = vi.fn<HostLogin>(() => 'redirecting')
    const first = openCard(login)
    await vote()
    expect(login).toHaveBeenCalledTimes(1)
    first.unmount()

    returned = true
    const beforeReturn = requests.length
    await act(async () => { openCard(login) })
    expect(requests.slice(beforeReturn)).toContain(`GET ${path}`)
    expect(writes(requests)).toEqual([post])
    expect(login).toHaveBeenCalledTimes(1)
    expect(legacyLogin).not.toHaveBeenCalled()
    if (status === 'unauthenticated') expect(screen.getByText(browserHint)).toBeVisible()
    else if (status === 'approved') expectReadOnlyApproved()
    else expect(screen.getByRole('button', { name: '同意' })).toBeEnabled()
  })

  it('offers browser opening when the host cannot navigate', async () => {
    const requests = serve({ resolve: unauthorized })
    const login = vi.fn<HostLogin>(() => 'unavailable')
    openCard(login)
    await vote()
    expect(screen.getByText(browserHint)).toBeVisible()
    expect(login).toHaveBeenCalledTimes(1)
    expect(legacyLogin).not.toHaveBeenCalled()
    expect(writes(requests)).toEqual([post])
  })

  it('offers browser opening when the host declines a second handoff after a manual retry', async () => {
    const requests = serve({ resolve: unauthorized })
    const login = vi.fn<HostLogin>(() => 'unavailable').mockReturnValueOnce('redirecting')
    const first = openCard(login)
    await vote()
    expect(login).toHaveBeenCalledTimes(1)
    first.unmount()

    openCard(login)
    await vote()
    expect(screen.getByText(browserHint)).toBeVisible()
    expect(login).toHaveBeenCalledTimes(2)
    expect(writes(requests)).toEqual([post, post])
    expect(legacyLogin).not.toHaveBeenCalled()
  })

  it.each([
    [403, '您不是此审批的授权审批人'], [409, '审批已处理'], [503, '服务暂不可用'],
  ] as const)('shows the HTTP %i submission error without navigating', async (status, message) => {
    const requests = serve({ resolve: () => json({ message }, status) })
    const login = vi.fn<HostLogin>(() => 'redirecting')
    openCard(login)
    await vote()
    expect(screen.getByText(message, { exact: false })).toBeVisible()
    expect(login).not.toHaveBeenCalled()
    expect(legacyLogin).not.toHaveBeenCalled()
    expect(writes(requests)).toEqual([post])
  })

  it.each([200, 502])('does not treat an HTTP %i HTML page as an explicit login challenge', async status => {
    const requests = serve({ resolve: () => new Response('<html></html>', { status, headers: { 'content-type': 'text/html' } }) })
    const login = vi.fn<HostLogin>(() => 'redirecting')
    openCard(login)
    await vote()
    expect(login).not.toHaveBeenCalled()
    expect(legacyLogin).not.toHaveBeenCalled()
    expect(screen.getByText(status === 502 ? /操作失败|提交失败|502/ : /操作失败|提交失败|浏览器.*打开/)).toBeVisible()
    expect(writes(requests)).toEqual([post])
  })

  it('preserves the acknowledged vote when the subsequent detail GET needs login', async () => {
    const detail = vi.fn(unauthorized).mockImplementationOnce(() => json(card))
    const requests = serve({ detail, resolve: () => json({ ok: true, status: 'approved' }) })
    const login = vi.fn<HostLogin>(() => 'redirecting')
    openCard(login)
    await vote()
    expect(requests.slice(requests.indexOf(post) + 1)).toContain(`GET ${path}`)
    expect(screen.queryByText(/操作失败|提交失败/)).not.toBeInTheDocument()
    expectReadOnlyApproved()
    expect(login).not.toHaveBeenCalled()
    expect(legacyLogin).not.toHaveBeenCalled()
    expect(writes(requests)).toEqual([post])
  })

  it('keeps a recorded countersignature read-only when the pending card cannot be refreshed', async () => {
    const countersign = { ...card, approvalPolicy: 'all', approverIds: ['reviewer', 'other'], approverNames: ['甲', '乙'] }
    const requests = serve({
      detail: vi.fn(() => json({ message: '暂时无法读取详情' }, 503)).mockImplementationOnce(() => json(countersign)),
      resolve: () => json({ ok: true, status: 'pending', approvedBy: ['reviewer'], rejectedBy: [] }),
    })
    const login = vi.fn<HostLogin>(() => 'redirecting')
    openCard(login)
    await vote()

    expect(requests.slice(requests.indexOf(post) + 1)).toContain(`GET ${path}`)
    expect(screen.getByText(/操作成功|已记录/)).toBeVisible()
    expect(screen.getByText(/待审批/)).toBeVisible()
    expect(screen.queryByText(/操作失败|提交失败/)).not.toBeInTheDocument()
    expectNoVoteActions()
    expect(writes(requests)).toEqual([post])
    expect(login).not.toHaveBeenCalled()
    expect(legacyLogin).not.toHaveBeenCalled()
  })

  it.each(['with', 'without'] as const)('shows an HTTP 200 business error %s a host, without a follow-up GET', async mode => {
    vi.useFakeTimers() // Do not count an unrelated scheduled status poll as submission traffic.
    const message = '当前审批阶段不接受投票'
    const requests = serve({ resolve: () => json({ ok: false, error: message }) })
    const login = vi.fn<HostLogin>(() => 'redirecting')
    await act(async () => { openCard(mode === 'with' ? login : undefined) })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '同意' })) })

    expect(screen.getByText(message, { exact: false })).toBeVisible()
    expect(requests).toEqual([`GET ${path}`, post])
    expect(login).not.toHaveBeenCalled()
    expect(legacyLogin).not.toHaveBeenCalled()
  })

  it('keeps the legacy login handoff for unauthenticated submissions without a host', async () => {
    const requests = serve({ resolve: unauthorized })
    openCard()
    await vote()
    expect(legacyLogin).toHaveBeenCalledTimes(1)
    expect(writes(requests)).toEqual([post])
  })

  async function startPollThenVote(login: HostLogin, requests: string[]) {
    vi.useFakeTimers()
    await act(async () => { openCard(login) })
    await act(async () => { await vi.advanceTimersToNextTimerAsync() })
    expect(requests).toContain(`GET ${path}/status`)
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '同意' })) })
    expect(writes(requests)).toEqual([post])
  }

  it('does not let an overlapping status GET start navigation while the vote is in flight', async () => {
    const statusReply = deferredReply()
    const voteReply = deferredReply()
    const requests = serve({ poll: () => statusReply.promise, resolve: () => voteReply.promise })
    const login = vi.fn<HostLogin>(() => 'unavailable')
    await startPollThenVote(login, requests)

    await act(async () => { statusReply.resolve(unauthorized()) })
    expect(login).not.toHaveBeenCalled()
    expect(legacyLogin).not.toHaveBeenCalled()
    await act(async () => { voteReply.resolve(unauthorized()) })
    expect(screen.getByText(browserHint)).toBeVisible()
    expect(login).toHaveBeenCalledTimes(1)
    expect(writes(requests)).toEqual([post])
  })

  it('keeps an approved card read-only when an older pending poll arrives last', async () => {
    const statusReply = deferredReply()
    const requests = serve({
      detail: vi.fn(() => json(approved)).mockImplementationOnce(() => json(card)),
      poll: () => statusReply.promise,
      resolve: () => json({ ok: true, status: 'approved' }),
    })
    const login = vi.fn<HostLogin>(() => 'redirecting')
    await startPollThenVote(login, requests)
    expectReadOnlyApproved()

    await act(async () => { statusReply.resolve(json(card)) })
    expectReadOnlyApproved()
    expect(writes(requests)).toEqual([post])
    expect(login).not.toHaveBeenCalled()
    expect(legacyLogin).not.toHaveBeenCalled()
  })
})
