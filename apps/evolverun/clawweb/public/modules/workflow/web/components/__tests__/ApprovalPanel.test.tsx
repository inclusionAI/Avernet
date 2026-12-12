import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import type { ApprovalCardWithNotifications } from '../../api/approval-notification'
import ApprovalPanel from '../ApprovalPanel'

const card: ApprovalCardWithNotifications = {
  id: 1, flowId: 'run-1', nodeId: 'review', workflowId: 'expense', workflowTitle: '费用审批',
  approvalType: 'HUMAN_CONFIRM', message: '请确认', cardFields: [], approverIds: ['001'], approverNames: ['张三'],
  notificationIds: ['021', '031'], notificationNames: ['李四'], approvalPolicy: 'any',
  approvedBy: [], rejectedBy: [], status: 'pending', deliveryMode: 'card-web',
  createdAt: 100, resolvedAt: null, isApprover: false,
}

afterEach(() => { cleanup(); vi.unstubAllGlobals() })

it('shows the recipients on each run approval card using only the by-flow request', async () => {
  const fetcher = vi.fn<typeof fetch>(async () => Response.json({ items: [card,
    { ...card, id: 2, nodeId: 'recheck', status: 'approved', notificationIds: null, notificationNames: null },
  ] }))
  vi.stubGlobal('fetch', fetcher)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } })
  render(<QueryClientProvider client={client}><MemoryRouter><ApprovalPanel flowId="run-1" /></MemoryRouter></QueryClientProvider>)

  const [recorded, historical] = await screen.findAllByText('通知人:')
  const recipients = within(recorded.parentElement!)
  expect(recipients.getByText('李四 (021)')).toBeVisible()
  expect(recipients.getByText('031')).toBeVisible()
  expect(recipients.queryByText('张三')).not.toBeInTheDocument()
  expect(within(historical.parentElement!).getByText('—')).toBeVisible()
  expect(screen.getAllByRole('link', { name: '前往审批 →' }).map(link => link.getAttribute('href'))).toEqual(['/approval/1', '/approval/2'])
  expect(fetcher.mock.calls.map(([url]) => String(url))).toEqual(['/api/approval/by-flow/run-1'])
})
