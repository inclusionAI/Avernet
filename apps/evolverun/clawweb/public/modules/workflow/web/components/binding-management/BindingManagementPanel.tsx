import { useCallback, useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { bindingManagement } from '@avernet/clawweb-shared/web/api/binding-management'
import type { BotPermission, BotPermissionUpsert } from '@avernet/clawweb-shared/web/types'
import type { BotPermissionWithVersionConfig } from '@avernet/clawweb-shared/web/types/binding-management'
import BindingEditor from './BindingEditor'
import { isBindingConflict, canConfigureVersion, primaryInputClass, releaseLabel, type ReleaseOptions } from './presentation'

const isGlobalWildcard = (permission: BotPermission) =>
  permission.botOwnerId === '*' && permission.botId === '*'

const isOwnerWildcard = (permission: BotPermission) =>
  permission.botOwnerId === '*' && !permission.botId

export default function BindingManagementPanel({ workflowId, onBack }: { workflowId: string; onBack: () => void }) {
  const [permissions, setPermissions] = useState<BotPermissionWithVersionConfig[] | null>(null)
  const [releaseOptions, setReleaseOptions] = useState<ReleaseOptions>({ status: 'loading' })
  const mounted = useRef(false)
  const permissionRequest = useRef(0)
  const releaseRequest = useRef(0)
  const [search, setSearch] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [showAdd, setShowAdd] = useState(false)
  const [pendingAction, setPendingAction] = useState<'create' | 'delete' | null>(null)
  const busy = pendingAction !== null

  const [newBotOwnerId, setNewBotOwnerId] = useState('')
  const [newBotId, setNewBotId] = useState('')
  const [newCanView, setNewCanView] = useState(1)
  const [newCanExecute, setNewCanExecute] = useState(1)
  const [newCanEdit, setNewCanEdit] = useState(0)

  const [selectedPermissionId, setSelectedPermissionId] = useState<number | null>(null)

  const hasPermissionList = permissions !== null
  const newOwner = newBotOwnerId.trim()
  const newBot = newBotId.trim() || null
  const hasDuplicateGrant = permissions?.some(row => row.botOwnerId === newOwner && (row.botId || null) === newBot)
  const selectedPermission = permissions?.find(permission => permission.id === selectedPermissionId)
  const query = search.trim().toLowerCase()
  const visiblePermissions = permissions?.filter(row => !query || [row.botId, row.botOwnerId, row.env].some(value => value?.toLowerCase().includes(query))) ?? []
  const loadingReleases = releaseOptions.status === 'loading'
  const releaseError = releaseOptions.status === 'error' ? releaseOptions.message : null
  const releases = releaseOptions.status === 'loaded' ? releaseOptions.response.versions : []
  const activeRelease = releaseOptions.status === 'loaded' ? releaseOptions.response.active : null

  const loadPermissions = useCallback(async () => {
    const request = ++permissionRequest.current
    setLoading(true)
    setError(null)
    try {
      const rows = await bindingManagement.list(workflowId)
      if (request === permissionRequest.current) setPermissions(rows)
    } catch (err) {
      if (request === permissionRequest.current) {
        setPermissions(null)
        setError(err instanceof Error ? err.message : '加载权限失败')
      }
    } finally {
      if (request === permissionRequest.current) setLoading(false)
    }
  }, [workflowId])

  const reloadReleaseOptions = useCallback(async () => {
    const request = ++releaseRequest.current
    setReleaseOptions({ status: 'loading' })
    try {
      const response = await bindingManagement.listReleases(workflowId)
      if (request === releaseRequest.current) setReleaseOptions({ status: 'loaded', response })
    } catch (err) {
      if (request !== releaseRequest.current) return
      setReleaseOptions({ status: 'error', message: err instanceof Error ? err.message : '加载版本失败' })
    }
  }, [workflowId])

  useEffect(() => {
    mounted.current = true
    void loadPermissions()
    return () => { mounted.current = false; permissionRequest.current += 1 }
  }, [loadPermissions])

  useEffect(() => {
    if (!hasPermissionList) return
    void reloadReleaseOptions()
    return () => { releaseRequest.current += 1 }
  }, [hasPermissionList, reloadReleaseOptions])

  const createPermission = useCallback(
    async (data: BotPermissionUpsert) => {
      setPendingAction('create')
      try {
        await bindingManagement.create(workflowId, data)
        if (!mounted.current) return
        await loadPermissions()
        setShowAdd(false)
        setNewBotOwnerId('')
        setNewBotId('')
        setNewCanView(1)
        setNewCanExecute(1)
        setNewCanEdit(0)
      } catch (err) {
        setError(isBindingConflict(err) ? '此 Bot 和 Owner 的授权已存在，未覆盖原授权。' : err instanceof Error ? err.message : '新建授权失败')
      } finally {
        setPendingAction(null)
      }
    },
    [loadPermissions, workflowId],
  )

  const deletePermission = useCallback(
    async (permissionId: number) => {
      setPendingAction('delete')
      try {
        await bindingManagement.delete(workflowId, permissionId)
        if (mounted.current) await loadPermissions()
      } catch (err) {
        setError(err instanceof Error ? err.message : '删除权限失败')
      } finally {
        setPendingAction(null)
      }
    },
    [loadPermissions, workflowId],
  )

  const handleAddSubmit = useCallback(
    (event: FormEvent) => {
      event.preventDefault()
      if (!newOwner || hasDuplicateGrant) return
      void createPermission({
        botId: newBot,
        botOwnerId: newOwner,
        canView: newCanView,
        canExecute: newCanExecute,
        canEdit: newCanEdit,
      })
    },
    [hasDuplicateGrant, newBot, newOwner, newCanEdit, newCanExecute, newCanView, createPermission],
  )

  const effectiveVersion = (permission: BotPermissionWithVersionConfig) => {
    if (permission.lockUnavailable) return '待重新选择'
    if (!permission.versionMode) return '—'
    if (permission.versionMode === 'follow') {
      return activeRelease ? `${releaseLabel(activeRelease)}（默认）` : loadingReleases ? '加载中…' : releaseError ? '版本加载失败' : '暂无默认版本'
    }
    const release = releases.find(item => item.releaseId === permission.primaryReleaseId)
    const live = release ? releaseLabel(release) : `发布 ${permission.primaryReleaseId ?? '未知'}`
    if (!permission.pendingReleaseId) return live
    const pending = releases.find(item => item.releaseId === permission.pendingReleaseId)
    return `${live} → ${pending ? releaseLabel(pending) : `发布 ${permission.pendingReleaseId}`}（待 BOT 发布）`
  }

  const back = <button type="button" disabled={busy || !!selectedPermission || (hasPermissionList && showAdd)} onClick={onBack}
    className="mb-3 text-sm text-blue-600 hover:text-blue-800 disabled:opacity-50">返回权限</button>

  if (loading) {
    return (
      <div>
        {back}
        <div className="flex items-center gap-2 py-4 text-sm text-gray-400">
          <div className="h-4 w-4 animate-spin rounded-full border-2 border-gray-300 border-t-blue-600" />
          加载权限…
        </div>
      </div>
    )
  }

  if (!permissions) {
    return <div>
      {back}
      <div role="alert" className="py-2 text-sm">
        {error}
        <button type="button" onClick={() => void loadPermissions()} className="ml-2 text-blue-600">重试</button>
      </div>
    </div>
  }

  return (
    <div>
      {back}
      <div inert={!!selectedPermission}>
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h4 className="text-sm font-medium text-gray-700">Bot 权限与版本配置</h4>
            <p className='mt-1 text-xs text-gray-500'>
              {loadingReleases ? '正在加载发布版本…' : releaseError ? '发布版本加载失败，仍可管理权限' : activeRelease ? `当前默认版本：${releaseLabel(activeRelease)}` : '当前无默认版本'}
            </p>
          </div>
          <input type='search' aria-label='搜索 Bot 或 Owner' value={search} onChange={event => setSearch(event.target.value)}
            placeholder='搜索 Bot / Owner' className={primaryInputClass + ' sm:w-auto'} />
          <button
            type='button'
            disabled={busy}
            onClick={() => setShowAdd(!showAdd)}
            className='rounded-md border border-blue-200 bg-blue-50 px-2.5 py-1 text-xs font-medium text-blue-700 transition-colors hover:bg-blue-100'
          >
            {showAdd ? '取消' : '+ 新建授权'}
          </button>
        </div>

        {error && (
          <div className='mb-3 rounded border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700'>
            {error}
            <button
              type='button'
              onClick={() => setError(null)}
              className='ml-2 font-medium hover:text-red-900'
            >
              关闭
            </button>
          </div>
        )}

        {showAdd && (
          <form
            onSubmit={handleAddSubmit}
            className='mb-4 rounded-lg border border-blue-200 bg-white p-4'
          >
            <div className='grid grid-cols-2 gap-3'>
              <div>
                <label className='block text-xs font-medium text-gray-600'>botOwnerId *</label>
                <input
                  type='text'
                  value={newBotOwnerId}
                  onChange={event => setNewBotOwnerId(event.target.value)}
                  placeholder='用户 ID（* 表示所有人）'
                  required
                  className={primaryInputClass}
                />
              </div>
              <div>
                <label className='block text-xs font-medium text-gray-600'>botId</label>
                <input
                  type='text'
                  value={newBotId}
                  onChange={event => setNewBotId(event.target.value)}
                  placeholder='Bot ID（留空为 owner 级，* 表示所有 bot）'
                  className={primaryInputClass}
                />
              </div>
            </div>
            {hasDuplicateGrant && (
              <p role='status' className='mt-2 text-xs text-red-600'>
                此 Bot 和 Owner 的授权已存在。请编辑该授权记录。
              </p>
            )}
            <div className='mt-3 flex items-center gap-4 text-sm'>
              <label className='flex items-center gap-1.5'>
                <input
                  type='checkbox'
                  checked={newCanView === 1}
                  onChange={event => setNewCanView(event.target.checked ? 1 : 0)}
                  className='rounded border-gray-300'
                />
                查看
              </label>
              <label className='flex items-center gap-1.5'>
                <input
                  type='checkbox'
                  checked={newCanExecute === 1}
                  onChange={event => setNewCanExecute(event.target.checked ? 1 : 0)}
                  className='rounded border-gray-300'
                />
                执行
              </label>
              <label className='flex items-center gap-1.5'>
                <input
                  type='checkbox'
                  checked={newCanEdit === 1}
                  onChange={event => setNewCanEdit(event.target.checked ? 1 : 0)}
                  className='rounded border-gray-300'
                />
                编辑
              </label>
              <button
                type='submit'
                disabled={busy || !newOwner || hasDuplicateGrant}
                className='ml-auto rounded-md bg-blue-600 px-3 py-1.5 text-xs font-medium text-white transition-colors hover:bg-blue-700 disabled:opacity-50'
              >
                {pendingAction === 'create' ? '保存中…' : '保存权限'}
              </button>
            </div>
          </form>
        )}

        {permissions.length > 0 && (
          <p className='mb-2 text-xs text-gray-500'>共 {permissions.length} 条授权 · {permissions.filter(row => row.bindingEnabled === 1).length} 条配置为启用。表中展示每条记录直接授予的权限。</p>
        )}

        {visiblePermissions.length === 0 ? (
          <p className='py-2 text-xs text-gray-500'>{error ? '无法显示授权记录。' : search.trim() ? '没有匹配的授权记录。' : '暂无授权记录。'}</p>
        ) : (
          <div className='overflow-x-auto rounded border border-gray-200'>
            <table className='min-w-full divide-y divide-gray-200 text-xs'>
              <thead className='bg-gray-100'>
                <tr>
                  <th className='px-3 py-2 text-left font-medium text-gray-500'>Owner</th>
                  <th className='px-3 py-2 text-left font-medium text-gray-500'>Bot</th>
                  <th className='px-3 py-2 text-left font-medium text-gray-500'>授权环境</th>
                  <th className='px-3 py-2 text-center font-medium text-gray-500'>查看</th>
                  <th className='px-3 py-2 text-center font-medium text-gray-500'>执行</th>
                  <th className='px-3 py-2 text-center font-medium text-gray-500'>编辑</th>
                  <th className='px-3 py-2 text-center font-medium text-gray-500'>启用</th>
                  <th className='px-3 py-2 text-left font-medium text-gray-500'>策略</th>
                  <th className='px-3 py-2 text-left font-medium text-gray-500'>配置版本</th>
                  <th className='px-3 py-2 text-right font-medium text-gray-500'>操作</th>
                </tr>
              </thead>
              <tbody className='divide-y divide-gray-100 bg-white'>
                {visiblePermissions.map(permission => (
                  <tr
                    key={`${permission.botOwnerId}-${permission.botId ?? 'owner'}-${permission.id}`}
                    className={isGlobalWildcard(permission) || isOwnerWildcard(permission) ? 'bg-green-50' : ''}
                  >
                    <td className='px-3 py-2'>
                      <div className='font-mono text-gray-700'>{permission.botOwnerId}</div>
                      {(isGlobalWildcard(permission) || isOwnerWildcard(permission)) && (
                        <span className='mt-1 inline-block rounded bg-green-100 px-1.5 py-0.5 text-xs font-medium text-green-800'>
                          所有人
                        </span>
                      )}
                    </td>
                    <td className='px-3 py-2'>
                      <div className='font-mono text-gray-700'>{permission.botId ?? '所有 Bot'}</div>
                      {permission.botId === '*' && !isGlobalWildcard(permission) && (
                        <span className='mt-1 inline-block rounded bg-green-100 px-1.5 py-0.5 text-xs font-medium text-green-800'>
                          Owner 下所有 Bot
                        </span>
                      )}
                    </td>
                    <td className='px-3 py-2 text-gray-700'>{permission.env}</td>
                    <td className='px-3 py-2 text-center text-gray-700'>{permission.canView ? '✓' : '—'}</td>
                    <td className='px-3 py-2 text-center text-gray-700'>{permission.canExecute ? '✓' : '—'}</td>
                    <td className='px-3 py-2 text-center text-gray-700'>{permission.canEdit ? '✓' : '—'}</td>
                    <td className='px-3 py-2 text-center'>
                      {permission.bindingEnabled === null ? (
                        <span className='text-gray-400'>未配置</span>
                      ) : (
                        <span
                          className={`rounded px-1.5 py-0.5 font-medium ${permission.bindingEnabled === 1 ? 'bg-green-100 text-green-800' : 'bg-gray-100 text-gray-600'}`}
                        >
                          {permission.bindingEnabled === 1 ? '启用' : '停用'}
                        </span>
                      )}
                    </td>
                    <td className='px-3 py-2'>
                      {!permission.versionMode && <span className='text-gray-400'>未配置</span>}
                      {permission.versionMode === 'follow' && (
                        <span className='rounded bg-blue-50 px-1.5 py-0.5 text-blue-700'>跟随默认</span>
                      )}
                      {permission.versionMode === 'lock' && (
                        <span className='rounded bg-amber-50 px-1.5 py-0.5 text-amber-700'>锁定发布</span>
                      )}
                    </td>
                    <td className='px-3 py-2 text-gray-700'>{effectiveVersion(permission)}</td>
                    <td className='px-3 py-2 text-right'>
                      <div className='flex justify-end gap-2'>
                        <button
                          type='button'
                          disabled={busy || !!selectedPermission}
                          onClick={() => { setShowAdd(false); setSelectedPermissionId(permission.id) }}
                          className='text-blue-600 transition-colors hover:text-blue-800 disabled:text-gray-400'
                        >
                          {canConfigureVersion(permission) ? '配置' : '编辑权限'}
                        </button>
                        <button
                          type='button'
                          disabled={busy}
                          onClick={() => {
                            if (window.confirm('删除后，这条授权及同一行上的版本配置都会移除。确定删除？')) void deletePermission(permission.id)
                          }}
                          className='text-red-500 transition-colors hover:text-red-700'
                        >
                          删除
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
      {selectedPermission && <BindingEditor key={selectedPermission.id}
        workflowId={workflowId} permission={selectedPermission} releaseOptions={releaseOptions}
        reloadReleases={reloadReleaseOptions}
        onSave={patch => setPermissions(rows => rows?.map(row => row.id === selectedPermission.id ? { ...row, ...patch } : row) ?? null)}
        onClose={reload => { setSelectedPermissionId(null); if (reload) void loadPermissions() }} />}
    </div>
  )
}
