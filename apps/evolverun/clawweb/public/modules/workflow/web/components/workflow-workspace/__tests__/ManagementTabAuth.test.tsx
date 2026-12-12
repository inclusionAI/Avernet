import { act, cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  clearCachedClientUserForTests,
  getClientUser,
  useClientUser,
} from '@avernet/clawweb-shared/web/hooks/useClientUser'
import type { ClientUser } from '@avernet/clawweb-shared/web/types'

vi.mock('../../../api/hooks', () => ({
  useWorkflowAccess: () => ({ data: { canView: true, canEdit: false }, isLoading: false }),
  useWorkflowHistory: () => ({ data: { history: [] }, isLoading: false, isError: false }),
  useFacadeBindings: () => ({ data: [], refetch: vi.fn() }),
  useDeleteWorkflow: () => ({ isPending: false, mutate: vi.fn() }),
  useRestoreWorkflowVersion: () => ({ isPending: false, mutate: vi.fn() }),
}))

vi.mock('../../PermissionPanel', () => ({
  default: ({ workflowId }: { workflowId: string }) => <div>权限面板 · {workflowId}</div>,
}))
vi.mock('../../FacadePanel', () => ({
  default: ({ workflowId }: { workflowId: string }) => <div>命令面板 · {workflowId}</div>,
}))
vi.mock('../AutoAnalysisPanel', () => ({
  default: ({ workflowId }: { workflowId: string }) => <div>自动化面板 · {workflowId}</div>,
}))
vi.mock('../../NotificationPanel', () => ({
  default: ({ workflowId }: { workflowId: string }) => <div>通知面板 · {workflowId}</div>,
}))
vi.mock('../../HttpCallbackPanel', () => ({
  default: ({ workflowId }: { workflowId: string }) => <div>回调面板 · {workflowId}</div>,
}))

import ManagementTab from '../ManagementTab'

const admin: ClientUser = {
  userId: 'admin-1',
  nickName: 'Admin',
  userName: 'admin',
  avatarUrl: '',
  displayName: 'Admin',
  isAdmin: true,
}
const settingsTabs = [
  ['权限', '权限面板'],
  ['命令', '命令面板'],
  ['自动化设置', '自动化面板'],
  ['通知', '通知面板'],
  ['回调', '回调面板'],
] as const

beforeEach(() => {
  clearCachedClientUserForTests()
  vi.stubGlobal('__TERN__', undefined)
})

afterEach(() => {
  cleanup()
  clearCachedClientUserForTests()
  vi.unstubAllGlobals()
})

// A sibling auth consumer models the shell resolving identity without forcing
// ManagementTab to rerender. Both consumers use the real shared auth hook.
function AuthProbe() {
  const { user, authState } = useClientUser()
  return <output aria-label="auth-state" data-super-admin={user?.isSuperAdmin === true}>{authState}:{user?.userId ?? 'none'}:{user?.isAdmin === true ? 'admin' : 'non-admin'}</output>
}

function managementView(title = 'Workflow 1') {
  return <>
    <AuthProbe />
    <ManagementTab workflowId="wf-1" workflowTitle={title} onDeleted={vi.fn()} />
  </>
}

function delayedAuth() {
  let resolveResponse!: (response: Response) => void
  const pendingResponse = new Promise<Response>((resolve) => { resolveResponse = resolve })
  const fetchMock = vi.fn(() => pendingResponse)
  vi.stubGlobal('fetch', fetchMock)
  return {
    fetchMock,
    respond: async (user: ClientUser) => {
      await act(async () => {
        resolveResponse(new Response(JSON.stringify(user), { status: 200 }))
      })
    },
  }
}

async function expectAllSettings() {
  const user = userEvent.setup()
  expect(await screen.findByRole('heading', { name: '工作流设置' })).toBeVisible()
  expect(screen.queryByText(/当前账号拥有查看权限/)).not.toBeInTheDocument()
  for (const [label, panel] of settingsTabs) {
    await user.click(screen.getByRole('button', { name: label, exact: true }))
    expect(screen.getByText(`${panel} · wf-1`)).toBeVisible()
  }
  expect(screen.queryByText('高级操作')).not.toBeInTheDocument()
}

function expectNoSettings() {
  expect(screen.queryByRole('heading', { name: '工作流设置' })).not.toBeInTheDocument()
  for (const [label, panel] of settingsTabs) {
    expect(screen.queryByRole('button', { name: label, exact: true })).not.toBeInTheDocument()
    expect(screen.queryByText(`${panel} · wf-1`)).not.toBeInTheDocument()
  }
}

function expectOnlyAuthRequest(fetchMock: ReturnType<typeof vi.fn>) {
  expect(fetchMock).toHaveBeenCalledTimes(1)
  expect(fetchMock).toHaveBeenCalledWith('/api/auth/me', { method: 'GET', credentials: 'include' })
}

describe('workflow management reactive authentication', () => {
  it('shows all settings when delayed server authentication resolves to an admin, without an external rerender', async () => {
    const auth = delayedAuth()
    expect(getClientUser()).toBeNull()
    render(managementView())
    expect(screen.getByLabelText('auth-state')).toHaveTextContent('loading:none:non-admin')
    expectNoSettings()

    await auth.respond(admin)
    await waitFor(() => expect(screen.getByLabelText('auth-state')).toHaveTextContent('ready:admin-1:admin'))
    expect(getClientUser()?.isAdmin).toBe(true)

    await expectAllSettings()
    expectOnlyAuthRequest(auth.fetchMock)
  })

  it('uses server-enriched embedded TERN roles even though the synchronous getter still lacks roles after rerender', async () => {
    vi.stubGlobal('__TERN__', { user: { outUserNo: admin.userId, nickName: 'Embedded Admin' } })
    const auth = delayedAuth()
    expect(getClientUser()?.userId).toBe(admin.userId)
    expect(getClientUser()?.isAdmin).toBeUndefined()
    const view = render(managementView())
    expect(screen.getByLabelText('auth-state')).toHaveTextContent('ready:admin-1:non-admin')
    expectNoSettings()

    await auth.respond(admin)
    await waitFor(() => expect(screen.getByLabelText('auth-state')).toHaveTextContent('ready:admin-1:admin'))
    expect(getClientUser()?.isAdmin).toBeUndefined()
    expect(await screen.findByRole('heading', { name: '工作流设置' })).toBeVisible()
    view.rerender(managementView('Updated title'))
    expect(getClientUser()?.isAdmin).toBeUndefined()

    await expectAllSettings()
    expectOnlyAuthRequest(auth.fetchMock)
  })

  it.each([
    { mode: 'server authentication', embedded: false },
    { mode: 'embedded TERN enrichment', embedded: true },
  ])('keeps a viewer read-only after delayed $mode, including a super-admin flag alone', async ({ embedded }) => {
    const viewer = { ...admin, isAdmin: false, isSuperAdmin: true }
    if (embedded) vi.stubGlobal('__TERN__', { user: { outUserNo: viewer.userId } })
    const auth = delayedAuth()
    render(managementView())
    expectNoSettings()

    await auth.respond(viewer)
    await waitFor(() => expect(screen.getByLabelText('auth-state')).toHaveAttribute('data-super-admin', 'true'))
    expect(screen.getByLabelText('auth-state')).toHaveTextContent('ready:admin-1:non-admin')
    expectNoSettings()
    expect(screen.getByText(/当前账号拥有查看权限/)).toBeVisible()
    expectOnlyAuthRequest(auth.fetchMock)
  })
})
