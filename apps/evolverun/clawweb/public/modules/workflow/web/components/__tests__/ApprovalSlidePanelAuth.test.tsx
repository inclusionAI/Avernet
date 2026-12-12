// @vitest-environment jsdom
import React from 'react'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import ApprovalSlidePanel from '../ApprovalSlidePanel'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  delete window.dd
})

it('uses the server-verified ClawWeb session without requesting DingTalk auth', async () => {
  const requests: Array<{ url: string; body?: Record<string, unknown> }> = []
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    const body = init?.body ? JSON.parse(String(init.body)) : undefined
    requests.push({ url, body })
    if (url.endsWith('/resolve/session')) {
      return { ok: true, json: async () => ({ ok: true, status: 'approved' }) }
    }
    return {
      ok: true,
      json: async () => ({
        id: 1,
        flowId: 'flow-1',
        nodeId: 'review',
        workflowId: 'test',
        workflowTitle: '审核流程',
        approvalType: 'HUMAN_CONFIRM',
        message: '人工确认',
        cardFields: [],
        approverIds: ['reviewer'],
        approverNames: ['审核人'],
        notificationIds: ['1007', '1008'],
        notificationNames: ['通知用户', ''],
        approvalPolicy: 'any',
        approvedBy: [],
        rejectedBy: [],
        status: 'pending',
        deliveryMode: 'card-web',
        createdAt: 100,
        resolvedAt: null,
      }),
    }
  }))

  render(<ApprovalSlidePanel
    card={{ id: 1 } as never}
    run={{ flow_id: 'flow-1', workflow_id: 'test', workflow_title: '审核流程', status: 'running' } as never}
    onClose={() => undefined}
  />)
  expect(await screen.findByText('通知人')).toBeVisible()
  expect(screen.getByText('通知用户 (1007)')).toBeVisible()
  expect(screen.getByText('1008')).toBeVisible()
  await userEvent.click(await screen.findByRole('button', { name: '通过' }))

  const resolveRequest = requests.find((request) => request.url.endsWith('/resolve/session'))
  expect(resolveRequest?.body).toEqual({ action: 'approve' })
  expect(requests.some((request) => request.url.endsWith('/auth/dingtalk/config'))).toBe(false)
  expect(requests.some((request) => request.url.includes('empId='))).toBe(false)
})

it('hides the previous card’s recipients and actions while the next card is loading or fails', async () => {
  let finishNext!: (response: Response) => void
  const nextCard = new Promise<Response>(resolve => { finishNext = resolve })
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
    if (String(input) === '/api/approval/2') return nextCard
    return Response.json({ id: 1, nodeId: 'review', status: 'pending', approvalType: 'HUMAN_CONFIRM',
      cardFields: [], approverIds: ['reviewer'], approverNames: ['审核人'], approvedBy: [], rejectedBy: [],
      notificationIds: ['1007'], notificationNames: ['上一个审批的通知人'] })
  }))
  const run = { flow_id: 'flow-1', workflow_id: 'test', workflow_title: '审核流程' }
  const onClose = vi.fn()
  const show = (id: number) => <ApprovalSlidePanel card={{ id }} run={run} onClose={onClose} />
  const { rerender } = render(show(1))
  expect(await screen.findByText('上一个审批的通知人 (1007)')).toBeVisible()
  expect(screen.getByRole('button', { name: '通过' })).toBeEnabled()

  rerender(show(2))
  const expectNoPreviousCard = () => {
    expect(screen.queryByText('上一个审批的通知人 (1007)')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '通过' })).not.toBeInTheDocument()
  }
  expect(screen.getByText('加载审批信息...')).toBeVisible()
  expectNoPreviousCard()

  finishNext(Response.json({ message: '新审批暂不可用' }, { status: 503 }))
  expect(await screen.findByText('新审批暂不可用')).toBeVisible()
  expectNoPreviousCard()
})

it.each([
  { action: 'approve', echoAction: true },
  { action: 'approve', echoAction: false },
  { action: 'reject', echoAction: true },
  { action: 'reject', echoAction: false },
] as const)('reports the personal $action result for an all-policy card (action echo: $echoAction)', async ({ action, echoAction }) => {
  const requests: Array<{ url: string; body?: Record<string, unknown> }> = []
  const onResolved = vi.fn()
  let voted = false
  const status = action === 'approve' ? 'pending' : 'rejected'
  const approvedBy = action === 'approve' ? ['100'] : []
  const rejectedBy = action === 'reject' ? ['100'] : []
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    const body = init?.body ? JSON.parse(String(init.body)) : undefined
    requests.push({ url, body })
    if (url === '/api/approval/1/resolve/session') {
      voted = true
      return { ok: true, json: async () => ({ ok: true, status, approvedBy, rejectedBy, comment: null,
        ...(echoAction ? { action } : {}) }) }
    }
    return { ok: true, json: async () => ({
      id: 1, flowId: 'flow-1', nodeId: 'review', workflowId: 'test', workflowTitle: '审核流程',
      approvalType: 'APPROVAL', message: '两人会签', cardFields: [], approverIds: ['100', '200'],
      approverNames: ['当前用户', '其他审批人'], approvalPolicy: 'all',
      approvedBy: voted ? approvedBy : [], rejectedBy: voted ? rejectedBy : [],
      status: voted ? status : 'pending', canAct: !voted, deliveryMode: 'card-web', createdAt: 100,
      resolvedAt: voted && action === 'reject' ? 200 : null,
    }) }
  }))
  render(<ApprovalSlidePanel workbench card={{ id: 1 }}
    run={{ flow_id: 'flow-1', workflow_id: 'test', workflow_title: '审核流程', status: 'running' }}
    onClose={() => undefined} onResolved={onResolved} />)
  await userEvent.click(await screen.findByRole('button', { name: action === 'approve' ? '通过' : '拒绝' }))
  await waitFor(() => expect(onResolved).toHaveBeenCalledTimes(1))
  expect(requests.find(request => request.url.endsWith('/resolve/session'))?.body).toEqual({ action })
  expect(requests.filter(request => request.url === '/api/approval/workbench/1')).toHaveLength(2)
  expect(screen.queryByRole('button', { name: '通过' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '拒绝' })).not.toBeInTheDocument()
  if (action === 'approve') {
    // The personal vote succeeded, but the other approver still has to vote.
    expect(screen.getByText('已同意，等待其他审批人')).toBeInTheDocument()
    expect(screen.getByText('待审批')).toBeInTheDocument()
    expect(screen.getByText('✓ 当前用户')).toBeInTheDocument()
    expect(screen.queryByText('审批已拒绝')).not.toBeInTheDocument()
    expect(screen.queryByText('审批已通过')).not.toBeInTheDocument()
  } else {
    expect(screen.getAllByText('审批已拒绝')).toHaveLength(2)
    expect(screen.getByText('已拒绝')).toBeInTheDocument()
    expect(screen.getByText('✕ 当前用户')).toBeInTheDocument()
    expect(screen.queryByText('已同意，等待其他审批人')).not.toBeInTheDocument()
  }
})
