import { useState, type FormEvent } from 'react'
import { bindingManagement } from '@avernet/clawweb-shared/web/api/binding-management'
import type { BotPermissionWithVersionConfig, WorkflowPermissionVersionMode } from '@avernet/clawweb-shared/web/types/binding-management'
import { isBindingConflict, canConfigureVersion, primaryInputClass, releaseLabel, type ReleaseOptions } from './presentation'

type Props = {
  workflowId: string
  permission: BotPermissionWithVersionConfig
  releaseOptions: ReleaseOptions
  reloadReleases: () => Promise<void>
  onSave: (patch: Partial<BotPermissionWithVersionConfig>) => void
  onClose: (reload: boolean) => void
}

export default function BindingEditor({ workflowId, permission, releaseOptions, reloadReleases, onSave, onClose }: Props) {
  // A valid saved lock may be older than the candidate page. Only the server can
  // distinguish that from a lock whose release no longer belongs to this workflow.
  const retainedLock = permission.versionMode === 'lock' && !permission.lockUnavailable ? permission.primaryReleaseId : null
  const [draftCanView, setDraftCanView] = useState(permission.canView)
  const [draftCanExecute, setDraftCanExecute] = useState(permission.canExecute)
  const [draftCanEdit, setDraftCanEdit] = useState(permission.canEdit)
  const [draftBindingEnabled, setDraftBindingEnabled] = useState(permission.bindingEnabled ?? 0)
  const [draftVersionMode, setDraftVersionMode] = useState<WorkflowPermissionVersionMode>(permission.versionMode ?? 'follow')
  const [draftPrimaryReleaseId, setDraftPrimaryReleaseId] = useState(permission.pendingReleaseId ?? retainedLock ?? '')
  const [savingPermission, setSavingPermission] = useState(false)
  const [savingVersion, setSavingVersion] = useState(false)
  const [permissionSaveError, setPermissionSaveError] = useState<string | null>(null)
  const [versionSaveError, setVersionSaveError] = useState<string | null>(null)
  const [versionConflict, setVersionConflict] = useState(false)
  const [saveStatus, setSaveStatus] = useState('')

  const loadingReleases = releaseOptions.status === 'loading'
  const releaseError = releaseOptions.status === 'error' ? releaseOptions.message : null
  const releases = releaseOptions.status === 'loaded' ? releaseOptions.response.versions.filter(release => !permission.lockUnavailable || release.releaseId !== permission.primaryReleaseId) : []
  const validLock = !!draftPrimaryReleaseId && (draftPrimaryReleaseId === retainedLock || draftPrimaryReleaseId === permission.pendingReleaseId || releases.some(r => r.releaseId === draftPrimaryReleaseId))
  const cannotSaveVersion = savingVersion || versionConflict || (draftVersionMode === 'lock' && !validLock)
  const closeEditModal = () => onClose(versionConflict)

  async function handlePermissionSave(event: FormEvent) {
    event.preventDefault()
    setSavingPermission(true)
    setPermissionSaveError(null)
    setSaveStatus('')
    try {
      const access = { canView: draftCanView, canExecute: draftCanExecute, canEdit: draftCanEdit }
      await bindingManagement.saveAccess(workflowId, permission.id, access)
      onSave(access)
      setSaveStatus('权限已保存。版本配置的输入仍保留。')
    } catch (err) {
      setPermissionSaveError(err instanceof Error ? err.message : '保存权限失败')
    } finally {
      setSavingPermission(false)
    }
  }

  async function handleVersionSave(event: FormEvent) {
    event.preventDefault()
    if (cannotSaveVersion || !canConfigureVersion(permission)) return
    setSavingVersion(true)
    setVersionSaveError(null)
    setSaveStatus('')
    try {
      const saved = await bindingManagement.saveVersionConfig(workflowId, permission.id, {
        expectedRevision: permission.bindingRevision, bindingEnabled: draftBindingEnabled,
        versionMode: draftVersionMode, primaryReleaseId: draftVersionMode === 'lock' ? draftPrimaryReleaseId : null,
      })
      onSave({ bindingEnabled: saved.bindingEnabled, versionMode: saved.versionMode, primaryReleaseId: saved.primaryReleaseId,
        bindingRevision: saved.bindingRevision, lockUnavailable: saved.lockUnavailable, pendingReleaseId: saved.pendingReleaseId })
      setSaveStatus(saved.pendingReleaseId ? '已保存待发布版本；线上固定版本不变，随下一次 BOT 发布切换。' : '版本配置已保存。权限的输入仍保留。')
    } catch (err) {
      if (isBindingConflict(err)) {
        setVersionConflict(true)
        setVersionSaveError('版本配置已被修改。请关闭弹窗刷新后再编辑，权限输入未提交。')
      } else {
        setVersionSaveError(err instanceof Error ? err.message : '保存版本策略失败')
      }
    } finally {
      setSavingVersion(false)
    }
  }

  return (
    <div className='fixed inset-0 z-50 flex items-center justify-center bg-black/40 px-4'>
      <div role='dialog' aria-modal='true' aria-labelledby='permission-config-title'
        onKeyDown={event => { if (event.key === 'Escape' && !savingPermission && !savingVersion) closeEditModal() }}
        className='max-h-[90vh] w-full max-w-2xl overflow-y-auto rounded-lg bg-white shadow-xl'>
        <div className='flex items-center justify-between border-b border-gray-200 px-5 py-3'>
          <div>
            <h5 id='permission-config-title' className='text-sm font-semibold text-gray-800'>配置权限与版本</h5>
            <p className='mt-1 font-mono text-xs text-gray-500'>
              {permission.botOwnerId} / {permission.botId ?? 'owner 级'} · 授权环境：{permission.env}
            </p>
          </div>
          <button type='button' autoFocus aria-label='关闭配置' disabled={savingPermission || savingVersion} onClick={closeEditModal} className='text-gray-400 hover:text-gray-700'>
            ✕
          </button>
        </div>

        <form onSubmit={handlePermissionSave} className='space-y-4 px-5 py-4'>
          <section>
            <h6 className='text-xs font-semibold text-gray-700'>直接授权</h6>
            <p className='mt-1 text-xs text-gray-500'>未勾选不代表拒绝，仍可能从其他授权获得权限。保存不修改版本配置。</p>
            <div className='mt-2 flex gap-4 text-sm'>
              <label className='flex items-center gap-1.5'>
                <input
                  type='checkbox'
                  checked={draftCanView === 1}
                  onChange={event => setDraftCanView(event.target.checked ? 1 : 0)}
                  className='rounded border-gray-300'
                />
                查看
              </label>
              <label className='flex items-center gap-1.5'>
                <input
                  type='checkbox'
                  checked={draftCanExecute === 1}
                  onChange={event => setDraftCanExecute(event.target.checked ? 1 : 0)}
                  className='rounded border-gray-300'
                />
                执行
              </label>
              <label className='flex items-center gap-1.5'>
                <input
                  type='checkbox'
                  checked={draftCanEdit === 1}
                  onChange={event => setDraftCanEdit(event.target.checked ? 1 : 0)}
                  className='rounded border-gray-300'
                />
                编辑
              </label>
            </div>
            {permissionSaveError && <p className='mt-2 text-xs text-red-600'>{permissionSaveError}</p>}
            <div className='mt-3 flex justify-end'>
              <button
                type='submit'
                disabled={savingPermission}
                className='rounded-md bg-blue-600 px-3 py-1.5 text-xs font-medium text-white transition-colors hover:bg-blue-700 disabled:opacity-50'
              >
                {savingPermission ? '保存中…' : '仅保存权限'}
              </button>
            </div>
          </section>
        </form>

        {canConfigureVersion(permission) ? <form onSubmit={handleVersionSave} className='space-y-4 border-t border-gray-200 px-5 py-4'>
          <section>
            <div className='flex items-center justify-between gap-3'>
              <h6 className='text-xs font-semibold text-gray-700'>启用与版本配置</h6>
              <label className='flex items-center gap-1.5 text-xs text-gray-600'>
                <input
                  type='checkbox'
                  checked={draftBindingEnabled === 1}
                  onChange={event => setDraftBindingEnabled(event.target.checked ? 1 : 0)}
                  className='rounded border-gray-300'
                />
                启用
              </label>
            </div>
            <p className='mt-2 text-xs text-gray-500'>这里只保存版本配置，不修改访问权限。服务 BOT 已有固定版本时，改版随 BOT 发布生效。</p>
            <div className='mt-3 grid gap-3 sm:grid-cols-2'>
              <div>
                <label htmlFor='permission-version-mode' className='block text-xs font-medium text-gray-600'>策略</label>
                <select
                  id='permission-version-mode'
                  value={draftVersionMode}
                  onChange={event => {
                    const mode = event.target.value as WorkflowPermissionVersionMode
                    setDraftVersionMode(mode)
                    if (mode === 'follow') setDraftPrimaryReleaseId('')
                  }}
                  className={primaryInputClass}
                >
                  <option value='follow'>跟随最新版本</option>
                  <option value='lock'>锁定发布版本</option>
                </select>
              </div>
              <div>
                <label htmlFor='permission-release-id' className='block text-xs font-medium text-gray-600'>发布版本</label>
                <select
                  id='permission-release-id'
                  value={draftPrimaryReleaseId}
                  onChange={event => setDraftPrimaryReleaseId(event.target.value)}
                  disabled={draftVersionMode === 'follow' || loadingReleases}
                  className={primaryInputClass}
                >
                  <option value='' disabled>
                    {permission.lockUnavailable ? '待重新选择' : loadingReleases ? '加载版本中…' : '选择发布…'}
                  </option>
                  {retainedLock && !releases.some(release => release.releaseId === retainedLock) && (
                    <option value={retainedLock}>发布 {retainedLock}（原锁定）</option>
                  )}
                  {permission.pendingReleaseId && permission.pendingReleaseId !== retainedLock
                    && !releases.some(release => release.releaseId === permission.pendingReleaseId) && (
                    <option value={permission.pendingReleaseId}>发布 {permission.pendingReleaseId}（待发布）</option>
                  )}
                  {releases.map(release => (
                    <option key={release.releaseId} value={release.releaseId}>
                      {releaseLabel(release)}
                      {release.isActive ? ' — 默认' : ''}
                    </option>
                  ))}
                </select>
              </div>
            </div>
            {releaseError && <p className='mt-2 text-xs text-red-600'>{releaseError}</p>}
            {versionSaveError && <p className='mt-2 text-xs text-red-600'>{versionSaveError}</p>}
            <div className='mt-4 flex items-center justify-between'>
              <button
                type='button'
                disabled={loadingReleases}
                onClick={() => void reloadReleases()}
                className='text-xs text-blue-600 hover:text-blue-800 disabled:text-gray-400'
              >
                刷新版本选项
              </button>
              <button
                type='submit'
                disabled={cannotSaveVersion}
                className='rounded-md bg-blue-600 px-3 py-1.5 text-xs font-medium text-white transition-colors hover:bg-blue-700 disabled:opacity-50'
              >
                {savingVersion ? '保存中…' : '仅保存版本策略'}
              </button>
            </div>
          </section>
        </form> : <p className='border-t border-gray-200 px-5 py-4 text-xs text-gray-500'>只有指定了 Bot 和 Owner 的授权才能配置版本。</p>}
        {saveStatus && <p role='status' className='px-5 pb-4 text-xs text-green-700'>{saveStatus}</p>}
      </div>
    </div>
  )
}
