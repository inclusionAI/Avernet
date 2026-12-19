import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { ClientUser } from '@avernet/clawweb-shared/web/types'

const { clientUser, accessQuery } = vi.hoisted(() => ({
  clientUser: vi.fn(),
  accessQuery: vi.fn(),
}))

vi.mock('@avernet/clawweb-shared/web/hooks/useClientUser', () => ({
  useClientUser: () => {
    const user = clientUser()
    return { user, authState: user ? 'ready' : 'login_required' }
  },
}))

vi.mock('../../../api/hooks', () => ({
  useWorkflowAccess: (workflowId: string) => accessQuery(workflowId),
  useWorkflowHistory: () => ({
    data: {
      history: [2, 1].map((version) => ({
        version,
        deployNumber: version,
        action: 'deploy',
        note: null,
        gmtCreate: 1_700_000_000,
      })),
    },
    isLoading: false,
    isError: false,
    error: null,
    refetch: vi.fn(),
  }),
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

const viewer: ClientUser = {
  userId: 'viewer-1',
  nickName: 'Viewer',
  userName: 'viewer',
  avatarUrl: '',
  displayName: 'Viewer',
  isAdmin: false,
}
const settingsTabs = [
  ['权限', '权限面板'],
  ['命令', '命令面板'],
  ['自动化设置', '自动化面板'],
  ['通知', '通知面板'],
  ['回调', '回调面板'],
] as const
const readOnlyMessage = '当前账号拥有查看权限；配置、回滚和删除需要工作流编辑权限。'

beforeEach(() => {
  vi.clearAllMocks()
  clientUser.mockReturnValue(viewer)
  accessQuery.mockReturnValue({
    data: { canView: true, canEdit: false },
    isLoading: false,
    isError: false,
    error: null,
  })
})

function renderManagement() {
  return render(<ManagementTab workflowId="wf-1" workflowTitle="Workflow 1" onDeleted={vi.fn()} />)
}

async function expectAllSettings() {
  const user = userEvent.setup()
  expect(screen.getByRole('heading', { name: '工作流设置' })).toBeVisible()
  expect(screen.queryByText(readOnlyMessage)).not.toBeInTheDocument()
  expect(screen.queryByText('正在确认工作流权限…')).not.toBeInTheDocument()
  for (const [label] of settingsTabs) {
    expect(screen.getByRole('button', { name: label, exact: true })).toBeVisible()
  }
  for (const [label, panel] of settingsTabs) {
    await user.click(screen.getByRole('button', { name: label, exact: true }))
    expect(screen.getByText(`${panel} · wf-1`)).toBeVisible()
  }
}

function expectNoEditActions() {
  expect(screen.queryByRole('button', { name: '回滚', exact: true })).not.toBeInTheDocument()
  expect(screen.queryByText('高级操作')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '删除工作流', exact: true })).not.toBeInTheDocument()
}

function expectNoSettings() {
  expect(screen.queryByRole('heading', { name: '工作流设置' })).not.toBeInTheDocument()
  for (const [label, panel] of settingsTabs) {
    expect(screen.queryByRole('button', { name: label, exact: true })).not.toBeInTheDocument()
    expect(screen.queryByText(`${panel} · wf-1`)).not.toBeInTheDocument()
  }
  expectNoEditActions()
  expect(screen.getByText('v2 · deploy #2')).toBeVisible()
  expect(screen.getByText('v1 · deploy #1')).toBeVisible()
}

const unavailableAccess = [
  { state: 'loading', isLoading: true, isError: false, error: null },
  { state: 'failed', isLoading: false, isError: true, error: new Error('Access unavailable') },
]

describe('workflow management settings access', () => {
  it('shows all five settings panels to an authenticated admin without workflow edit permission', async () => {
    clientUser.mockReturnValue({ ...viewer, userId: 'admin-1', isAdmin: true })
    renderManagement()

    await expectAllSettings()
    expect(accessQuery).toHaveBeenCalledWith('wf-1')
    expectNoEditActions()
  })

  it.each(unavailableAccess)('does not mistake an admin for a viewer when workflow access is $state', async ({ state: _state, ...query }) => {
    clientUser.mockReturnValue({ ...viewer, userId: 'admin-1', isAdmin: true })
    accessQuery.mockReturnValue({ data: undefined, ...query })
    renderManagement()

    await expectAllSettings()
    expectNoEditActions()
  })

  it('preserves all settings and edit actions for a non-admin workflow editor', async () => {
    accessQuery.mockReturnValue({ data: { canView: true, canEdit: true }, isLoading: false, isError: false })
    renderManagement()

    await expectAllSettings()
    expect(screen.getByRole('button', { name: '回滚', exact: true })).toBeVisible()
    await userEvent.click(screen.getByText('高级操作'))
    expect(screen.getByRole('button', { name: '删除工作流', exact: true })).toBeVisible()
  })

  it('keeps a non-admin viewer read-only', () => {
    renderManagement()

    expectNoSettings()
    expect(screen.getByText(readOnlyMessage)).toBeVisible()
  })

  it.each([
    { role: 'an absent admin flag', isAdmin: undefined, isSuperAdmin: false },
    { role: 'the super-admin flag alone', isAdmin: false, isSuperAdmin: true },
  ])('does not grant settings access for $role', ({ isAdmin, isSuperAdmin }) => {
    clientUser.mockReturnValue({ ...viewer, isAdmin, isSuperAdmin })
    renderManagement()

    expectNoSettings()
  })

  it('does not grant settings access without a client identity', () => {
    clientUser.mockReturnValue(null)
    renderManagement()

    expectNoSettings()
  })

  it.each(unavailableAccess)('does not grant a non-admin access when workflow access is $state', ({ state: _state, ...query }) => {
    accessQuery.mockReturnValue({ data: undefined, ...query })
    renderManagement()

    expectNoSettings()
    expect(screen.getByText(query.isLoading ? '正在确认工作流权限…' : readOnlyMessage)).toBeVisible()
  })
})
