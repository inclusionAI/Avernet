import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { BotPermissionReleaseListResponse, BotPermissionWithVersionConfig } from '@avernet/clawweb-shared/web/types/binding-management'
import PermissionPanel from '../PermissionPanel'
import BindingManagementPanel from '../binding-management/BindingManagementPanel'

const mocks = vi.hoisted(() => ({
  listVersions: vi.fn(),
  listPermissions: vi.fn(),
  listBindings: vi.fn(),
  create: vi.fn(),
  deleteBinding: vi.fn(),
  listReleases: vi.fn(),
  upsert: vi.fn(),
  delete: vi.fn(),
  saveAccess: vi.fn(),
  saveVersionConfig: vi.fn(),
}))

vi.mock('@avernet/clawweb-shared/web/api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@avernet/clawweb-shared/web/api/client')>()
  return {
    ...actual,
    api: {
      ...actual.api,
      workflows: {
        ...actual.api.workflows,
        listVersions: mocks.listVersions,
        botPermissions: {
          ...actual.api.workflows.botPermissions,
          list: mocks.listPermissions,
          upsert: mocks.upsert,
          delete: mocks.delete,
        },
      },
    },
  }
})

vi.mock('@avernet/clawweb-shared/web/api/binding-management', () => ({
  bindingManagement: {
    list: mocks.listBindings,
    create: mocks.create,
    delete: mocks.deleteBinding,
    listReleases: mocks.listReleases,
    saveAccess: mocks.saveAccess,
    saveVersionConfig: mocks.saveVersionConfig,
  },
}))

const acl = {
  id: 7,
  botId: 'bot-a',
  botOwnerId: 'owner-a',
  canView: 1,
  canExecute: 0,
  canEdit: 0,
}

const permission: BotPermissionWithVersionConfig = {
  env: 'pre',
  ...acl,
  bindingEnabled: 1,
  versionMode: 'follow',
  primaryReleaseId: null,
  bindingRevision: '1',
}

const lockId = '9007199254740993'
const releaseList: BotPermissionReleaseListResponse = {
  workflowId: 'wf-1',
  versions: [
    { version: 1, deployNumber: 1, releaseId: '10', tagName: null, isActive: false, gmtCreate: 1 },
    { version: 2, deployNumber: 2, releaseId: lockId, tagName: null, isActive: false, gmtCreate: 2 },
  ],
  // The active summary is authoritative even when the release is outside this page.
  active: { version: 3, deployNumber: 4, tagName: 'stable' },
}

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(done => { resolve = done })
  return { promise, resolve }
}

describe('PermissionPanel', () => {
  beforeEach(() => {
    mocks.listPermissions.mockResolvedValue([acl])
    mocks.listBindings.mockResolvedValue([permission])
    mocks.listReleases.mockResolvedValue(releaseList)
    mocks.upsert.mockResolvedValue({ ok: true })
    mocks.delete.mockResolvedValue({ ok: true })
    mocks.create.mockResolvedValue({ ok: true })
    mocks.deleteBinding.mockResolvedValue({ ok: true })
    mocks.saveAccess.mockResolvedValue({ ok: true })
    mocks.saveVersionConfig.mockResolvedValue({ ...permission, ok: true, permissionId: 7, versionMode: 'lock', primaryReleaseId: lockId, bindingRevision: '2' })
  })

  afterEach(() => {
    vi.resetAllMocks()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it('opens the complete legacy page by default and switches only on explicit navigation', async () => {
    render(<PermissionPanel workflowId="wf-1" />)
    expect(await screen.findByText('Bot 权限配置')).toBeInTheDocument()
    expect(screen.getByRole('columnheader', { name: 'botOwnerId' })).toBeInTheDocument()
    expect(screen.queryByText('Bot 权限与版本配置')).not.toBeInTheDocument()
    // Legacy PUT is an upsert: submitting an existing owner/Bot pair is still allowed.
    await userEvent.click(screen.getByRole('button', { name: '+ 添加权限' }))
    await userEvent.type(screen.getByPlaceholderText(/用户 ID/), 'owner-a')
    await userEvent.type(screen.getByPlaceholderText(/Bot ID/), 'bot-a')
    await userEvent.click(screen.getByRole('button', { name: '保存' }))
    expect(mocks.upsert).toHaveBeenCalledWith('wf-1', {
      botId: 'bot-a', botOwnerId: 'owner-a', canView: 1, canExecute: 1, canEdit: 0,
    })
    mocks.listPermissions.mockResolvedValue([])
    await userEvent.click(await screen.findByRole('button', { name: '删除' }))
    expect(mocks.delete).toHaveBeenCalledWith('wf-1', 7)
    expect(await screen.findByText('暂无权限配置，所有人可访问此工作流。')).toBeInTheDocument()
    for (const call of [mocks.listBindings, mocks.listReleases, mocks.create, mocks.deleteBinding, mocks.saveAccess, mocks.saveVersionConfig]) {
      expect(call).not.toHaveBeenCalled()
    }
    await userEvent.click(screen.getByRole('button', { name: '权限与版本' }))
    expect(await screen.findByText('当前默认版本：v3 #4 stable')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: '返回权限' }))
    expect(await screen.findByText('Bot 权限配置')).toBeInTheDocument()
    expect(mocks.listBindings).toHaveBeenCalledTimes(1)
    expect(mocks.listReleases).toHaveBeenCalledTimes(1)
  })

  it.each(['save', 'delete'] as const)('waits for the legacy %s and its refresh before switching namespaces', async action => {
    const write = deferred<{ ok: boolean }>()
    const refresh = deferred<typeof acl[]>()
    mocks.listPermissions.mockResolvedValueOnce([acl]).mockReturnValueOnce(refresh.promise)
    render(<PermissionPanel workflowId="wf-1" />)
    await screen.findByText('Bot 权限配置')
    if (action === 'save') {
      mocks.upsert.mockReturnValueOnce(write.promise)
      await userEvent.click(screen.getByRole('button', { name: '+ 添加权限' }))
      await userEvent.type(screen.getByPlaceholderText(/用户 ID/), 'owner-b')
      await userEvent.click(screen.getByRole('button', { name: '保存' }))
    } else {
      mocks.delete.mockReturnValueOnce(write.promise)
      await userEvent.click(screen.getByRole('button', { name: '删除' }))
    }
    const entry = () => screen.getByRole('button', { name: '权限与版本' })
    expect(entry()).toBeDisabled()
    await act(async () => write.resolve({ ok: true }))
    expect(entry()).toBeDisabled()
    expect(mocks.listBindings).not.toHaveBeenCalled()
    await act(async () => refresh.resolve([]))
    await userEvent.click(entry())
    expect(await screen.findByText('Bot 权限与版本配置')).toBeInTheDocument()
  })

  it('shows permissions and active release in one table', async () => {
    render(<BindingManagementPanel workflowId="wf-1" onBack={vi.fn()} />)
    expect(await screen.findByText('当前默认版本：v3 #4 stable')).toBeInTheDocument()
    expect(mocks.listBindings).toHaveBeenCalledWith('wf-1')
    expect(mocks.listReleases).toHaveBeenCalledWith('wf-1')
    expect(mocks.listPermissions).not.toHaveBeenCalled()
    expect(mocks.listVersions).not.toHaveBeenCalled()
    expect(screen.getByText('Bot 权限与版本配置')).toBeInTheDocument()
    expect(screen.getByText('owner-a')).toBeInTheDocument()
    expect(screen.getByText('bot-a')).toBeInTheDocument()
    const permissionRow = screen.getByText('bot-a').closest('tr')
    expect(permissionRow).not.toBeNull()
    expect(within(permissionRow!).getAllByText('✓')).toHaveLength(1)
    expect(within(permissionRow!).getAllByText('—')).toHaveLength(2)
    expect(screen.getByText('跟随默认')).toBeInTheDocument()
    expect(screen.getByText('v3 #4 stable（默认）')).toBeInTheDocument()
    expect(screen.queryByText(/canary|灰度/i)).toBeNull()
  })

  it('saves version strategy without sending ACL fields or discarding the ACL draft', async () => {
    render(<BindingManagementPanel workflowId="wf-1" onBack={vi.fn()} />)
    await userEvent.click(await screen.findByRole('button', { name: '配置' }))
    const dialog = within(screen.getByRole('dialog'))
    const strategy = dialog.getByLabelText('策略')
    expect(within(strategy).getByRole('option', { name: '跟随最新版本' })).toHaveValue('follow')
    await userEvent.click(dialog.getByLabelText('执行'))
    await userEvent.selectOptions(strategy, 'lock')
    await userEvent.selectOptions(dialog.getByLabelText('发布版本'), lockId)
    await userEvent.click(dialog.getByRole('button', { name: '仅保存版本策略' }))

    expect(await dialog.findByRole('status')).toHaveTextContent('版本配置已保存')
    expect(dialog.getByLabelText('执行')).toBeChecked()
    expect(mocks.saveVersionConfig).toHaveBeenCalledWith('wf-1', 7, {
      bindingEnabled: 1,
      versionMode: 'lock',
      primaryReleaseId: lockId,
      expectedRevision: '1',
    })
    expect(mocks.upsert).not.toHaveBeenCalled()
    expect(mocks.saveAccess).not.toHaveBeenCalled()
  })

  it('reports a conflicting version save without discarding the ACL draft', async () => {
    mocks.saveVersionConfig.mockRejectedValue(apiError(409, 'BINDING_CHANGED'))
    render(<BindingManagementPanel workflowId="wf-1" onBack={vi.fn()} />)
    await userEvent.click(await screen.findByRole('button', { name: '配置' }))
    const dialog = within(screen.getByRole('dialog'))
    await userEvent.click(dialog.getByLabelText('执行'))
    await userEvent.click(dialog.getByRole('button', { name: '仅保存版本策略' }))
    expect(await dialog.findByText(/版本配置已被修改/)).toBeInTheDocument()
    expect(dialog.getByLabelText('执行')).toBeChecked()
    expect(dialog.getByRole('button', { name: '仅保存权限' })).toBeEnabled()
    expect(dialog.getByRole('button', { name: '仅保存版本策略' })).toBeDisabled()
    expect(mocks.saveAccess).not.toHaveBeenCalled()
    await userEvent.click(dialog.getByRole('button', { name: '关闭配置' }))
    await waitFor(() => expect(mocks.listBindings).toHaveBeenCalledTimes(2))
  })

  it('keeps a pending save and its result scoped to the open Bot', async () => {
    mocks.listBindings.mockResolvedValue([permission, { ...permission, id: 8, botId: 'bot-b' }])
    const save = deferred<{ ok: boolean }>()
    mocks.saveAccess.mockReturnValueOnce(save.promise)
    render(<BindingManagementPanel workflowId="wf-1" onBack={vi.fn()} />)
    const buttons = await screen.findAllByRole('button', { name: '配置' })
    await userEvent.click(buttons[0])
    const dialog = within(screen.getByRole('dialog'))
    await userEvent.click(dialog.getByRole('button', { name: '仅保存权限' }))
    expect(screen.getByText('返回权限')).toBeDisabled()
    expect(buttons[1]).toBeDisabled()
    await userEvent.click(buttons[1])
    await act(async () => save.resolve({ ok: true }))
    expect(dialog.getByText('owner-a / bot-a · 授权环境：pre')).toBeInTheDocument()
    expect(await dialog.findByRole('status')).toHaveTextContent('权限已保存')
  })

  it('edits a saved ACL row without discarding the unsaved version draft', async () => {
    render(<BindingManagementPanel workflowId="wf-1" onBack={vi.fn()} />)
    await userEvent.click(await screen.findByRole('button', { name: '配置' }))
    const dialog = within(screen.getByRole('dialog'))
    await userEvent.selectOptions(dialog.getByLabelText('策略'), 'lock')
    await userEvent.selectOptions(dialog.getByLabelText('发布版本'), lockId)
    await userEvent.click(dialog.getByLabelText('执行'))
    await userEvent.click(dialog.getByRole('button', { name: '仅保存权限' }))
    expect(await dialog.findByRole('status')).toHaveTextContent('权限已保存')
    expect(dialog.getByLabelText('发布版本')).toHaveValue(lockId)
    expect(mocks.saveAccess).toHaveBeenCalledWith('wf-1', 7, { canView: 1, canExecute: 1, canEdit: 0 })
    expect(mocks.saveVersionConfig).not.toHaveBeenCalled()
    expect(mocks.upsert).not.toHaveBeenCalled()
  })

  it('lets wildcard ACLs be edited even if the version API fails', async () => {
    mocks.listBindings.mockResolvedValue([{ ...permission, botId: null, bindingEnabled: null, versionMode: null }])
    mocks.listReleases.mockRejectedValue(new Error('offline'))
    render(<BindingManagementPanel workflowId="wf-1" onBack={vi.fn()} />)
    await userEvent.click(await screen.findByRole('button', { name: '编辑权限' }))
    expect(screen.getByRole('button', { name: '仅保存权限' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '仅保存版本策略' })).not.toBeInTheDocument()
    expect(screen.getByText(/发布版本加载失败/)).toBeInTheDocument()
  })

  it('blocks duplicate Bot and Owner input against all loaded rows, not just the filtered table', async () => {
    render(<BindingManagementPanel workflowId="wf-1" onBack={vi.fn()} />)
    await userEvent.type(await screen.findByRole('searchbox'), 'hidden')
    expect(screen.queryByText('bot-a')).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: '+ 新建授权' }))
    const owner = screen.getByPlaceholderText(/用户 ID/)
    const bot = screen.getByPlaceholderText(/Bot ID/)
    const save = screen.getByRole('button', { name: '保存权限' })
    await userEvent.type(owner, ' owner-a ')
    await userEvent.type(bot, ' bot-a ')
    expect(screen.getByRole('status')).toHaveTextContent('此 Bot 和 Owner 的授权已存在。请编辑该授权记录。')
    expect(save).toBeDisabled()
    expect(screen.getByRole('button', { name: '返回权限' })).toBeDisabled()
    await userEvent.click(save)
    expect(mocks.create).not.toHaveBeenCalled()
    expect(mocks.upsert).not.toHaveBeenCalled()

    await userEvent.clear(owner)
    await userEvent.type(owner, 'owner-b')
    expect(save).toBeEnabled()
    mocks.listBindings.mockResolvedValueOnce([permission, { ...permission, id: 8, botOwnerId: 'owner-b' }])
    await userEvent.click(save)
    await screen.findByRole('button', { name: '+ 新建授权' })
    expect(mocks.create).toHaveBeenCalledWith('wf-1', {
      botId: 'bot-a', botOwnerId: 'owner-b', canView: 1, canExecute: 1, canEdit: 0,
    })
    await userEvent.clear(screen.getByRole('searchbox'))
    const created = screen.getByRole('row', { name: /owner-b/ })
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    await userEvent.click(within(created).getByRole('button', { name: '删除' }))
    expect(mocks.deleteBinding).toHaveBeenCalledWith('wf-1', 8)
    expect(await screen.findByText('owner-a')).toBeInTheDocument()
    expect(screen.queryByText('owner-b')).not.toBeInTheDocument()
    expect(mocks.delete).not.toHaveBeenCalled()
  })

  it.each([401, 403, 404, 500])('keeps list error %i in the new view without calling legacy APIs', async status => {
    mocks.listBindings.mockRejectedValue(apiError(status, 'unavailable'))
    render(<BindingManagementPanel workflowId="wf-1" onBack={vi.fn()} />)
    expect(await screen.findByRole('alert')).toHaveTextContent(`API ${status}`)
    expect(screen.queryByRole('button', { name: '+ 新建授权' })).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: '重试' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(`API ${status}`)
    expect(mocks.listBindings).toHaveBeenCalledTimes(2)
    expect(mocks.listPermissions).not.toHaveBeenCalled()
    expect(mocks.listReleases).not.toHaveBeenCalled()
  })

  it('keeps release and write errors in the new view; duplicate POST never overwrites a grant', async () => {
    mocks.listReleases.mockRejectedValue(apiError(401, 'Unauthorized'))
    mocks.create.mockRejectedValue(apiError(409, 'duplicate'))
    mocks.deleteBinding.mockRejectedValue(apiError(404, 'removed'))
    mocks.saveAccess.mockRejectedValue(apiError(403, 'denied'))
    mocks.saveVersionConfig.mockRejectedValue(apiError(500, 'offline'))
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    render(<BindingManagementPanel workflowId="wf-1" onBack={vi.fn()} />)
    await screen.findByText(/发布版本加载失败/)
    await userEvent.click(screen.getByRole('button', { name: '+ 新建授权' }))
    await userEvent.type(screen.getByPlaceholderText(/用户 ID/), 'other-owner')
    await userEvent.click(screen.getByRole('button', { name: '保存权限' }))
    expect(await screen.findByText(/未覆盖原授权/)).toBeInTheDocument()
    expect(mocks.create).toHaveBeenCalledTimes(1)
    await userEvent.click(screen.getByRole('button', { name: '删除' }))
    expect(await screen.findByText('API 404: removed')).toBeInTheDocument()
    expect(mocks.deleteBinding).toHaveBeenCalledWith('wf-1', 7)
    await userEvent.click(screen.getByRole('button', { name: '配置' }))
    const dialog = within(screen.getByRole('dialog'))
    expect(dialog.getByText('API 401: Unauthorized')).toBeInTheDocument()
    await userEvent.click(dialog.getByRole('button', { name: '仅保存权限' }))
    expect(await dialog.findByText('API 403: denied')).toBeInTheDocument()
    await userEvent.click(dialog.getByRole('button', { name: '仅保存版本策略' }))
    expect(await dialog.findByText('API 500: offline')).toBeInTheDocument()
    for (const legacy of [mocks.listPermissions, mocks.listVersions, mocks.upsert, mocks.delete]) expect(legacy).not.toHaveBeenCalled()
  })

  it.each(['follow', 'lock'] as const)('requires a replacement for an unavailable lock; accepts %s', async mode => {
    const foreignId = '987654321'
    mocks.listBindings.mockResolvedValue([{ ...permission, versionMode: 'lock', primaryReleaseId: foreignId, lockUnavailable: true }])
    const replacement = mode === 'follow' ? null : lockId
    mocks.saveVersionConfig.mockResolvedValue({ ...permission, versionMode: mode, primaryReleaseId: replacement, bindingRevision: '2' })
    render(<BindingManagementPanel workflowId="wf-1" onBack={vi.fn()} />)
    expect(await screen.findByText('待重新选择')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: '配置' }))
    const dialog = within(screen.getByRole('dialog'))
    const select = dialog.getByLabelText('发布版本')
    const save = dialog.getByRole('button', { name: '仅保存版本策略' })
    expect(select).toHaveValue('')
    expect(select).toHaveDisplayValue('待重新选择')
    expect(document.body.innerHTML).not.toContain(foreignId)
    expect(save).toBeDisabled()
    await userEvent.click(dialog.getByLabelText('启用'))
    expect(save).toBeDisabled()
    fireEvent.submit(save.closest('form')!)
    expect(mocks.saveVersionConfig).not.toHaveBeenCalled()
    expect(dialog.getByRole('button', { name: '仅保存权限' })).toBeEnabled()
    if (mode === 'follow') await userEvent.selectOptions(dialog.getByLabelText('策略'), 'follow')
    else await userEvent.selectOptions(select, lockId)
    await userEvent.click(save)
    expect(mocks.saveVersionConfig).toHaveBeenCalledWith('wf-1', 7, {
      expectedRevision: '1', bindingEnabled: 0, versionMode: mode, primaryReleaseId: replacement,
    })
    await dialog.findByText(/版本配置已保存/)
    await userEvent.click(dialog.getByRole('button', { name: '关闭配置' }))
    expect(screen.queryByText('待重新选择')).not.toBeInTheDocument()
  })

  it('preserves an available lock outside the current releases page when toggling the binding', async () => {
    const retainedId = '9007199254741999'
    mocks.listBindings.mockResolvedValue([{ ...permission, versionMode: 'lock', primaryReleaseId: retainedId }])
    render(<BindingManagementPanel workflowId="wf-1" onBack={vi.fn()} />)
    await screen.findByText('当前默认版本：v3 #4 stable')
    await userEvent.click(screen.getByRole('button', { name: '配置' }))
    const dialog = within(screen.getByRole('dialog'))
    expect(dialog.getByLabelText('发布版本')).toHaveValue(retainedId)
    await userEvent.click(dialog.getByLabelText('启用'))
    await userEvent.click(dialog.getByRole('button', { name: '仅保存版本策略' }))
    expect(mocks.saveVersionConfig).toHaveBeenCalledWith('wf-1', 7, {
      expectedRevision: '1', bindingEnabled: 0, versionMode: 'lock', primaryReleaseId: retainedId,
    })
  })

  it('prevents overlapping release refreshes', async () => {
    const refresh = deferred<BotPermissionReleaseListResponse>()
    render(<BindingManagementPanel workflowId="wf-1" onBack={vi.fn()} />)
    await screen.findByText('当前默认版本：v3 #4 stable')
    await userEvent.click(screen.getByRole('button', { name: '配置' }))
    const button = screen.getByRole('button', { name: '刷新版本选项' })
    mocks.listReleases.mockReturnValueOnce(refresh.promise)
    await userEvent.click(button)
    expect(button).toBeDisabled()
    await userEvent.click(button)
    expect(mocks.listReleases).toHaveBeenCalledTimes(2)

    await act(async () => refresh.resolve({ ...releaseList, active: null }))
    expect(button).toBeEnabled()
    expect(screen.getByText('当前无默认版本')).toBeInTheDocument()
  })

  it('ignores a previous workflow’s pending permission response', async () => {
    const previous = deferred<BotPermissionWithVersionConfig[]>()
    mocks.listBindings.mockReturnValueOnce(previous.promise).mockResolvedValueOnce([{ ...permission, botId: 'bot-b' }])
    const { rerender } = render(<PermissionPanel workflowId="wf-1" />)
    await userEvent.click(screen.getByRole('button', { name: '权限与版本' }))
    rerender(<PermissionPanel workflowId="wf-2" />)
    expect(await screen.findByText('Bot 权限配置')).toBeInTheDocument()
    expect(mocks.listBindings).not.toHaveBeenCalledWith('wf-2')
    await userEvent.click(screen.getByRole('button', { name: '权限与版本' }))

    expect(await screen.findByText('bot-b')).toBeInTheDocument()
    await act(async () => previous.resolve([permission]))
    expect(screen.getByText('bot-b')).toBeInTheDocument()
    expect(screen.queryByText('bot-a')).not.toBeInTheDocument()
    expect(mocks.listReleases.mock.calls).toEqual([['wf-2']])
  })

  it('ignores a previous workflow’s pending release response', async () => {
    const previous = deferred<BotPermissionReleaseListResponse>()
    mocks.listReleases.mockReturnValueOnce(previous.promise).mockResolvedValueOnce({
      workflowId: 'wf-2', versions: [], active: { version: 6, deployNumber: 9, tagName: null },
    })
    const { rerender } = render(<PermissionPanel workflowId="wf-1" />)
    await userEvent.click(screen.getByRole('button', { name: '权限与版本' }))
    await waitFor(() => expect(mocks.listReleases).toHaveBeenCalledWith('wf-1'))
    rerender(<PermissionPanel workflowId="wf-2" />)
    expect(await screen.findByText('Bot 权限配置')).toBeInTheDocument()
    expect(mocks.listBindings).not.toHaveBeenCalledWith('wf-2')
    await userEvent.click(screen.getByRole('button', { name: '权限与版本' }))

    expect(await screen.findByText('当前默认版本：v6 #9')).toBeInTheDocument()
    await act(async () => previous.resolve(releaseList))
    expect(screen.getByText('当前默认版本：v6 #9')).toBeInTheDocument()
    expect(screen.queryByText('当前默认版本：v3 #4 stable')).not.toBeInTheDocument()
  })
})

function apiError(status: number, body: string): Error {
  return Object.assign(new Error(`API ${status}: ${body}`), { status, body })
}
